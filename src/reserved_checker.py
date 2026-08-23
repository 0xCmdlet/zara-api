"""Reserved availability checker orchestration.

Fetches each tracked product once via the plain-HTTP Reserved client, matches
the tracked size names against the returned ``sizes`` list, and notifies on a
transition into stock. Reuses ``EmailNotifier`` / ``CsvLogger`` and the generic
string-keyed state manager (``MangoStateManager``), and applies the same
exponential backoff + admin alert on blocked/non-200 responses as Mango.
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
from .reserved_client import ReservedAccessDenied, ReservedClient, ReservedError
from .reserved_models import ReservedProduct


logger = logging.getLogger(__name__)


# Exponential cooldown applied when a non-200 / blocked response is seen.
_BACKOFF_SCHEDULE = [120, 240, 480]  # 2m -> 4m -> 8m (then capped at 8m)

# At or below this many units in stock, report the size as "low on stock".
_LOW_STOCK_THRESHOLD = 3


class ReservedChecker:
    """Orchestrates Reserved availability checks and notifications."""

    def __init__(
        self,
        products: list[ReservedProduct],
        env_config: EnvConfig,
        client: ReservedClient,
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
            email_to=env_config.reserved_email_to or env_config.email_to,
            admin_email=env_config.admin_email,
            brand="Reserved",
        )
        self.csv_logger = CsvLogger("reserved_availability_log.csv")

    @staticmethod
    def _status_for(size: dict) -> str:
        """Map one size entry to an availability status string."""
        if not size.get("isInStock"):
            return "out_of_stock"
        qty = size.get("stockQuantity")
        if isinstance(qty, int) and 0 < qty <= _LOW_STOCK_THRESHOLD:
            return "low_on_stock"
        return "in_stock"

    def _notify(
        self, product: ReservedProduct, status: str, size_label: str, sku: str
    ) -> bool:
        """Send an availability notification (or log it under --dry-run)."""
        adapted = Product(
            name=product.display_name,
            link=product.link or product.endpoint,
            api_endpoint=product.endpoint,
            size=size_label,
            sku=0,  # Reserved SKUs are alphanumeric; the notifier only displays it.
        )
        avail = SkuAvailability(sku=0, availability=status)  # type: ignore[arg-type]
        if self.dry_run:
            logger.info(
                f"[dry-run] would notify for {sku} ({status}, {size_label})"
            )
            return True
        sent = self.notifier.send_notification(adapted, avail)
        if sent:
            self.csv_logger.log_availability(adapted, avail)
        return sent

    def _process_specific(
        self, product: ReservedProduct, sizes_by_name: dict[str, dict]
    ) -> None:
        """Notify per tracked size (specific-size mode)."""
        for size_name in product.sizes:
            size = sizes_by_name.get(size_name)
            if size is None:
                logger.warning(
                    f"{product.product_sku}: size '{size_name}' not found in response "
                    f"(recording unknown, no notify)"
                )
                self.state.update(f"{product.product_sku}-{size_name}", None, notified=False)
                continue

            status = self._status_for(size)
            available = status in ("in_stock", "low_on_stock")
            key = f"{product.product_sku}-{size_name}"
            notify = self.state.should_notify(key, available)
            logger.info(
                f"{key} ({product.display_name}): {status} (notify: {notify})"
            )
            notified = False
            if notify:
                notified = self._notify(
                    product, status, size_name, size.get("sku", product.product_sku)
                )
                if notified and not self.dry_run:
                    logger.info(f"Notification sent for {key}")
            self.state.update(key, available, notified=notified)

    def _process_any(
        self, product: ReservedProduct, sizes_by_name: dict[str, dict]
    ) -> None:
        """Notify when *any* size is in stock (watch-any mode)."""
        in_stock = [n for n, s in sizes_by_name.items() if s.get("isInStock")]
        low = [
            n
            for n in in_stock
            if self._status_for(sizes_by_name[n]) == "low_on_stock"
        ]
        available = bool(in_stock)
        status = "in_stock" if (set(in_stock) - set(low)) else (
            "low_on_stock" if low else "out_of_stock"
        )
        key = f"{product.product_sku}-any"
        notify = self.state.should_notify(key, available)
        logger.info(
            f"{key} ({product.display_name}): {status}, "
            f"{len(in_stock)} size(s) available (notify: {notify})"
        )
        notified = False
        if notify:
            size_label = f"{len(in_stock)} size(s): {', '.join(sorted(in_stock))}"
            notified = self._notify(product, status, size_label, product.product_sku)
            if notified and not self.dry_run:
                logger.info(f"Notification sent for {key}")
        self.state.update(key, available, notified=notified)

    def _keys(self, product: ReservedProduct) -> list[str]:
        """State keys for a product (used to record 'unknown' on fetch errors)."""
        if product.watch_any:
            return [f"{product.product_sku}-any"]
        return [f"{product.product_sku}-{s}" for s in product.sizes]

    def check_once(self) -> tuple[bool, Optional[str]]:
        """Check every tracked product once, sequentially with a delay between.

        Returns ``(had_error, last_error)`` so the caller can apply a cooldown
        and alert the admin on blocked/non-200 responses.
        """
        logger.info(f"Checking {len(self.products)} Reserved product(s)")
        had_error = False
        last_error: Optional[str] = None
        for i, product in enumerate(self.products):
            try:
                data = self.client.fetch(product)
            except ReservedAccessDenied as e:
                logger.warning(f"{product.product_sku}: {e} (recording unknown, no notify)")
                data = None
                had_error = True
                last_error = f"{product.product_sku}: {e}"
            except ReservedError as e:
                logger.error(f"{product.product_sku}: {e}")
                data = None
                had_error = True
                last_error = f"{product.product_sku}: {e}"

            if data is None:
                for key in self._keys(product):
                    self.state.update(key, None, notified=False)
            else:
                sizes_by_name = {
                    s.get("sizeName"): s for s in data.get("sizes", []) if s.get("sizeName")
                }
                if product.watch_any:
                    self._process_any(product, sizes_by_name)
                else:
                    self._process_specific(product, sizes_by_name)

            # Never persist state under --dry-run: it's a no-op test and must
            # not suppress a later real run's first notification.
            if not self.dry_run:
                self.state.save()

            # Space out requests to stay polite.
            if i < len(self.products) - 1:
                time.sleep(self.delay_between)

        return had_error, last_error

    def _alert_admin(self, error_message: Optional[str], cooldown: int) -> None:
        """Email the admin that a non-200 / blocked response was received."""
        subject = "[RESERVED CHECKER] Non-200 / blocked response received"
        body = (
            "The Reserved availability checker received a non-200 / blocked "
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
            f"Starting continuous Reserved checking "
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
