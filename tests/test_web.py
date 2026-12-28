"""The API and pages, through HTTP."""
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from draftlane.cli import USERS, reset, seed
from draftlane.db import connect, migrate
from draftlane.provider import MockProvider, http_error
from draftlane.web import app
from tests.support import brief, summary


class WebTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "web.db"
        migrate(self.path)
        seed(self.path, "test-only")
        for patcher in (patch.dict(os.environ, {"DRAFTLANE_DB": str(self.path)}),
                        patch.object(app.state, "provider", MockProvider(), create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.brief_id, self.draft_id = (self.value(f"SELECT {c} FROM drafts") for c in ("brief_id", "id"))

    def value(self, sql):
        with connect(self.path) as db:
            return db.execute(sql).fetchone()[0]

    def client(self, name=None):
        client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
        if name:
            client.post("/login", data={"username": name, "password": "test-only"})
            client.headers["X-CSRF-Token"] = client.csrf = client.get("/me").json()["csrf_token"]
        return client

    def decision(self, **changes):
        draft = self.client("reviewer").get(f"/drafts/{self.draft_id}").json()
        return {"version": draft["version"], "content_hash": draft["content_hash"], "outcome": "approved",
                "meaning_verified": True, **changes}

    def test_C02_sign_in_and_token_are_required(self):
        client = self.client()
        for path in ("/ui", "/ui/runs", "/outbox", f"/drafts/{self.draft_id}", "/me"):
            self.assertEqual(client.get(path).status_code, 401, path)
        self.assertEqual(client.post("/briefs", json=brief()).status_code, 401)
        editor = self.client("editor")
        del editor.headers["X-CSRF-Token"]
        self.assertEqual(editor.post("/briefs", json=brief(), headers={"Idempotency-Key": "k"}).status_code, 403)
        self.assertEqual(editor.get("/ui", headers={"host": "evil.example"}).status_code, 400)

    def test_api_flow(self):
        editor, reviewer = self.client("editor"), self.client("reviewer")
        made = editor.post("/briefs", json=brief(summary=summary()), headers={"Idempotency-Key": "k"})
        self.assertEqual(made.status_code, 201)
        path = f"/briefs/{made.json()['brief_id']}/generate"
        run = editor.post(path, headers={"Idempotency-Key": "r"})
        self.assertEqual(run.status_code, 202)
        self.assertEqual(editor.post(path, headers={"Idempotency-Key": "r"}).json(), run.json())
        self.assertEqual(editor.get(f"/runs/{run.json()['run_id']}").json()["state"], "completed")
        url = f"/drafts/{self.draft_id}/review"
        self.assertEqual(editor.post(url, json=self.decision()).status_code, 403)
        self.assertEqual(reviewer.post(url, json=self.decision(content_hash="old")).status_code, 409)
        self.assertEqual(reviewer.post(url, json=self.decision(outcome="rejected")).status_code, 422)
        self.assertEqual(reviewer.post(url, json=self.decision()).json(), {"status": "exported"})
        self.assertEqual([r["draft_id"] for r in reviewer.get("/outbox").json()], [self.draft_id])
        self.assertEqual(len(list((self.path.parent / "outbox").iterdir())), 1)

    def test_A01_invalid_input_is_422(self):
        editor = self.client("editor")
        for data in (brief(cta=""), brief(summary=summary(campaign_id="C01"))):
            self.assertEqual(editor.post("/briefs", json=data, headers={"Idempotency-Key": "k"}).status_code, 422)
        self.assertEqual(editor.post("/briefs", json=brief()).status_code, 422)  # no key
        self.assertEqual(editor.post("/briefs", json=["x"], headers={"Idempotency-Key": "k"}).status_code, 422)
        self.assertEqual(editor.post("/briefs", content=b"x" * 70000).status_code, 413)
        self.assertEqual(app.state.provider.calls, 0)

    def test_pages(self):
        editor, reviewer = self.client("editor"), self.client("reviewer")
        page = f"/ui/briefs/{self.brief_id}"
        self.assertNotIn("Approve version", editor.get(page).text)
        opened = dict(re.findall(r'name="(version|content_hash)" value="([^"]+)"', reviewer.get(page).text))
        edited = editor.post(page + "/edit", data={"csrf": editor.csrf, "version": "1", "subject": "Dinner tonight",
                                                   "body": "Dinner is served from 7 pm to 11 pm.", "fact_F1": "on"})
        self.assertIn("Changes since version 1", edited.text)
        stale = reviewer.post(page + "/review", data={"csrf": reviewer.csrf, "outcome": "approved",
                                                      "meaning_verified": "yes", **opened})
        self.assertEqual(stale.status_code, 409)
        bad = editor.post(page + "/edit", data={"csrf": editor.csrf, "version": "2", "subject": "Dinner",
                                                "body": "Save 90% <script>", "fact_F1": "on"})
        self.assertEqual(bad.status_code, 422)
        self.assertIn("90%", bad.text)
        self.assertNotIn("<script>", bad.text)
        for path in ("/ui", "/ui/new", "/ui/runs", "/ui/outbox"):
            self.assertEqual(editor.get(path).status_code, 200, path)
        self.assertEqual(reviewer.get("/ui/new").status_code, 403)

    def test_brief_form_keeps_what_was_typed(self):
        editor = self.client("editor")
        data = {"csrf": editor.csrf, "key": "f", "campaign_id": "C09", "objective": "Fill weekday tables",
                "audience_description": "Families nearby", "channel": "instagram", "tone": "playful",
                "approved_facts": "Open every day\nThe thali has 6 dishes", "cta": "Visit us."}
        failed = editor.post("/ui/briefs", data={**data, "summary": "{"})
        self.assertEqual(failed.status_code, 422)
        self.assertIn("Fill weekday tables", failed.text)
        self.assertRegex(editor.post("/ui/briefs", data=data).text, r"Draft 1\s+<span[^>]*>Pending review")

    def test_A09_operator_retry(self):
        app.state.provider.script = [http_error(503)] * 3
        editor, operator = self.client("editor"), self.client("operator")
        with patch("draftlane.service.process_run.__defaults__", (lambda s: None,)):
            run = editor.post(f"/briefs/{self.brief_id}/generate", headers={"Idempotency-Key": "r"}).json()["run_id"]
        self.assertEqual(editor.get(f"/runs/{run}").json()["error_code"], "http_503")
        self.assertEqual(editor.post(f"/runs/{run}/retry").status_code, 403)
        self.assertIn("Retry", operator.get("/ui/runs").text)
        self.assertEqual(operator.post(f"/runs/{run}/retry").status_code, 202)
        self.assertEqual(self.value("SELECT MAX(version) FROM drafts"), 2)

    def test_C06_failures_keep_the_approval_and_stay_readable(self):
        reviewer, operator = self.client("reviewer"), self.client("operator")
        with patch("draftlane.service.os.replace", side_effect=OSError("disk full")):
            done = reviewer.post(f"/drafts/{self.draft_id}/review", json=self.decision())
        self.assertEqual(done.json(), {"status": "approved"})
        self.assertIn("Waiting", operator.get("/ui/outbox").text)
        operator.post("/ui/outbox/export", data={"csrf": operator.csrf})
        self.assertEqual(self.value("SELECT status FROM drafts"), "exported")
        with patch("draftlane.web.service.load_brief", side_effect=sqlite3.OperationalError("disk I/O error")):
            page = operator.get(f"/ui/briefs/{self.brief_id}")
        self.assertEqual(page.status_code, 503)
        self.assertNotIn("disk I/O", page.text)

    def test_C01_demo_repeats_cleanly(self):
        reset(self.path)
        migrate(self.path)
        seed(self.path, "test-only")
        self.assertEqual((self.value("SELECT COUNT(*) FROM users"), self.value("SELECT COUNT(*) FROM drafts")),
                         (len(USERS), 1))


if __name__ == "__main__":
    unittest.main()
