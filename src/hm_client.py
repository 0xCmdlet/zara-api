"""Plain-HTTP client for H&M's availability endpoint.

H&M's availability API (``ofg.hm.com``) answers a plain ``GET`` with JSON and is
**not** behind Akamai - only the storefront pages (``www2.hm.com``) are. So the
checker doesn't need a real-browser session at all; this lightweight ``urllib``
client is a drop-in replacement for :class:`BrowserSession`'s
``fetch_json`` / ``refresh_session`` interface (async so ``HmChecker`` is
unchanged), mirroring the Reserved/Mango approach.
"""

import asyncio
import json
import logging
import urllib.error
import urllib.request

from .browser_session import ApiError, AuthenticationError


logger = logging.getLogger(__name__)


class HmClient:
    """Async drop-in for BrowserSession that fetches H&M JSON over plain HTTP."""

    def __init__(self, user_agent: str, timeout: int = 30):
        self.user_agent = user_agent
        self.timeout = timeout

    # --- BrowserSession-compatible lifecycle (no-ops: nothing to launch) ---
    async def start(self) -> None:
        logger.info("H&M plain-HTTP client ready (no browser session needed)")

    async def refresh_session(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def fetch_json(self, endpoint: str) -> dict:
        """Fetch JSON from an H&M endpoint over plain HTTP (off-thread)."""
        return await asyncio.to_thread(self._get, endpoint)

    def _get(self, endpoint: str) -> dict:
        req = urllib.request.Request(
            endpoint,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "application/json",
                "Accept-Language": "de-DE,de;q=0.9",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace") if e.fp else ""
            if e.code in (401, 403) or "Access Denied" in body:
                raise AuthenticationError(
                    f"Session rejected for {endpoint} (status {e.code})"
                )
            raise ApiError(f"HTTP {e.code} for {endpoint}: {body[:200]}")
        except urllib.error.URLError as e:
            raise ApiError(f"Network error for {endpoint}: {e.reason}")

        if "Access Denied" in body:
            raise AuthenticationError(f"Session rejected for {endpoint} (Access Denied)")

        try:
            return json.loads(body)
        except json.JSONDecodeError as e:
            raise ApiError(f"Invalid JSON from {endpoint}: {e}")
