"""Rate-conscious background delivery for optional Discord webhook logs."""

import queue
import re
import threading
import time


_DISCORD_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,}\b")
_MAX_RATE_LIMIT_WAIT_SECONDS = 10.0


def sanitize_webhook_text(text):
    """Redact Discord tokens and prevent triple backticks from breaking code blocks."""
    cleaned = _DISCORD_TOKEN_RE.sub("[REDACTED_TOKEN]", str(text or ""))
    return cleaned.replace("```", "`\u200b``")


def format_webhook_payload(chunk):
    """Wrap one sanitized chunk inside a Discord text code block."""
    return {"content": "```text\n{}\n```".format(sanitize_webhook_text(chunk))}


def _retry_after_seconds(response):
    """Extract a bounded rate-limit delay from a Discord 429 response."""
    wait = None
    try:
        payload = response.json()
        if isinstance(payload, dict) and payload.get("retry_after") is not None:
            wait = float(payload["retry_after"])
    except Exception:
        wait = None
    if wait is None:
        header = getattr(response, "headers", None) or {}
        raw = header.get("Retry-After") or header.get("retry-after")
        if raw is not None:
            try:
                wait = float(raw)
            except (TypeError, ValueError):
                wait = None
    if wait is None:
        return 1.0
    return max(0.0, min(wait, _MAX_RATE_LIMIT_WAIT_SECONDS))


class WebhookDispatcher:
    _queue = queue.Queue(maxsize=2000)
    _started = False
    _start_lock = threading.Lock()

    @classmethod
    def enqueue(cls, url, line):
        url = str(url or "").strip()
        if not url:
            return
        cls._ensure_started()
        try:
            cls._queue.put_nowait((url, str(line or "")))
        except queue.Full:
            # Remote logging must never block or crash the bot.
            pass

    @classmethod
    def _ensure_started(cls):
        if cls._started:
            return
        with cls._start_lock:
            if cls._started:
                return
            threading.Thread(target=cls._worker, name="MudaRemoteWebhook", daemon=True).start()
            cls._started = True

    @classmethod
    def _deliver_chunk(cls, session, url, chunk, *, sleep_fn=time.sleep):
        payload = format_webhook_payload(chunk)
        for attempt in range(2):
            try:
                response = session.post(url, json=payload, timeout=(3.05, 6.0))
            except Exception:
                # Webhook failures remain isolated from game automation.
                return False
            status_code = getattr(response, "status_code", 200)
            if status_code == 429 and attempt == 0:
                sleep_fn(_retry_after_seconds(response))
                continue
            return 200 <= int(status_code or 0) < 300
        return False

    @classmethod
    def _worker(cls):
        import requests

        session = requests.Session()
        pending = {}
        last_flush = time.monotonic()
        while True:
            timeout = max(0.1, 1.5 - (time.monotonic() - last_flush))
            try:
                url, line = cls._queue.get(timeout=timeout)
                pending.setdefault(url, []).append(line)
            except queue.Empty:
                pass

            now = time.monotonic()
            if not pending or (now - last_flush < 1.5 and all(
                sum(len(line) + 1 for line in lines) < 1500
                for lines in pending.values()
            )):
                continue

            batches, pending = pending, {}
            last_flush = now
            for url, lines in batches.items():
                payload_text = "\n".join(lines)
                while payload_text:
                    chunk = payload_text[:1800]
                    payload_text = payload_text[1800:]
                    if not cls._deliver_chunk(session, url, chunk):
                        break
