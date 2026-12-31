"""JSON API and review pages. Both call the same rules in service.py."""
import difflib
import hmac
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread

import psycopg
from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from . import auth, hosted, service
from .db import connect
from .hosted import Busy
from .provider import MockProvider
from .service import Actor, Refused, note

HERE = Path(__file__).parent
COOKIE, VISIT_COOKIE = "draftlane_session", "draftlane_visit"
ROLES = {"editor": "Write briefs, create and edit drafts", "reviewer": "Approve or reject a version",
         "operator": "Watch runs and retry failures", "lead": "Edit and review, but never their own work"}
MAX_REQUEST_BYTES = 64 * 1024


def resume(provider):
    """Finish runs that were interrupted when the local server stopped."""
    with connect() as db:
        for run_id in service.recover(db):
            service.process_run(db, run_id, provider)


@asynccontextmanager
async def lifespan(app):
    if not app.state.public:
        Thread(target=resume, args=(app.state.provider,), daemon=True).start()
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.state.provider = MockProvider()
app.state.public = False  # True for the public demo: see app.py in the project folder
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(HERE / "templates")


def age(stamp):
    minutes = int((datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h" if minutes < 48 * 60 else f"{minutes // 1440} days"


templates.env.filters["age"] = age
templates.env.filters["words"] = lambda text: text.replace("_", " ").capitalize()
templates.env.filters["utc"] = lambda stamp: stamp[:16].replace("T", " ") + " UTC"


def database(request: Request):
    with connect() as db:
        if app.state.public and not hosted.open_visit(db, request.cookies.get(VISIT_COOKIE), request.method == "POST"):
            raise Refused(401, "Choose a demo role first.")
        if request.method == "POST":
            yield db  # service.py opens the transactions, so they are saved before the answer is sent
        else:
            with db.reading():
                yield db


def signed_in(request: Request, db=Depends(database)):
    row = auth.session(db, request.cookies.get(COOKIE))
    if not row:
        raise Refused(401, "Sign in first.")
    request.state.actor = Actor(row["username"], frozenset(row["roles"].split()))
    request.state.csrf = row["csrf"]
    return request.state.actor


def _check_token(request, token):
    if not hmac.compare_digest((token or "").encode(), request.state.csrf.encode()):
        raise Refused(403, "The page has expired. Reload it and try again.")


def api_writer(request: Request, x_csrf_token: str = Header(""), actor=Depends(signed_in)):
    _check_token(request, x_csrf_token)
    return actor


async def raw_form(request: Request):
    return {key: value for key, value in (await request.form()).items() if isinstance(value, str)}


def checked_form(request: Request, actor=Depends(signed_in), form=Depends(raw_form)):
    _check_token(request, form.get("csrf"))
    return form


def allowed_hosts():
    """This computer and, on Vercel, the names it gives the deployment."""
    names = ("DRAFTLANE_PUBLIC_HOST", "VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL")
    return {"127.0.0.1", "localhost", *filter(None, map(os.environ.get, names))}


@app.middleware("http")
async def around_request(request: Request, call_next):
    request.state.reference = uuid.uuid4().hex[:12]
    if request.url.hostname not in allowed_hosts():
        return JSONResponse({"problems": ["Unknown host."]}, 400)
    if request.method == "POST":
        length = request.headers.get("content-length", "")
        if not length.isdigit() or int(length) > MAX_REQUEST_BYTES:
            return JSONResponse({"problems": ["The request is too large."]}, 413)
    response = await call_next(request)
    if request.method == "POST":
        actor = getattr(request.state, "actor", None)
        note(f"POST {request.url.path}", response.status_code, actor=actor.username if actor else None,
             correlation_id=request.state.reference)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com;"
        " frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers.setdefault("Cache-Control", "no-store")
    return response


def render(request, name, status=200, **context):
    context.update(actor=getattr(request.state, "actor", None), csrf=getattr(request.state, "csrf", ""),
                   roles=ROLES if app.state.public else None)
    return templates.TemplateResponse(request, name, context, status_code=status)


def is_page(request):
    return request.url.path in ("/login", "/try") or request.url.path.startswith("/ui")


@app.exception_handler(Refused)
def refused(request, exc):
    if not is_page(request):
        return JSONResponse({"problems": list(exc.problems)}, exc.status)
    if exc.status == 401:
        return render(request, "login.html", 401)
    return render(request, "error.html", exc.status, problems=exc.problems)


@app.exception_handler(RequestValidationError)
def malformed(request, exc):
    return refused(request, Refused(422, *(f"{e['loc'][-1]}: {e['msg']}" for e in exc.errors())))


@app.exception_handler(psycopg.DataError)
def impossible_value(request, exc):
    return refused(request, Refused(422, "One of those values cannot be used. Check it and try again."))


@app.exception_handler(psycopg.Error)
def storage_failed(request, exc):
    note("storage", "failed", error=type(exc).__name__, correlation_id=request.state.reference)
    return refused(request, Refused(503, "Storage is not responding. Nothing was changed. Try again in a moment.",
                                    f"Reference: {request.state.reference}"))


@app.exception_handler(Busy)
def busy(request, exc):
    return refused(request, Refused(429, "The demo is busy. Wait a minute, then try again."))


@app.exception_handler(Exception)
def unexpected(request, exc):
    note("request", "failed", error=type(exc).__name__, correlation_id=request.state.reference)
    return refused(request, Refused(500, "Something went wrong and nothing was changed.",
                                    f"Reference: {request.state.reference}"))


# JSON API. Send the token from GET /me as X-CSRF-Token with every POST.

class Edit(BaseModel):
    version: int
    subject: str
    body: str
    fact_ids: list[str]


class Review(BaseModel):
    version: int
    content_hash: str
    outcome: str
    reason: str | None = None
    meaning_verified: bool = False


@app.get("/me")
def me(request: Request, actor=Depends(signed_in)):
    return {"username": actor.username, "roles": sorted(actor.roles), "csrf_token": request.state.csrf}


@app.post("/briefs", status_code=201)
def create_brief(data: dict, idempotency_key: str = Header(""), actor=Depends(api_writer), db=Depends(database)):
    return {"brief_id": service.create_brief(db, actor, data, idempotency_key)[0]}


@app.post("/briefs/{brief_id}/generate", status_code=202)
def generate(brief_id: str, idempotency_key: str = Header(""), actor=Depends(api_writer), db=Depends(database)):
    """The run finishes before the answer, because a serverless host may stop the process right after it."""
    run_id, created = service.request_run(db, actor, brief_id, idempotency_key, app.state.provider)
    if created:
        service.process_run(db, run_id, app.state.provider)
    return {"run_id": run_id}


@app.get("/runs/{run_id}")
def show_run(run_id: str, actor=Depends(signed_in), db=Depends(database)):
    return dict(service._find(db, "runs", run_id))


@app.post("/runs/{run_id}/retry", status_code=202)
def retry(run_id: str, actor=Depends(api_writer), db=Depends(database)):
    new = service.retry_run(db, actor, run_id, app.state.provider)
    service.process_run(db, new, app.state.provider)
    return {"run_id": new}


@app.get("/drafts/{draft_id}")
def show_draft(draft_id: str, actor=Depends(signed_in), db=Depends(database)):
    draft = dict(service.latest_draft(db, draft_id))
    return {**draft, "fact_ids": json.loads(draft["fact_ids"])}


@app.post("/drafts/{draft_id}/versions", status_code=201)
def edit(draft_id: str, change: Edit, actor=Depends(api_writer), db=Depends(database)):
    return {"version": service.edit_draft(db, actor, draft_id, change.version, change.model_dump(exclude={"version"}))}


@app.post("/drafts/{draft_id}/review")
def review(draft_id: str, decision: Review, actor=Depends(api_writer), db=Depends(database)):
    service.review(db, actor, draft_id, **decision.model_dump())
    return {"status": service.latest_draft(db, draft_id)["status"]}


@app.get("/outbox")
def outbox(actor=Depends(signed_in), db=Depends(database)):
    return service.outbox(db)


@app.get("/outbox/{draft_id}/{version}.csv")
def download(draft_id: str, version: int, actor=Depends(signed_in), db=Depends(database)):
    return Response(service.approved_file(db, draft_id, version), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename={draft_id}_v{version}.csv"})


# Pages

def redirect(path):
    return RedirectResponse(path, status_code=303)


@app.get("/")
def home():
    return redirect("/ui")


@app.get("/login")
def login_page(request: Request):
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, form=Depends(raw_form), db=Depends(database)):
    if app.state.public:
        raise Refused(404, "The public demo has no passwords. Choose a role instead.")
    token = auth.sign_in(db, form.get("username", ""), form.get("password", ""))
    if not token:
        return render(request, "login.html", 401, error="The username or password is wrong.")
    return start_session(token)


def start_session(token, visit=None):
    response = redirect("/ui")
    options = {"httponly": True, "samesite": "strict", "secure": app.state.public,
               "max_age": auth.SESSION_HOURS * 3600}
    response.set_cookie(COOKIE, token, **options)
    if visit:
        response.set_cookie(VISIT_COOKIE, visit, **options)
    return response


@app.post("/try")
def try_role(request: Request, form=Depends(raw_form)):
    """Public demo only: open the chosen role on the visitor's own copy of the data."""
    if not app.state.public or form.get("role") not in ROLES:
        raise Refused(404, "That demo role does not exist.")
    visit = request.cookies.get(VISIT_COOKIE)
    with connect() as db:
        if form.get("fresh") or not hosted.open_visit(db, visit, change=True):
            visit = hosted.start_visit(db)
        user = db.execute("SELECT id FROM users WHERE username = %s", (form["role"],)).fetchone()
        return start_session(auth.open_session(db, user["id"]), visit)


@app.get("/cleanup")
def cleanup(request: Request):
    """Called once a day by the host's scheduler, which sends the secret."""
    secret = os.environ.get("CRON_SECRET")
    if not secret or not hmac.compare_digest(request.headers.get("authorization", "").encode(),
                                             f"Bearer {secret}".encode()):
        raise Refused(404, "That page does not exist.")
    with connect() as db:
        return {"removed": hosted.remove_expired(db)}


@app.post("/ui/logout")
def logout(request: Request, form=Depends(checked_form), db=Depends(database)):
    auth.sign_out(db, request.cookies[COOKIE])
    response = redirect("/login")
    response.delete_cookie(COOKIE)
    return response


@app.get("/ui")
def queue_page(request: Request, actor=Depends(signed_in), db=Depends(database)):
    rows = db.execute("""
        SELECT b.id, b.author, b.created_at, b.content->>'campaign_id' AS campaign_id,
               b.content->>'channel' AS channel, d.version, d.status, d.created_at AS drafted_at,
               r.state AS run_state
        FROM briefs b
        LEFT JOIN drafts d ON d.brief_id = b.id AND d.version = (SELECT MAX(version) FROM drafts WHERE brief_id = b.id)
        LEFT JOIN runs r ON r.seq = (SELECT MAX(seq) FROM runs WHERE brief_id = b.id)
        ORDER BY COALESCE(d.status = 'pending_review', FALSE) DESC, b.created_at DESC""").fetchall()
    return render(request, "queue.html", rows=rows)


@app.get("/ui/new")
def new_brief(request: Request, actor=Depends(signed_in)):
    service.require(actor, "editor")
    return render(request, "brief_form.html", form={}, key=uuid.uuid4().hex)


def _lines(value):
    return [line.strip() for line in (value or "").splitlines() if line.strip()]


@app.post("/ui/briefs")
def submit_brief(request: Request, form=Depends(checked_form), actor=Depends(signed_in),
                 db=Depends(database)):
    try:
        try:
            summary = json.loads(form["summary"]) if form.get("summary", "").strip() else None
        except ValueError:
            raise Refused(422, "summary: this is not valid JSON") from None
        data = {name: form.get(name, "") for name in
                ("campaign_id", "objective", "audience_description", "channel", "tone", "cta")}
        data.update(approved_facts=_lines(form.get("approved_facts")),
                    prohibited_terms=_lines(form.get("prohibited_terms")), summary=summary)
        brief_id, _ = service.create_brief(db, actor, data, form.get("key"))
    except Refused as exc:
        return render(request, "brief_form.html", exc.status, form=form, key=uuid.uuid4().hex, problems=exc.problems)
    generate(brief_id, f"first-{brief_id}", actor, db)
    return redirect(f"/ui/briefs/{brief_id}")


def brief_page(request, db, actor, brief_id, status=200, problems=(), form=None):
    brief = service.load_brief(db, brief_id)
    versions = db.execute("SELECT d.*, v.actor AS decided_by, v.outcome, v.reason, v.at AS decided_at FROM drafts d"
                          " LEFT JOIN decisions v ON v.draft_id = d.id AND v.version = d.version"
                          " WHERE d.brief_id = %s ORDER BY d.version DESC", (brief_id,)).fetchall()
    run = db.execute("SELECT * FROM runs WHERE brief_id = %s ORDER BY seq DESC LIMIT 1", (brief_id,)).fetchone()
    author = service._find(db, "briefs", brief_id)["author"]
    draft = versions[0] if versions else None
    changes = []
    if len(versions) > 1:
        old, new = ([v["subject"], *v["body"].replace(". ", ".\n").splitlines()] for v in (versions[1], draft))
        changes = [line for line in difflib.ndiff(old, new) if line[0] in "+- " and line[2:].strip()]
    return render(request, "brief.html", status, brief=brief, brief_id=brief_id, draft=draft, versions=versions,
                  run=run, busy=run and run["state"] in ("queued", "generating"), changes=changes, problems=problems,
                  used=json.loads(draft["fact_ids"]) if draft else [], form=form, key=uuid.uuid4().hex,
                  own=draft and actor.username in (author, draft["author"]))


@app.get("/ui/briefs/{brief_id}")
def show_brief(request: Request, brief_id: str, actor=Depends(signed_in), db=Depends(database)):
    return brief_page(request, db, actor, brief_id)


@app.post("/ui/briefs/{brief_id}/{action}")
def change_brief(request: Request, brief_id: str, action: str, form=Depends(checked_form),
                 actor=Depends(signed_in), db=Depends(database)):
    version = int(form["version"]) if form.get("version", "").isdigit() else 0
    draft_id = "draft_" + brief_id.removeprefix("brief_")
    try:
        if action == "generate":
            generate(brief_id, form.get("key", ""), actor, db)
        elif action == "edit":
            facts = [name.removeprefix("fact_") for name in form if name.startswith("fact_")]
            service.edit_draft(db, actor, draft_id, version, {
                "subject": form.get("subject", ""), "body": form.get("body", "").replace("\r\n", "\n"),
                "fact_ids": facts})
        elif action == "review":
            service.review(db, actor, draft_id, version, form.get("content_hash"), form.get("outcome"),
                           form.get("reason"), form.get("meaning_verified") == "yes")
        else:
            raise Refused(404, "That action does not exist.")
    except Refused as exc:
        return brief_page(request, db, actor, brief_id, exc.status, exc.problems, form if action == "edit" else None)
    return redirect(f"/ui/briefs/{brief_id}")


@app.get("/ui/runs")
def runs_page(request: Request, actor=Depends(signed_in), db=Depends(database)):
    rows = [dict(r) for r in db.execute("SELECT * FROM runs ORDER BY seq DESC LIMIT 200")]
    seen = set()
    for row in rows:
        latest = row["brief_id"] not in seen
        seen.add(row["brief_id"])
        row["can_retry"] = latest and row["state"] == "failed" and row["error_code"].startswith(service.TRANSIENT)
        row["seconds"] = ((datetime.fromisoformat(row["finished_at"]) - datetime.fromisoformat(row["started_at"]))
                          .total_seconds() if row["finished_at"] else None)
    review = db.execute("SELECT COUNT(*) AS approvals, (EXTRACT(EPOCH FROM AVG(v.at::timestamptz"
                        " - d.created_at::timestamptz)) / 60)::float8 AS minutes FROM decisions v"
                        " JOIN drafts d ON d.id = v.draft_id AND d.version = v.version"
                        " WHERE v.outcome = 'approved'").fetchone()
    return render(request, "runs.html", rows=rows, approvals=review["approvals"], latency=review["minutes"])


@app.post("/ui/runs/{run_id}/retry")
def retry_page(run_id: str, form=Depends(checked_form), actor=Depends(signed_in), db=Depends(database)):
    retry(run_id, actor, db)
    return redirect("/ui/runs")


@app.get("/ui/outbox")
def outbox_page(request: Request, actor=Depends(signed_in), db=Depends(database)):
    return render(request, "outbox.html", rows=service.outbox(db))


logging.getLogger("draftlane").setLevel(logging.INFO)
