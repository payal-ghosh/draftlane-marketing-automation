"""Setup and local server commands."""
import argparse
import logging
import os
import secrets

import uvicorn

from . import web
from .db import ROOT, connect, drop, migrate, prepare
from .demo import USERS, seed
from .provider import MockProvider, http_error


def status_code(text):
    code = int(text)
    if not 400 <= code <= 599:
        raise argparse.ArgumentTypeError("use an HTTP error status, such as 503")
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(prog="run.py", description="DraftLane drafting and review")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply pending database migrations")
    commands.add_parser("demo", help="replace the demo data with fresh synthetic data")
    serve = commands.add_parser("serve", help="start the site on this computer only")
    serve.add_argument("--port", type=int, default=8604)
    serve.add_argument("--public", action="store_true", help="preview the public demo: roles instead of passwords")
    serve.add_argument("--fail", type=status_code, nargs="*", default=[], metavar="STATUS",
                       help="make the mock provider fail first, for example --fail 503 503")
    args = parser.parse_args(argv)
    with connect() as db:
        prepare(db)
        if args.command == "demo":
            drop(db)
        applied = migrate(db)
        if args.command == "migrate":
            print("Applied:", ", ".join(applied) or "nothing, already up to date")
        elif args.command == "demo":
            password = os.environ.get("DRAFTLANE_DEMO_PASSWORD") or secrets.token_urlsafe(9)
            seed(db, password)
            print(f"Demo ready. Users: {', '.join(USERS)}.")
            if not os.environ.get("DRAFTLANE_DEMO_PASSWORD"):
                print(f"Password for all of them, on this computer only: {password}")
    if args.command == "serve":
        web.app.state.public = args.public
        web.app.state.provider = MockProvider(http_error(code) for code in args.fail)
        (ROOT / "var").mkdir(exist_ok=True)
        logging.basicConfig(level=logging.WARNING, format="%(message)s", filename=ROOT / "var" / "events.log")
        print(f"DraftLane is at http://127.0.0.1:{args.port}")
        uvicorn.run(web.app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning")
    return 0
