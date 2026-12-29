"""Setup and local server commands."""
import argparse
import json
import logging
import os
import secrets

import uvicorn

from . import auth, service
from .db import ROOT, connect, database_path, migrate
from .hosted import Visits
from .provider import MockProvider, http_error
from .service import Actor

# "lead" holds two roles, to show that nobody can approve their own draft.
USERS = {"editor": "editor", "reviewer": "reviewer", "operator": "operator", "lead": "editor reviewer"}


def seed(path, password):
    """Four users and one brief with a draft waiting for review."""
    brief = json.loads((ROOT / "fixtures/demo_brief.json").read_text(encoding="utf-8"))
    brief["summary"] = json.loads((ROOT / "fixtures/summary_v1.json").read_text(encoding="utf-8"))
    provider = MockProvider()
    with connect(path) as db:
        for name, roles in USERS.items():
            db.execute("INSERT INTO users (username, password_hash, roles) VALUES (?,?,?)",
                       (name, auth.hash_password(password), roles))
        editor = Actor("editor", frozenset({"editor"}))
        brief_id, _ = service.create_brief(db, editor, brief, "demo-brief")
        run_id, _ = service.request_run(db, editor, brief_id, "demo-run", provider)
    service.process_run(path, run_id, provider)


def reset(path):
    for suffix in ("", "-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    for file in (path.parent / "outbox").glob("draft_*_v*.csv"):
        file.unlink()


def status_code(text):
    code = int(text)
    if not 400 <= code <= 599:
        raise argparse.ArgumentTypeError("use an HTTP error status, such as 503")
    return code


def host(public_name):
    """Serve the public demo. Each visitor gets a copy of one freshly seeded database."""
    from . import web
    os.environ["DRAFTLANE_PUBLIC_HOST"] = public_name
    folder = ROOT / "var" / "hosted"
    template = folder / "template.db"
    reset(template)
    migrate(template)
    seed(template, secrets.token_urlsafe(32))  # nobody is told this password, and sign-in with one is off
    web.app.state.visits = Visits(folder / "visits", template)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    uvicorn.run(web.app, host="0.0.0.0", port=int(os.environ.get("PORT", "10000")), access_log=False,
                log_level="warning", server_header=False)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="run.py", description="DraftLane local drafting and review")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply pending database migrations")
    commands.add_parser("demo", help="replace the demo database and outbox with fresh synthetic data")
    serve = commands.add_parser("serve", help="start the site on this computer only")
    serve.add_argument("--port", type=int, default=8604)
    serve.add_argument("--fail", type=status_code, nargs="*", default=[], metavar="STATUS",
                       help="make the mock provider fail first, for example --fail 503 503")
    public = commands.add_parser("host", help="serve the public demo, with a private copy of the data per visitor")
    public.add_argument("--name", default=os.environ.get("RENDER_EXTERNAL_HOSTNAME"), help="public host name")
    args = parser.parse_args(argv)
    path = database_path()
    if args.command == "host":
        if not args.name:
            parser.error("host needs --name, the public host name")
        host(args.name)
        return 0
    if args.command == "migrate":
        print("Applied:", ", ".join(migrate(path)) or "nothing, already up to date")
    elif args.command == "demo":
        reset(path)
        migrate(path)
        password = os.environ.get("DRAFTLANE_DEMO_PASSWORD") or secrets.token_urlsafe(9)
        seed(path, password)
        print(f"Demo ready. Users: {', '.join(USERS)}.")
        if not os.environ.get("DRAFTLANE_DEMO_PASSWORD"):
            print(f"Password for all of them, on this computer only: {password}")
    else:
        migrate(path)
        logging.basicConfig(level=logging.WARNING, format="%(message)s", filename=path.with_name("events.log"))
        from .web import app
        app.state.provider = MockProvider(http_error(code) for code in args.fail)
        print(f"DraftLane is at http://127.0.0.1:{args.port}")
        uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning")
    return 0
