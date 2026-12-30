"""Synthetic demo data."""
import json

from . import auth, service
from .db import ROOT
from .provider import MockProvider
from .service import Actor

# "lead" holds two roles, to show that nobody can approve their own draft.
USERS = {"editor": "editor", "reviewer": "reviewer", "operator": "operator", "lead": "editor reviewer"}


def seed(db, password):
    """Four users and one brief with a draft waiting for review."""
    brief = json.loads((ROOT / "fixtures/demo_brief.json").read_text(encoding="utf-8"))
    brief["summary"] = json.loads((ROOT / "fixtures/summary_v1.json").read_text(encoding="utf-8"))
    provider, password_hash = MockProvider(), auth.hash_password(password)
    with db.transaction():
        for name, roles in USERS.items():
            db.execute("INSERT INTO users (username, password_hash, roles) VALUES (%s,%s,%s)",
                       (name, password_hash, roles))
    editor = Actor("editor", frozenset({"editor"}))
    brief_id, _ = service.create_brief(db, editor, brief, "demo-brief")
    run_id, _ = service.request_run(db, editor, brief_id, "demo-run", provider)
    service.process_run(db, run_id, provider)
