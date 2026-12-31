"""Tests run in a database of their own, created on the configured server and dropped afterwards."""
import atexit
import json
import os
import secrets
import unittest
from pathlib import Path

import psycopg
from psycopg import conninfo

from tests import sys  # noqa: F401  (adds src to the path)
from draftlane import service
from draftlane.db import connect, database_url, migrate, prepare
from draftlane.provider import MockProvider
from draftlane.service import Actor

SERVER = database_url()
NAME = f"draftlane_test_{secrets.token_hex(4)}"


def _on_server(sql):
    with psycopg.connect(SERVER, autocommit=True, connect_timeout=5) as connection:
        connection.execute(sql)


_on_server(f"CREATE DATABASE {NAME}")
atexit.register(_on_server, f"DROP DATABASE {NAME} WITH (FORCE)")
os.environ["DRAFTLANE_DATABASE_URL"] = conninfo.make_conninfo(SERVER, dbname=NAME)
with connect() as shared:
    prepare(shared)


class DatabaseTest(unittest.TestCase):
    """Gives each test an empty, migrated schema on an open connection."""

    def setUp(self):
        self.schema = f"test_{secrets.token_hex(6)}"
        connection = connect(self.schema)
        self.db = connection.__enter__()
        self.addCleanup(connection.__exit__, None, None, None)
        migrate(self.db)

    def value(self, sql):
        return next(iter(self.db.execute(sql).fetchone().values()))


# The people and data the tests use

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


class WorkflowCase(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.waits, self.keys = [], 0

    def key(self):
        self.keys += 1
        return f"key-{self.keys}"

    def run_brief(self, data=None, provider=None, actor=EDITOR, brief_id=None):
        """Create a brief if needed, generate once, and return (brief id, run row)."""
        provider = provider or MockProvider()
        brief_id = brief_id or service.create_brief(self.db, actor, data or brief(), self.key())[0]
        run_id, _ = service.request_run(self.db, actor, brief_id, self.key(), provider)
        service.process_run(self.db, run_id, provider, self.waits.append)
        return brief_id, self.db.execute("SELECT * FROM runs WHERE id = %s", (run_id,)).fetchone()

    def draft(self, brief_id):
        return service.latest_draft(self.db, brief_id.replace("brief_", "draft_"))

    def decide(self, draft, outcome="approved", actor=REVIEWER, reason=None):
        service.review(self.db, actor, draft["id"], draft["version"], draft["content_hash"], outcome, reason, True)

    def count(self, table):
        return self.value(f"SELECT COUNT(*) FROM {table}")
