"""Plain-HTTP client for H&M's availability endpoint.

H&M's availability API (``ofg.hm.com``) answers a plain ``GET`` with JSON and is
**not** behind Akamai - only the storefront pages (``www2.hm.com``) are. So the
checker doesn't need a real-browser session at all; this lightweight ``urllib``
client is a drop-in replacement for :class:`BrowserSession`'s
``fetch_json`` / ``refresh_session`` interface (async so ``HmChecker`` is
unchanged), mirroring the Reserved/Mango approach.
"""

import asyncio
import gzip
import json
import logging
import urllib.error
import urllib.request
import zlib

from .browser_session import ApiError, AuthenticationError


logger = logging.getLogger(__name__)

# H&M's WAF returns 403 for Chrome UA strings but accepts Firefox, so H&M gets
# its own default rather than borrowing the Zara (Chrome) user agent.
_DEFAULT_HM_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:154.0) "
    "Gecko/20100101 Firefox/154.0"
)


class HmClient:
    """Async drop-in for BrowserSession that fetches H&M JSON over plain HTTP."""

    def __init__(
        self, user_agent: str = _DEFAULT_HM_UA, timeout: int = 30, proxy: str | None = None
    ):
        self.user_agent = user_agent or _DEFAULT_HM_UA
        self.timeout = timeout
        # H&M blocks datacenter IPs, so a residential proxy is usually required
        # on a VPS. An http://user:pass@host:port URL routes every request
        # through it; None uses the machine's own IP directly.
        self.proxy = proxy or None
        if self.proxy:
            handler = urllib.request.ProxyHandler(
                {"http": self.proxy, "https": self.proxy}
            )
            self._opener = urllib.request.build_opener(handler)
        else:
            self._opener = urllib.request.build_opener()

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
                # H&M's WAF rejects requests that don't advertise compression
                # with a 403, so this header is required (not just an optimization).
                "Accept-Encoding": "gzip, deflate",
            },
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read()
                body = self._decode(raw, resp.headers.get("Content-Encoding", ""))
        except urllib.error.HTTPError as e:
            raw = e.read() if e.fp else b""
            body = self._decode(raw, e.headers.get("Content-Encoding", "") if e.headers else "")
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

    @staticmethod
    def _decode(raw: bytes, content_encoding: str) -> str:
        """Decompress a response body per its Content-Encoding, then decode UTF-8."""
        enc = content_encoding.lower()
        try:
            if "gzip" in enc:
                raw = gzip.decompress(raw)
            elif "deflate" in enc:
                raw = zlib.decompress(raw)
        except (OSError, zlib.error):
            # Not actually compressed (or already decoded) - fall back to raw bytes.
            pass
        return raw.decode("utf-8", errors="replace")
