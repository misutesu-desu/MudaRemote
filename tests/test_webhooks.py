import unittest
from unittest import mock

from mudae_core.webhooks import (
    WebhookDispatcher,
    format_webhook_payload,
    sanitize_webhook_text,
)


class _FakeResponse:
    def __init__(self, status_code=204, json_body=None, headers=None):
        self.status_code = status_code
        self._json_body = json_body
        self.headers = headers or {}

    def json(self):
        if isinstance(self._json_body, Exception):
            raise self._json_body
        return self._json_body


class WebhookDispatcherTests(unittest.TestCase):
    def test_sanitize_redacts_discord_tokens_and_escapes_code_fences(self):
        fake_token = ".".join(("A" * 24, "B" * 6, "C" * 32))
        raw = f"Auth failed for token {fake_token} while parsing ```json\n{{}}\n```"
        cleaned = sanitize_webhook_text(raw)
        self.assertNotIn(fake_token, cleaned)
        self.assertIn("[REDACTED_TOKEN]", cleaned)
        self.assertNotIn("```", cleaned)

        # Normal sentences with dots and URLs remain intact.
        normal = "Claimed Rem (450 ka) in #mudae-rolls. Next reset in 1h 20m."
        self.assertEqual(sanitize_webhook_text(normal), normal)

    def test_format_webhook_payload_wraps_sanitized_code_block(self):
        payload = format_webhook_payload("hello ```world```")
        self.assertTrue(payload["content"].startswith("```text\n"))
        self.assertTrue(payload["content"].endswith("\n```"))
        inner = payload["content"][len("```text\n"):-len("\n```")]
        self.assertNotIn("```", inner)

    def test_deliver_chunk_retries_once_on_discord_429_and_caps_wait(self):
        session = mock.Mock()
        session.post.side_effect = [
            _FakeResponse(status_code=429, json_body={"retry_after": 25.0}),
            _FakeResponse(status_code=204),
        ]
        slept = []
        ok = WebhookDispatcher._deliver_chunk(
            session,
            "https://discord.com/api/webhooks/123/abc",
            "Claimed Saber",
            sleep_fn=slept.append,
        )
        self.assertTrue(ok)
        self.assertEqual(session.post.call_count, 2)
        self.assertEqual(slept, [10.0])

    def test_deliver_chunk_reads_retry_after_header_when_json_unavailable(self):
        session = mock.Mock()
        session.post.side_effect = [
            _FakeResponse(status_code=429, json_body=ValueError("no json"), headers={"Retry-After": "1.5"}),
            _FakeResponse(status_code=200),
        ]
        slept = []
        ok = WebhookDispatcher._deliver_chunk(
            session,
            "https://discord.com/api/webhooks/123/abc",
            "Collected kakera",
            sleep_fn=slept.append,
        )
        self.assertTrue(ok)
        self.assertEqual(slept, [1.5])

    def test_deliver_chunk_isolates_network_errors(self):
        session = mock.Mock()
        session.post.side_effect = RuntimeError("connection reset")
        ok = WebhookDispatcher._deliver_chunk(
            session,
            "https://discord.com/api/webhooks/123/abc",
            "line",
        )
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
