"""Run in the built image with networking disabled and no real databases."""
import tempfile
import unittest
from pathlib import Path

import httpx

from app.api.chat_session_store import SessionStore
from app.main import app
from app.config import settings


class Smoke(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app.state.sessions = SessionStore(Path(folder.name) / "test.sqlite")
        origin = settings.CHAT_ALLOWED_ORIGINS[0]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                        base_url=origin, headers={"Origin": origin})
        self.addAsyncCleanup(self.client.aclose)

    async def test_liveness(self):
        response = await self.client.get("/health/live")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "alive")

    async def test_admin_requires_credentials(self):
        response = await self.client.get("/api/admin/board")
        self.assertIn(response.status_code, (401, 403))

    async def test_new_session(self):
        response = await self.client.post("/v1/chat/sessions", json={
            "language": "en", "pageContext": {"pageKey": "home"}
        })
        self.assertIn(response.status_code, (200, 201), response.text)

    async def test_untrusted_origin(self):
        response = await self.client.post("/v1/chat/sessions",
            headers={"Origin":"https://outside.example.invalid"},
            json={"language":"en","pageContext":{"pageKey":"home"}})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"],"forbidden_origin")
