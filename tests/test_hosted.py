"""Public demo mode: separate data, no passwords, and limits."""
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from draftlane import hosted
from draftlane.cli import seed
from draftlane.db import connect, migrate
from draftlane.hosted import Busy, Visits
from draftlane.web import app


class HostedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = 1000.0
        template = Path(folder.name) / "template.db"
        migrate(template)
        seed(template, "test-only")
        self.visits = Visits(Path(folder.name) / "visits", template, lambda: self.now)
        for patcher in (patch.object(app.state, "visits", self.visits),
                        patch.dict(os.environ, {"DRAFTLANE_PUBLIC_HOST": "demo.example"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def visitor(self, role="editor"):
        client = TestClient(app, base_url="https://demo.example", raise_server_exceptions=False)
        self.enter(client, role)
        return client

    def enter(self, client, role, **extra):
        page = client.post("/try", data={"role": role, **extra})
        self.assertEqual(page.status_code, 200)
        client.csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]

    def reject(self, client):
        page = client.get(self.page).text
        fields = dict(re.findall(r'name="(version|content_hash)" value="([^"]+)"', page))
        return client.post(self.page + "/review", data={"csrf": client.csrf, "outcome": "rejected", "reason": "Test", **fields})

    @property
    def page(self):
        with connect(self.visits.template) as db:
            return "/ui/briefs/" + db.execute("SELECT id FROM briefs").fetchone()[0]

    def test_visitors_never_share_data(self):
        first, second = self.visitor("reviewer"), self.visitor("reviewer")
        self.assertIn("Rejected", self.reject(first).text)
        self.assertNotIn("Rejected", second.get(self.page).text)

    def test_role_switch_generation_and_outbox_stay_in_one_copy(self):
        client = self.visitor("editor")
        page = client.post(self.page + "/generate", data={"csrf": client.csrf, "key": "k"}).text
        self.assertRegex(page, r"Draft 2\s+<span[^>]*>Pending review")
        self.enter(client, "reviewer")
        fields = dict(re.findall(r'name="(version|content_hash)" value="([^"]+)"', client.get(self.page).text))
        client.post(self.page + "/review", data={"csrf": client.csrf, "outcome": "approved", "meaning_verified": "yes", **fields})
        self.assertIn("_v2.csv", client.get("/ui/outbox").text)
        self.assertEqual(len(list(self.visits.folder.glob("*/outbox/*_v2.csv"))), 1)
        self.assertEqual(self.visitor("reviewer").get("/outbox").json(), [])
        self.enter(client, "editor", fresh="yes")
        self.assertNotIn("Draft 2", client.get(self.page).text)

    def test_nothing_opens_without_choosing_a_role(self):
        client = TestClient(app, base_url="https://demo.example")
        page = client.get("/ui")
        self.assertEqual(page.status_code, 401)
        self.assertIn("Try as editor", page.text)
        self.assertNotIn("Password", page.text)
        self.assertEqual(client.post("/try", data={"role": "owner"}).status_code, 404)
        self.assertEqual(client.post("/login", data={"username": "editor", "password": "test-only"}).status_code, 401)
        self.assertEqual(self.visitor().post("/login", data={"username": "editor", "password": "test-only"}).status_code, 404)
        self.assertEqual(client.get("/ui", headers={"host": "other.example"}).status_code, 400)

    def test_cookies_are_protected(self):
        client = TestClient(app, base_url="https://demo.example")
        cookies = client.post("/try", data={"role": "editor"}, follow_redirects=False).headers.get_list("set-cookie")
        self.assertEqual(len(cookies), 2)
        for cookie in cookies:
            for flag in ("HttpOnly", "Secure", "SameSite=strict"):
                self.assertIn(flag, cookie)

    def test_a_visit_expires_and_its_copy_is_deleted(self):
        client = self.visitor()
        self.assertEqual(len(list(self.visits.folder.iterdir())), 1)
        self.now += hosted.IDLE_SECONDS + 1
        self.assertEqual(client.get("/ui").status_code, 401)
        self.assertEqual(list(self.visits.folder.iterdir()), [])

    def test_limits(self):
        client = self.visitor("reviewer")
        with patch.object(hosted, "CHANGES_PER_MINUTE", 2):
            self.reject(client)
            self.reject(client)
            self.assertEqual(self.reject(client).status_code, 429)
            self.now += 61
            self.assertNotEqual(self.reject(client).status_code, 429)
        with patch.object(hosted, "MAX_DATABASE_BYTES", 1):
            self.assertEqual(self.reject(client).status_code, 429)
        self.assertEqual(client.post("/try", content=b"x" * 70_000).status_code, 413)
        with patch.object(hosted, "MAX_VISITS", 1), self.assertRaises(Busy):
            self.visits.start()
        with patch.object(hosted, "NEW_VISITS_PER_MINUTE", 1):
            self.now += 61
            self.visits.start()
            other = TestClient(app, base_url="https://demo.example")
            self.assertEqual(other.post("/try", data={"role": "editor"}).status_code, 429)

    def test_local_mode_has_no_demo_door(self):
        with patch.object(app.state, "visits", None):
            client = TestClient(app, base_url="http://localhost")
            self.assertEqual(client.post("/try", data={"role": "editor"}).status_code, 404)
            self.assertIn("Password", client.get("/login").text)

    def test_unexpected_errors_stay_readable(self):
        client = self.visitor()
        with patch("draftlane.web.service.load_brief", side_effect=RuntimeError("inner detail")):
            page = client.get(self.page)
        self.assertEqual(page.status_code, 500)
        self.assertIn("Something went wrong", page.text)
        self.assertNotIn("inner detail", page.text)


if __name__ == "__main__":
    unittest.main()
