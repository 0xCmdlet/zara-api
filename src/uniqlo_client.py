"""Minimal HTTP client for Uniqlo's commerce product endpoint.

Like Mango and Reserved, the product API answers a plain GET with JSON. The
storefront URL redirects once to ``.../price-groups/00``. Availability for each
color and size is the ``sales`` boolean on ``result.l2s``.
"""

import gzip
import json
import logging
import urllib.error
import urllib.request
import zlib

from .uniqlo_models import UniqloProduct


logger = logging.getLogger(__name__)


class UniqloError(Exception):
    """Base error fetching Uniqlo product data."""


class UniqloAccessDenied(UniqloError):
    """The WAF/CDN blocked the request (403 / Access Denied) - back off."""


class UniqloClient:
    """Performs one product lookup per call via the JSON endpoint."""

    def __init__(self, user_agent: str, timeout: int = 30):
        self.user_agent = user_agent
        self.timeout = timeout

    def fetch(self, product: UniqloProduct) -> dict:
        """GET the product JSON and return its ``result`` object."""
        req = urllib.request.Request(
            product.endpoint,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "application/json",
                "Accept-Language": "de-DE,de;q=0.9",
                "Accept-Encoding": "gzip, deflate",
                "x-fr-clientid": product.client_id,
                "Referer": product.link or product.page_url,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                body = self._decode(raw, resp.headers.get("Content-Encoding", ""))
        except urllib.error.HTTPError as e:
            raw = e.read() if e.fp else b""
            body = self._decode(raw, e.headers.get("Content-Encoding", "") if e.headers else "")
            if e.code in (401, 403) or "Access Denied" in body:
                raise UniqloAccessDenied(
                    f"Blocked by Uniqlo WAF (status {e.code}); slow down."
                )
            raise UniqloError(
                f"HTTP {e.code} for {product.product_id}: {body[:200]}"
            )
        except urllib.error.URLError as e:
            raise UniqloError(f"Network error for {product.product_id}: {e.reason}")

        if "Access Denied" in body:
            raise UniqloAccessDenied(
                "Blocked by Uniqlo WAF (Access Denied); slow down."
            )

        try:
            data = json.loads(body)
        except json.JSONDecodeError as e:
            raise UniqloError(f"Invalid JSON for {product.product_id}: {e}")

        if not isinstance(data, dict) or data.get("status") != "ok":
            raise UniqloError(
                f"Unexpected payload for {product.product_id}: "
                f"{body[:200]}"
            )
        result = data.get("result")
        if not isinstance(result, dict):
            raise UniqloError(f"Missing result for {product.product_id}")
        return result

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
            pass
        return raw.decode("utf-8", errors="replace")
