"""Minimal HTTP client for Reserved's product/stock endpoint.

Like Mango (and unlike Zara/H&M), Reserved's product API answers a plain ``GET``
with JSON - no Akamai browser session required. One request per check keeps us
polite and well under any rate limit.

The response carries a ``sizes`` list; each size reports ``isInStock`` and
``stockQuantity`` for that size.
"""

import json
import logging
import urllib.error
import urllib.request

from .reserved_models import ReservedProduct


logger = logging.getLogger(__name__)


class ReservedError(Exception):
    """Base error fetching Reserved product data."""


class ReservedAccessDenied(ReservedError):
    """The WAF/CDN blocked the request (403 / Access Denied) - back off."""


class ReservedClient:
    """Performs one product lookup per call via the JSON endpoint."""

    def __init__(self, user_agent: str, timeout: int = 30):
        self.user_agent = user_agent
        self.timeout = timeout

    def fetch(self, product: ReservedProduct) -> dict:
        """GET the raw product JSON (including per-size stock) for a product."""
        req = urllib.request.Request(
            product.endpoint,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "application/json",
                "Accept-Language": "de-DE,de;q=0.9",
                "Referer": product.link or "https://www.reserved.com/de/de/",
                "Origin": "https://www.reserved.com",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace") if e.fp else ""
            if e.code in (401, 403) or "Access Denied" in body:
                raise ReservedAccessDenied(
                    f"Blocked by Reserved WAF (status {e.code}); slow down."
                )
            raise ReservedError(
                f"HTTP {e.code} for {product.product_sku}: {body[:200]}"
            )
        except urllib.error.URLError as e:
            raise ReservedError(f"Network error for {product.product_sku}: {e.reason}")

        if "Access Denied" in body:
            raise ReservedAccessDenied(
                "Blocked by Reserved WAF (Access Denied); slow down."
            )

        try:
            return json.loads(body)
        except json.JSONDecodeError as e:
            raise ReservedError(f"Invalid JSON for {product.product_sku}: {e}")
