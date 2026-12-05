"""Uniqlo availability checker orchestration.

Fetches each tracked product once via the plain-HTTP Uniqlo client, matches the
tracked color and size names against ``result.l2s``, and notifies on a
transition into stock. Reuses ``EmailNotifier`` / ``CsvLogger`` and the generic
string-keyed state manager.
"""

import logging
import time
from datetime import datetime
from typing import Optional

from .config import EnvConfig
from .csv_logger import CsvLogger
from .mango_state import MangoStateManager
from .models import Product, SkuAvailability
from .notifier import EmailNotifier
from .uniqlo_client import UniqloAccessDenied, UniqloClient, UniqloError
from .uniqlo_models import UniqloProduct


logger = logging.getLogger(__name__)


# Exponential cooldown applied when a non-200 / blocked response is seen.
_BACKOFF_SCHEDULE = [120, 240, 480]  # 2m -> 4m -> 8m (then capped at 8m)
_IN_STOCK_CODES = {"IN_STOCK", "LOW_STOCK", "STOCK_IN", "STOCK_LOW"}
_OUT_OF_STOCK_CODES = {"STOCK_OUT", "OUT_OF_STOCK"}
_SIZE_DISPLAY_NAMES = {
    "001": "XXS",
    "002": "XS",
    "003": "S",
    "004": "M",
    "005": "L",
    "006": "XL",
    "007": "XXL",
}


class UniqloChecker:
    """Orchestrates Uniqlo availability checks and notifications."""

    def __init__(
        self,
        products: list[UniqloProduct],
        env_config: EnvConfig,
        client: UniqloClient,
        state: MangoStateManager,
        delay_between: float = 5.0,
        dry_run: bool = False,
    ):
        self.products = products
        self.client = client
        self.state = state
        self.delay_between = delay_between
        self.dry_run = dry_run

        self.notifier = EmailNotifier(
            smtp_host=env_config.smtp_host,
            smtp_port=env_config.smtp_port,
            smtp_username=env_config.smtp_username,
            smtp_password=env_config.smtp_password,
            email_from=env_config.email_from,
            email_to=env_config.uniqlo_email_to or env_config.email_to,
            admin_email=env_config.admin_email,
            brand="Uniqlo",
        )
        self.csv_logger = CsvLogger("uniqlo_availability_log.csv")

    @staticmethod
    def _norm_token(value: str) -> str:
        """Compare color codes and names without case or leading zeros."""
        token = value.strip().casefold()
        if token.startswith("col"):
            token = token[3:]
        if token.isdigit():
            return token.lstrip("0") or "0"
        return token

    def _color_matches(self, product: UniqloProduct, row: dict) -> bool:
        if not product.color:
            return True
        color = row.get("color") or {}
        want = self._norm_token(product.color)
        candidates = [
            color.get("displayCode") or "",
            color.get("name") or "",
            color.get("code") or "",
        ]
        return any(self._norm_token(c) == want for c in candidates if c)

    @staticmethod
    def _size_name(row: dict) -> str:
        size = row.get("size") or {}
        return str(
            size.get("name")
            or _SIZE_DISPLAY_NAMES.get(str(size.get("displayCode") or ""))
            or ""
        )

    def _rows_for_size(self, rows: list[dict], size_name: str) -> list[dict]:
        want = size_name.strip().casefold()
        return [row for row in rows if self._size_name(row).casefold() == want]

    @staticmethod
    def _stock_code(row: dict, stocks: dict) -> Optional[str]:
        """Read the actual online stock status for one L2 variant."""
        l2_id = row.get("l2Id")
        stock = stocks.get(l2_id) if l2_id else None
        code = stock.get("statusCode") if isinstance(stock, dict) else None
        return code.upper() if isinstance(code, str) else None

    @classmethod
    def _status_for(cls, rows: list[dict], stocks: dict) -> Optional[str]:
        """Map matching variant stock records to a status; unknown stays unknown."""
        if not rows:
            return None
        codes = [cls._stock_code(row, stocks) for row in rows]
        if any(code in _IN_STOCK_CODES for code in codes):
            return "in_stock"
        if all(code in _OUT_OF_STOCK_CODES for code in codes):
            return "out_of_stock"
        return None

    @classmethod
    def _size_label(cls, rows: list[dict], fallback: str, stocks: dict) -> str:
        parts = []
        for row in rows:
            if cls._stock_code(row, stocks) not in _IN_STOCK_CODES:
                continue
            color_obj = row.get("color") or {}
            color = color_obj.get("name") or color_obj.get("displayCode") or ""
            size = cls._size_name(row) or fallback
            parts.append(f"{color} {size}".strip())
        return ", ".join(parts) or fallback

    def _notify(
        self, product: UniqloProduct, status: str, size_label: str, sku: str
    ) -> bool:
        """Send an availability notification (or log it under --dry-run)."""
        adapted = Product(
            name=product.display_name,
            link=product.link or product.page_url,
            api_endpoint=product.endpoint,
            size=size_label,
            sku=int(sku) if str(sku).isdigit() else 0,
        )
        avail = SkuAvailability(sku=adapted.sku, availability=status)  # type: ignore[arg-type]
        if self.dry_run:
            logger.info(
                f"[dry-run] would notify for {product.product_id} "
                f"({status}, {size_label})"
            )
            return True
        sent = self.notifier.send_notification(adapted, avail)
        if sent:
            self.csv_logger.log_availability(adapted, avail)
        return sent

    def _key(self, product: UniqloProduct, size: str = "any") -> str:
        color = product.color.strip().casefold() if product.color else "any"
        return f"{product.product_id}-{color}-{size}"

    def _record(
        self,
        product: UniqloProduct,
        key: str,
        status: Optional[str],
        size_label: str,
        sku: str,
    ) -> None:
        if status is None:
            self.state.update(key, None, notified=False)
            return
        available = status == "in_stock"
        notify = self.state.should_notify(key, available)
        logger.info(
            f"{key} ({product.display_name}): {status} (notify: {notify})"
        )
        notified = False
        if notify:
            notified = self._notify(product, status, size_label, sku)
            if notified and not self.dry_run:
                logger.info(f"Notification sent for {key}")
        self.state.update(key, available, notified=notified)

    def _process(self, product: UniqloProduct, data: dict) -> None:
        rows = data.get("l2s") or []
        stocks = data.get("stocks") or {}
        if not isinstance(stocks, dict):
            stocks = {}
        matched = [row for row in rows if self._color_matches(product, row)]
        if product.color and not matched:
            logger.warning(
                f"{product.product_id}: color '{product.color}' not found in response "
                f"(recording unknown, no notify)"
            )
            self.state.update(self._key(product), None, notified=False)
            return

        if product.watch_any:
            status = self._status_for(matched, stocks)
            selling = [
                row for row in matched
                if self._stock_code(row, stocks) in _IN_STOCK_CODES
            ]
            sku = str(selling[0].get("l2Id") or "0") if selling else "0"
            self._record(
                product,
                self._key(product),
                status,
                self._size_label(matched, "any", stocks),
                sku,
            )
            return

        for size_name in product.sizes:
            size_rows = self._rows_for_size(matched, size_name)
            if not size_rows:
                logger.warning(
                    f"{product.product_id}: size '{size_name}' not found in response "
                    f"(recording unknown, no notify)"
                )
                self.state.update(self._key(product, size_name), None, notified=False)
                continue
            status = self._status_for(size_rows, stocks)
            selling = [
                row for row in size_rows
                if self._stock_code(row, stocks) in _IN_STOCK_CODES
            ]
            sku = str((selling or size_rows)[0].get("l2Id") or "0")
            self._record(
                product,
                self._key(product, size_name),
                status,
                self._size_label(size_rows, size_name, stocks),
                sku,
            )

    def _keys(self, product: UniqloProduct) -> list[str]:
        if product.watch_any:
            return [self._key(product)]
        return [self._key(product, size) for size in product.sizes]

    def check_once(self) -> tuple[bool, Optional[str]]:
        """Check every tracked product once, sequentially with a delay between.

        Returns ``(had_error, last_error)`` so the caller can apply a cooldown
        and alert the admin on blocked/non-200 responses.
        """
        logger.info(f"Checking {len(self.products)} Uniqlo product(s)")
        had_error = False
        last_error: Optional[str] = None
        for i, product in enumerate(self.products):
            try:
                data = self.client.fetch(product)
            except UniqloAccessDenied as e:
                logger.warning(
                    f"{product.product_id}: {e} (recording unknown, no notify)"
                )
                data = None
                had_error = True
                last_error = f"{product.product_id}: {e}"
            except UniqloError as e:
                logger.error(f"{product.product_id}: {e}")
                data = None
                had_error = True
                last_error = f"{product.product_id}: {e}"

            if data is None:
                for key in self._keys(product):
                    self.state.update(key, None, notified=False)
            else:
                self._process(product, data)

            # Never persist state under --dry-run: it's a no-op test and must
            # not suppress a later real run's first notification.
            if not self.dry_run:
                self.state.save()

            if i < len(self.products) - 1:
                time.sleep(self.delay_between)

        return had_error, last_error

    def _alert_admin(self, error_message: Optional[str], cooldown: int) -> None:
        """Email the admin that a non-200 / blocked response was received."""
        subject = "[UNIQLO CHECKER] Non-200 / blocked response received"
        body = (
            "The Uniqlo availability checker received a non-200 / blocked "
            "response and is entering an exponential cooldown.\n\n"
            f"Error: {error_message or 'unknown'}\n"
            f"Time (UTC): {datetime.utcnow().isoformat()}Z\n"
            f"Cooldown before next attempt: {cooldown}s\n\n"
            "Backoff schedule: 2m -> 4m -> 8m (capped). This alert is sent once "
            "per error episode; it resets after a successful cycle."
        )
        self.notifier.send_admin_alert(subject, body)

    def run_continuous(self, interval_seconds: int) -> None:
        logger.info(
            f"Starting continuous Uniqlo checking "
            f"(interval: {interval_seconds}s, delay between items: {self.delay_between}s)"
        )
        backoff_idx = 0
        in_error = False
        while True:
            had_error, last_error = self.check_once()

            if had_error:
                cooldown = _BACKOFF_SCHEDULE[min(backoff_idx, len(_BACKOFF_SCHEDULE) - 1)]
                if not in_error:
                    self._alert_admin(last_error, cooldown)
                    in_error = True
                backoff_idx += 1
                logger.warning(
                    f"Error/blocked response detected; backing off {cooldown}s "
                    f"before retry (escalation step {backoff_idx})"
                )
                time.sleep(cooldown)
            else:
                if in_error:
                    logger.info("Recovered from error state; resuming normal interval")
                in_error = False
                backoff_idx = 0
                logger.info(f"Waiting {interval_seconds}s until next check...")
                time.sleep(interval_seconds)
