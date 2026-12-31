"""Public demo mode: separate data, no passwords, and limits."""
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.support import DatabaseTest
from draftlane import hosted
from draftlane.db import SHARED, connect
from draftlane.hosted import Busy
from draftlane.web import app


class HostedTests(DatabaseTest):
    def setUp(self):
        super().setUp()
        hosted.remove_expired(self.db)
        self.later("1 day")
        hosted.remove_expired(self.db)
        for patcher in (patch.object(app.state, "public", True),
                        patch.dict(os.environ, {"DRAFTLANE_PUBLIC_HOST": "demo.example", "CRON_SECRET": "test-secret"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def later(self, interval):
        """Let time pass, by moving every recorded time back."""
        self.db.execute(f"UPDATE {SHARED}.visits SET started = started - %(i)s::interval,"
                        " seen = seen - %(i)s::interval, minute = minute - %(i)s::interval", {"i": interval})

    def schemas(self):
        return self.value("SELECT COUNT(*) FROM pg_namespace WHERE nspname LIKE 'visit%'")

    def visitor(self, role="editor"):
        client = TestClient(app, base_url="https://demo.example", raise_server_exceptions=False)
        self.enter(client, role)
        return client

    def enter(self, client, role, **extra):
        page = client.post("/try", data={"role": role, **extra})
        self.assertEqual(page.status_code, 200)
        client.csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]

    def page(self, client):
        return re.search(r'/ui/briefs/brief_\w+', client.get("/ui").text)[0]

    def reject(self, client):
        path = self.page(client)
        page = client.get(path).text
        fields = dict(re.findall(r'name="(version|content_hash)" value="([^"]+)"', page))
        return client.post(path + "/review", data={"csrf": client.csrf, "outcome": "rejected", "reason": "Test", **fields})

    def test_visitors_never_share_data(self):
        first, second = self.visitor("reviewer"), self.visitor("reviewer")
        self.assertIn("Rejected", self.reject(first).text)
        self.assertNotIn("Rejected", second.get(self.page(second)).text)

    def test_role_switch_generation_and_outbox_stay_in_one_copy(self):
        client = self.visitor("editor")
        page = client.post(self.page(client) + "/generate", data={"csrf": client.csrf, "key": "k"}).text
        self.assertRegex(page, r"Draft 2\s+<span[^>]*>Pending review")
        self.enter(client, "reviewer")
        fields = dict(re.findall(r'name="(version|content_hash)" value="([^"]+)"', client.get(self.page(client)).text))
        client.post(self.page(client) + "/review", data={"csrf": client.csrf, "outcome": "approved", "meaning_verified": "yes", **fields})
        self.assertIn("_v2.csv", client.get("/ui/outbox").text)
        self.assertEqual(self.visitor("reviewer").get("/outbox").json(), [])
        self.enter(client, "editor", fresh="yes")
        self.assertNotIn("Draft 2", client.get(self.page(client)).text)

    def test_a_new_visitor_does_not_hold_up_the_next(self):
        def seed(*args):
            with connect() as other:
                lock = "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS free"
                free.append(other.execute(lock, (SHARED,)).fetchone()["free"])
            return real_seed(*args)
        free, real_seed = [], hosted.seed
        with patch.object(hosted, "seed", seed):
            self.visitor()
        self.assertEqual(free, [True])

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
        self.assertEqual(self.schemas(), 1)
        self.later("61 minutes")
        self.assertEqual(client.get("/ui").status_code, 401)
        self.assertEqual(client.get("/cleanup").status_code, 404)
        self.assertEqual(client.get("/cleanup", headers={"authorization": "Bearer wrong"}).status_code, 404)
        self.assertEqual(self.schemas(), 1)
        self.assertEqual(client.get("/cleanup", headers={"authorization": "Bearer test-secret"}).json(), {"removed": 1})
        self.assertEqual(self.schemas(), 0)

    def test_limits(self):
        client = self.visitor("reviewer")
        with patch.object(hosted, "CHANGES_PER_MINUTE", 2):
            self.reject(client)
            self.reject(client)
            self.assertEqual(self.reject(client).status_code, 429)
            self.later("61 seconds")
            self.assertNotEqual(self.reject(client).status_code, 429)
        with patch.object(hosted, "MAX_SCHEMA_BYTES", 1):
            self.assertEqual(self.reject(client).status_code, 429)
        self.assertEqual(client.post("/try", content=b"x" * 70_000).status_code, 413)
        with patch.object(hosted, "MAX_VISITS", 1), self.assertRaises(Busy):
            hosted.start_visit(self.db)
        with patch.object(hosted, "NEW_VISITS_PER_MINUTE", 1):
            self.later("61 seconds")
            hosted.start_visit(self.db)
            other = TestClient(app, base_url="https://demo.example")
            self.assertEqual(other.post("/try", data={"role": "editor"}).status_code, 429)

    def test_simultaneous_visitors_cannot_both_take_the_last_place(self):
        def arrive(_):
            return TestClient(app, base_url="https://demo.example").post("/try", data={"role": "editor"}).status_code

        with patch.object(hosted, "MAX_VISITS", 1), ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(arrive, range(2))), [200, 429])
        self.assertEqual(self.schemas(), 1)

    def test_local_mode_has_no_demo_door(self):
        with patch.object(app.state, "public", False):
            client = TestClient(app, base_url="http://localhost")
            self.assertEqual(client.post("/try", data={"role": "editor"}).status_code, 404)
            self.assertIn("Password", client.get("/login").text)

    def test_unexpected_errors_stay_readable(self):
        client = self.visitor()
        path = self.page(client)
        with patch("draftlane.web.service.load_brief", side_effect=RuntimeError("inner detail")):
            page = client.get(path)
        self.assertEqual(page.status_code, 500)
        self.assertIn("Something went wrong", page.text)
        self.assertNotIn("inner detail", page.text)


if __name__ == "__main__":
    unittest.main()
