"""Briefs, runs, review and the outbox."""
import csv
import hashlib
import io
import json
import logging
import time
import uuid
from dataclasses import dataclass

from psycopg import errors
from pydantic import ValidationError

from .content import Brief, Copy, check_copy, parse_copy, performance_note, problems_from
from .db import utc_now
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
    row = db.execute(f"SELECT * FROM {table} WHERE id = %s", (identity,)).fetchone()
    if row is None:
        raise Refused(404, "That record does not exist.")
    return row


def _once(db, actor, key, payload, create):
    """Run `create` the first time a key is used; afterwards return the same ID."""
    if not key or len(key) > 100:
        raise Refused(422, "An idempotency key of 1 to 100 characters is required.")
    earlier = db.execute("SELECT * FROM requests WHERE actor = %s AND request_key = %s", (actor.username, key)).fetchone()
    if earlier:
        if earlier["payload_hash"] != _hash(payload):
            raise Refused(409, "This key was already used for a different request.")
        return earlier["result_id"], False
    identity = create()
    db.execute("INSERT INTO requests VALUES (%s,%s,%s,%s)", (actor.username, key, _hash(payload), identity))
    return identity, True


def load_brief(db, brief_id):
    return Brief.model_validate(_find(db, "briefs", brief_id)["content"])


def create_brief(db, actor, data, key):
    require(actor, "editor")
    try:
        brief = Brief.model_validate(data)
    except ValidationError as exc:
        raise Refused(422, *problems_from(exc)) from None

    def create():
        identity = _new_id("brief")
        db.execute("INSERT INTO briefs VALUES (%s,%s,%s,%s)", (identity, brief.model_dump_json(), actor.username, utc_now()))
        return identity

    with db.transaction():
        return _once(db, actor, key, ["brief", brief.model_dump(mode="json")], create)


# Generation

def _queue(db, brief_id, requester, provider):
    identity = _new_id("run")
    try:
        db.execute("INSERT INTO runs (id, brief_id, requester, provider_mode, created_at) VALUES (%s,%s,%s,%s,%s)",
                   (identity, brief_id, requester, provider.mode, utc_now()))
    except errors.UniqueViolation:
        raise Refused(409, "A draft is already being generated for this brief.") from None
    return identity


def request_run(db, actor, brief_id, key, provider):
    """Queue a run. Returns (run id, created)."""
    require(actor, "editor")
    with db.transaction():
        _find(db, "briefs", brief_id)
        return _once(db, actor, key, ["generate", brief_id], lambda: _queue(db, brief_id, actor.username, provider))


def retry_run(db, actor, run_id, provider):
    """An operator starts a fresh run after a temporary failure. The failed one stays in the log."""
    require(actor, "operator")
    with db.transaction():
        run = _find(db, "runs", run_id)
        latest = db.execute("SELECT id FROM runs WHERE brief_id = %s ORDER BY seq DESC", (run["brief_id"],)).fetchone()
        if run["state"] != "failed" or not run["error_code"].startswith(TRANSIENT) or latest["id"] != run_id:
            raise Refused(409, "Only the latest run can be retried, and only after a temporary failure.")
        return _queue(db, run["brief_id"], run["requester"], provider)


def _ask(db, run, brief, provider, sleep):
    """Call the provider, at most three times in total, waiting only for temporary failures."""
    version = db.execute("SELECT COALESCE(MAX(version), 0) + 1 AS next FROM drafts WHERE brief_id = %s",
                         (run["brief_id"],)).fetchone()["next"]
    data = json.dumps({**brief.model_dump(mode="json", exclude={"summary"}), "approved_facts": brief.facts,
                       "version": version}, ensure_ascii=False)
    for attempt in range(run["attempt"] + 1, MAX_ATTEMPTS + 1):
        db.execute("UPDATE runs SET attempt = %s WHERE id = %s", (attempt, run["id"]))
        try:
            return provider.generate(PROMPT, data, TIMEOUT_SECONDS)
        except ProviderError as exc:
            note("attempt", exc.code, run_id=run["id"], attempt=attempt)
            if not exc.transient or attempt == MAX_ATTEMPTS or exc.retry_after > LONGEST_WAIT:
                raise
            sleep(max(WAITS[attempt - 1], exc.retry_after))
    raise ProviderError("interrupted", True)


def process_run(db, run_id, provider, sleep=time.sleep):
    """Do the queued work. Every outcome is written to the run; nothing is raised to the caller."""
    claimed = db.execute("UPDATE runs SET state = 'generating', started_at = COALESCE(started_at, %s)"
                         " WHERE id = %s AND state = 'queued'", (utc_now(), run_id)).rowcount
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
        with db.transaction():
            _save_version(db, run["brief_id"], brief, copy, run["requester"], "generated",
                          provider.mode, provider.model_id, PROMPT_VERSION)
            db.execute("UPDATE runs SET state = 'completed', finished_at = %s WHERE id = %s", (utc_now(), run_id))
        note("run", "completed", run_id=run_id)
    except Exception as exc:
        code = exc.code if isinstance(exc, ProviderError) else "internal_error"
        db.execute("UPDATE runs SET state = 'failed', error_code = %s, finished_at = %s WHERE id = %s",
                   (code, utc_now(), run_id))
        note("run", "failed", run_id=run_id, error=code, type=type(exc).__name__)


def _save_version(db, brief_id, brief, copy, author, origin, mode, model_id, prompt_version):
    draft_id = "draft_" + brief_id.removeprefix("brief_")
    performance = performance_note(brief)
    version = db.execute("SELECT COALESCE(MAX(version), 0) + 1 AS next FROM drafts WHERE id = %s", (draft_id,)).fetchone()["next"]
    db.execute("UPDATE drafts SET status = 'superseded' WHERE id = %s AND status = 'pending_review'", (draft_id,))
    db.execute("INSERT INTO drafts (id, brief_id, version, subject, body, fact_ids, performance_note, content_hash,"
               " author, origin, provider_mode, model_id, prompt_version, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
               (draft_id, brief_id, version, copy.subject, copy.body, json.dumps(copy.fact_ids), performance,
                _hash([copy.subject, copy.body, copy.fact_ids, performance]), author, origin, mode, model_id,
                prompt_version, utc_now()))
    return version


def recover(db):
    """After a restart, return interrupted runs to the queue with their attempts still counted."""
    db.execute("UPDATE runs SET state = 'queued' WHERE state = 'generating'")
    return [r["id"] for r in db.execute("SELECT id FROM runs WHERE state = 'queued' ORDER BY seq")]


# Editing and review

def latest_draft(db, draft_id):
    row = db.execute("SELECT * FROM drafts WHERE id = %s ORDER BY version DESC LIMIT 1", (draft_id,)).fetchone()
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
    with db.transaction():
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
    with db.transaction():
        draft = latest_draft(db, draft_id)
        if (draft["version"], draft["content_hash"], draft["status"]) != (version, content_hash, "pending_review"):
            raise Refused(409, "This draft has changed or was already decided. Review the latest version.")
        if actor.username in (draft["author"], _find(db, "briefs", draft["brief_id"])["author"]):
            raise Refused(403, "Someone other than the author must review this draft.")
        db.execute("INSERT INTO decisions VALUES (%s,%s,%s,%s,%s,%s,%s)",
                   (draft_id, version, content_hash, actor.username, outcome, reason, utc_now()))
        db.execute("UPDATE drafts SET status = %s WHERE id = %s AND version = %s", (outcome, draft_id, version))
        if outcome == "approved":
            output = _artifact(db, draft_id, version)
            db.execute("INSERT INTO outbox (draft_id, version, file, output_hash, created_at) VALUES (%s,%s,%s,%s,%s)",
                       (draft_id, version, output, hashlib.sha256(output).hexdigest(), utc_now()))
    note("review", outcome, draft_id=draft_id, version=version, actor=actor.username)


# Outbox

def safe_text(value):
    """Stop spreadsheets from executing text cells."""
    return "'" + value if value.lstrip()[:1] in ("=", "+", "-", "@") else value


def _artifact(db, draft_id, version):
    row = db.execute("SELECT d.*, b.content, v.actor, v.at FROM drafts d JOIN briefs b ON b.id = d.brief_id"
                     " JOIN decisions v ON v.draft_id = d.id AND v.version = d.version"
                     " WHERE d.id = %s AND d.version = %s", (draft_id, version)).fetchone()
    brief = row["content"]
    record = {"draft_id": draft_id, "version": str(version), "campaign_id": brief["campaign_id"],
              "channel": brief["channel"], "subject": row["subject"], "body": row["body"],
              "performance_note": row["performance_note"], "content_hash": row["content_hash"],
              "approved_by": row["actor"], "approved_at": row["at"], "provider_mode": row["provider_mode"]}
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(record)
    writer.writerow(map(safe_text, record.values()))
    return out.getvalue().encode("utf-8-sig")


def outbox(db):
    return db.execute("SELECT draft_id, version, output_hash, created_at FROM outbox ORDER BY seq DESC").fetchall()


def approved_file(db, draft_id, version):
    """The CSV saved with the approval, byte for byte."""
    row = db.execute("SELECT file FROM outbox WHERE draft_id = %s AND version = %s", (draft_id, version)).fetchone()
    if row is None:
        raise Refused(404, "That file does not exist.")
    return row["file"]
