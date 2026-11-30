import unittest
import asyncio
from unittest.mock import MagicMock, patch
from fastapi import HTTPException

from security.auth import get_current_user, require_admin, require_authenticated_user
from security.rate_limiter import rate_limit_check, _request_history


class TestAuthAndIsolation(unittest.TestCase):
    """Tests for authentication guards, admin permissions, and rate limiting."""

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        _request_history.clear()

    def tearDown(self):
        self.loop.close()

    def test_requires_bearer(self):
        with self.assertRaises(HTTPException) as ctx:
            self.loop.run_until_complete(get_current_user(None))
        self.assertEqual(ctx.exception.status_code, 401)

    @patch.dict("os.environ", {"FIREBASE_PROJECT_ID": "test-project"})
    @patch("security.auth.verify_firebase_token")
    def test_requires_verified_email(self, verify):
        verify.return_value = {"iss": "https://securetoken.google.com/test-project",
                               "sub": "firebase-user", "email": "student@example.org"}
        with self.assertRaises(HTTPException) as ctx:
            self.loop.run_until_complete(get_current_user("Bearer test"))
        self.assertEqual(ctx.exception.status_code, 403)
        verify.return_value["email_verified"] = True
        user = self.loop.run_until_complete(get_current_user("Bearer test"))
        self.assertEqual(user["uid"], "firebase-user")

    def test_require_admin_blocks_regular_user(self):
        regular_user = {"email": "user@example.com", "is_admin": False}
        with self.assertRaises(HTTPException) as ctx:
            self.loop.run_until_complete(require_admin(regular_user))
        self.assertEqual(ctx.exception.status_code, 403)

    def test_require_admin_allows_admin(self):
        admin_user = {"email": "admin@astra.ai", "is_admin": True}
        res = self.loop.run_until_complete(require_admin(admin_user))
        self.assertEqual(res["email"], "admin@astra.ai")

    def test_rate_limiter_triggers_429(self):
        req = MagicMock()
        req.client.host = "192.168.1.100"
        req.headers.get.return_value = None

        # Allow 5 requests in a tight test window
        test_limit = 5
        for _ in range(test_limit):
            rate_limit_check(req, limit=test_limit)

        # 6th request must raise HTTP 429
        with self.assertRaises(HTTPException) as ctx:
            rate_limit_check(req, limit=test_limit)
        self.assertEqual(ctx.exception.status_code, 429)


if __name__ == "__main__":
    unittest.main()
