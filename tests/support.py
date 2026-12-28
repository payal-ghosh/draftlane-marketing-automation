"""A temporary database and the people who use it."""
import json
import tempfile
import unittest
from pathlib import Path

from draftlane import service
from draftlane.db import connect, migrate
from draftlane.provider import MockProvider
from draftlane.service import Actor

ROOT = Path(__file__).resolve().parents[1]
EDITOR = Actor("editor", frozenset({"editor"}))
REVIEWER = Actor("reviewer", frozenset({"reviewer"}))
OPERATOR = Actor("operator", frozenset({"operator"}))
LEAD = Actor("lead", frozenset({"editor", "reviewer"}))


def brief(**changes):
    return {**json.loads((ROOT / "fixtures/demo_brief.json").read_text(encoding="utf-8")), **changes}


def summary(**changes):
    return {**json.loads((ROOT / "fixtures/summary_v1.json").read_text(encoding="utf-8")), **changes}


def reply(body, subject="Dinner tonight", facts=("F1",)):
    return json.dumps({"subject": subject, "body": body, "fact_ids": list(facts)})


class WorkflowCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.db"
        self.outbox = Path(folder.name) / "outbox"
        migrate(self.path)
        connection = connect(self.path)
        self.db = connection.__enter__()
        self.addCleanup(connection.__exit__, None, None, None)
        self.waits, self.keys = [], 0

    def key(self):
        self.keys += 1
        return f"key-{self.keys}"

    def run_brief(self, data=None, provider=None, actor=EDITOR, brief_id=None):
        """Create a brief if needed, generate once, and return (brief id, run row)."""
        provider = provider or MockProvider()
        brief_id = brief_id or service.create_brief(self.db, actor, data or brief(), self.key())[0]
        run_id, _ = service.request_run(self.db, actor, brief_id, self.key(), provider)
        service.process_run(self.path, run_id, provider, self.waits.append)
        return brief_id, self.db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()

    def draft(self, brief_id):
        return service.latest_draft(self.db, brief_id.replace("brief_", "draft_"))

    def decide(self, draft, outcome="approved", actor=REVIEWER, reason=None):
        service.review(self.db, actor, draft["id"], draft["version"], draft["content_hash"], outcome, reason, True)

    def count(self, table):
        return self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
