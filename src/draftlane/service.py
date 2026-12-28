"""Briefs, runs, review and the local outbox."""
import csv
import hashlib
import io
import json
import logging
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from .content import Brief, Copy, check_copy, parse_copy, performance_note, problems_from
from .db import connect, transaction, utc_now
from .provider import PROMPT, PROMPT_VERSION, ProviderError

MAX_ATTEMPTS = 3
TIMEOUT_SECONDS = 30
WAITS = (2, 4)
LONGEST_WAIT = 120  # a longer provider hint is left to the operator
TRANSIENT = ("timeout", "http_429", "http_5", "interrupted")
log = logging.getLogger("draftlane")


class Refused(Exception):
    def __init__(self, status, *problems):
        super().__init__(" ".join(problems))
        self.status, self.problems = status, problems


@dataclass(frozen=True)
class Actor:
    username: str
    roles: frozenset


def require(actor, role):
    if role not in actor.roles:
        raise Refused(403, f"Only the {role} role can do this.")


def note(operation, result, **detail):
    """Log IDs and outcomes. Briefs, drafts and reasons never go in here."""
    log.info(json.dumps({"time": utc_now(), "operation": operation, "result": result, **detail}))


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _find(db, table, identity):
    row = db.execute(f"SELECT * FROM {table} WHERE id = ?", (identity,)).fetchone()
    if row is None:
        raise Refused(404, "That record does not exist.")
    return row


def _once(db, actor, key, payload, create):
    """Run `create` the first time a key is used; afterwards return the same ID."""
    if not key or len(key) > 100:
        raise Refused(422, "An idempotency key of 1 to 100 characters is required.")
    earlier = db.execute("SELECT * FROM requests WHERE actor = ? AND request_key = ?", (actor.username, key)).fetchone()
    if earlier:
        if earlier["payload_hash"] != _hash(payload):
            raise Refused(409, "This key was already used for a different request.")
        return earlier["result_id"], False
    identity = create()
    db.execute("INSERT INTO requests VALUES (?,?,?,?)", (actor.username, key, _hash(payload), identity))
    return identity, True


def load_brief(db, brief_id):
    return Brief.model_validate_json(_find(db, "briefs", brief_id)["content"])


def create_brief(db, actor, data, key):
    require(actor, "editor")
    try:
        brief = Brief.model_validate(data)
    except ValidationError as exc:
        raise Refused(422, *problems_from(exc)) from None

    def create():
        identity = _new_id("brief")
        db.execute("INSERT INTO briefs VALUES (?,?,?,?)", (identity, brief.model_dump_json(), actor.username, utc_now()))
        return identity

    with transaction(db):
        return _once(db, actor, key, ["brief", brief.model_dump(mode="json")], create)


# Generation

def _queue(db, brief_id, requester, provider):
    identity = _new_id("run")
    try:
        db.execute("INSERT INTO runs (id, brief_id, requester, provider_mode, created_at) VALUES (?,?,?,?,?)",
                   (identity, brief_id, requester, provider.mode, utc_now()))
    except sqlite3.IntegrityError:
        raise Refused(409, "A draft is already being generated for this brief.") from None
    return identity


def request_run(db, actor, brief_id, key, provider):
    """Queue a run. Returns (run id, created)."""
    require(actor, "editor")
    with transaction(db):
        _find(db, "briefs", brief_id)
        return _once(db, actor, key, ["generate", brief_id], lambda: _queue(db, brief_id, actor.username, provider))


def retry_run(db, actor, run_id, provider):
    """An operator starts a fresh run after a temporary failure. The failed one stays in the log."""
    require(actor, "operator")
    with transaction(db):
        run = _find(db, "runs", run_id)
        latest = db.execute("SELECT id FROM runs WHERE brief_id = ? ORDER BY rowid DESC", (run["brief_id"],)).fetchone()
        if run["state"] != "failed" or not run["error_code"].startswith(TRANSIENT) or latest["id"] != run_id:
            raise Refused(409, "Only the latest run can be retried, and only after a temporary failure.")
        return _queue(db, run["brief_id"], run["requester"], provider)


def _ask(db, run, brief, provider, sleep):
    """Call the provider, at most three times in total, waiting only for temporary failures."""
    version = db.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM drafts WHERE brief_id = ?",
                         (run["brief_id"],)).fetchone()[0]
    data = json.dumps({**brief.model_dump(mode="json", exclude={"summary"}), "approved_facts": brief.facts,
                       "version": version}, ensure_ascii=False)
    for attempt in range(run["attempt"] + 1, MAX_ATTEMPTS + 1):
        db.execute("UPDATE runs SET attempt = ? WHERE id = ?", (attempt, run["id"]))
        try:
            return provider.generate(PROMPT, data, TIMEOUT_SECONDS)
        except ProviderError as exc:
            note("attempt", exc.code, run_id=run["id"], attempt=attempt)
            if not exc.transient or attempt == MAX_ATTEMPTS or exc.retry_after > LONGEST_WAIT:
                raise
            sleep(max(WAITS[attempt - 1], exc.retry_after))
    raise ProviderError("interrupted", True)


def process_run(path, run_id, provider, sleep=time.sleep):
    """Do the queued work. Every outcome is written to the run; nothing is raised to the caller."""
    with connect(path) as db:
        claimed = db.execute("UPDATE runs SET state = 'generating', started_at = COALESCE(started_at, ?)"
                             " WHERE id = ? AND state = 'queued'", (utc_now(), run_id)).rowcount
        if not claimed:
            return
        run = _find(db, "runs", run_id)
        try:
            brief = load_brief(db, run["brief_id"])
            try:
                copy = parse_copy(_ask(db, run, brief, provider, sleep))
            except ValueError:
                raise ProviderError("invalid_reply", False) from None
            if check_copy(brief, copy):
                raise ProviderError("failed_checks", False)
            with transaction(db):
                _save_version(db, run["brief_id"], brief, copy, run["requester"], "generated",
                              provider.mode, provider.model_id, PROMPT_VERSION)
                db.execute("UPDATE runs SET state = 'completed', finished_at = ? WHERE id = ?", (utc_now(), run_id))
            note("run", "completed", run_id=run_id)
        except Exception as exc:
            code = exc.code if isinstance(exc, ProviderError) else "internal_error"
            db.execute("UPDATE runs SET state = 'failed', error_code = ?, finished_at = ? WHERE id = ?",
                       (code, utc_now(), run_id))
            note("run", "failed", run_id=run_id, error=code, type=type(exc).__name__)


def _save_version(db, brief_id, brief, copy, author, origin, mode, model_id, prompt_version):
    draft_id = "draft_" + brief_id.removeprefix("brief_")
    performance = performance_note(brief)
    version = db.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM drafts WHERE id = ?", (draft_id,)).fetchone()[0]
    db.execute("UPDATE drafts SET status = 'superseded' WHERE id = ? AND status = 'pending_review'", (draft_id,))
    db.execute("INSERT INTO drafts (id, brief_id, version, subject, body, fact_ids, performance_note, content_hash,"
               " author, origin, provider_mode, model_id, prompt_version, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (draft_id, brief_id, version, copy.subject, copy.body, json.dumps(copy.fact_ids), performance,
                _hash([copy.subject, copy.body, copy.fact_ids, performance]), author, origin, mode, model_id,
                prompt_version, utc_now()))
    return version


def recover(path):
    """After a restart, return interrupted runs to the queue with their attempts still counted."""
    with connect(path) as db:
        db.execute("UPDATE runs SET state = 'queued' WHERE state = 'generating'")
        return [r["id"] for r in db.execute("SELECT id FROM runs WHERE state = 'queued' ORDER BY rowid")]


# Editing and review

def latest_draft(db, draft_id):
    row = db.execute("SELECT * FROM drafts WHERE id = ? ORDER BY version DESC LIMIT 1", (draft_id,)).fetchone()
    if row is None:
        raise Refused(404, "That draft does not exist.")
    return row


def edit_draft(db, actor, draft_id, version, data):
    """Save an editor's wording as a new version, after the same checks as generated copy."""
    require(actor, "editor")
    try:
        copy = Copy.model_validate(data)
    except ValidationError as exc:
        raise Refused(422, *problems_from(exc)) from None
    with transaction(db):
        current = latest_draft(db, draft_id)
        if current["version"] != version:
            raise Refused(409, "A newer version exists. Review it before editing.")
        brief = load_brief(db, current["brief_id"])
        problems = check_copy(brief, copy)
        if problems:
            raise Refused(422, *problems)
        return _save_version(db, current["brief_id"], brief, copy, actor.username, "edited",
                             current["provider_mode"], current["model_id"], current["prompt_version"])


def review(db, actor, draft_id, version, content_hash, outcome, reason=None, meaning_verified=False):
    """Decide on exactly the version and wording the reviewer saw."""
    require(actor, "reviewer")
    reason = (reason or "").strip() or None
    if outcome not in ("approved", "rejected"):
        raise Refused(422, "The outcome must be approved or rejected.")
    if outcome == "rejected" and not reason:
        raise Refused(422, "Give a reason for rejecting.")
    if reason and len(reason) > 500:
        raise Refused(422, "Keep the reason under 500 characters.")
    if outcome == "approved" and not meaning_verified:
        raise Refused(422, "Confirm that you checked the meaning against the facts.")
    with transaction(db):
        draft = latest_draft(db, draft_id)
        if (draft["version"], draft["content_hash"], draft["status"]) != (version, content_hash, "pending_review"):
            raise Refused(409, "This draft has changed or was already decided. Review the latest version.")
        if actor.username in (draft["author"], _find(db, "briefs", draft["brief_id"])["author"]):
            raise Refused(403, "Someone other than the author must review this draft.")
        db.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?,?)",
                   (draft_id, version, content_hash, actor.username, outcome, reason, utc_now()))
        db.execute("UPDATE drafts SET status = ? WHERE id = ? AND version = ?", (outcome, draft_id, version))
        if outcome == "approved":
            output = _artifact(db, draft_id, version)
            db.execute("INSERT INTO outbox (draft_id, version, output_hash, created_at) VALUES (?,?,?,?)",
                       (draft_id, version, hashlib.sha256(output).hexdigest(), utc_now()))
    note("review", outcome, draft_id=draft_id, version=version, actor=actor.username)


# Outbox

def safe_text(value):
    """Stop spreadsheets from executing text cells."""
    return "'" + value if value.lstrip()[:1] in ("=", "+", "-", "@") else value


def _artifact(db, draft_id, version):
    row = db.execute("SELECT d.*, b.content, v.actor, v.at FROM drafts d JOIN briefs b ON b.id = d.brief_id"
                     " JOIN decisions v ON v.draft_id = d.id AND v.version = d.version"
                     " WHERE d.id = ? AND d.version = ?", (draft_id, version)).fetchone()
    brief = json.loads(row["content"])
    record = {"draft_id": draft_id, "version": str(version), "campaign_id": brief["campaign_id"],
              "channel": brief["channel"], "subject": row["subject"], "body": row["body"],
              "performance_note": row["performance_note"], "content_hash": row["content_hash"],
              "approved_by": row["actor"], "approved_at": row["at"], "provider_mode": row["provider_mode"]}
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(record)
    writer.writerow(map(safe_text, record.values()))
    return out.getvalue().encode("utf-8-sig")


def export_pending(db, folder):
    """Write one file for each approved version. Safe to repeat after a crash at any point."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for row in db.execute("SELECT * FROM outbox WHERE exported_at IS NULL").fetchall():
        target = folder / f"{row['draft_id']}_v{row['version']}.csv"
        if not target.exists():
            temporary = target.with_suffix(f".{uuid.uuid4().hex}.tmp")
            temporary.write_bytes(_artifact(db, row["draft_id"], row["version"]))
            os.replace(temporary, target)
        if hashlib.sha256(target.read_bytes()).hexdigest() != row["output_hash"]:
            note("export", "hash_mismatch", draft_id=row["draft_id"], version=row["version"])
            continue  # never overwrite a file somebody may have changed; the operator sees it as waiting
        with transaction(db):
            key = (row["draft_id"], row["version"])
            db.execute("UPDATE outbox SET exported_at = ? WHERE draft_id = ? AND version = ?", (utc_now(), *key))
            db.execute("UPDATE drafts SET status = 'exported' WHERE id = ? AND version = ?", key)
        note("export", "ok", draft_id=row["draft_id"], version=row["version"])
