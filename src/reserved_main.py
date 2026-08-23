"""Entry point for the Reserved availability checker.

Reserved's product API answers a plain HTTP GET (no Akamai browser session),
so this uses the same lightweight urllib client model as Mango.

Run continuously (check every 60s, 5s between items):
    python -m src.reserved_main

Test one cycle without sending emails:
    python -m src.reserved_main --once --dry-run
"""

import argparse
import json
import logging
import logging.handlers
import sys
from pathlib import Path

from .config import load_env_config
from .main import setup_logging
from .reserved_checker import ReservedChecker
from .reserved_client import ReservedClient
from .reserved_models import ReservedProductsConfig
from .mango_state import MangoStateManager


def load_reserved_products(config_path: str) -> list:
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    config = ReservedProductsConfig(**data)
    if not config.products:
        raise ValueError("No products defined in configuration file")
    return config.products


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Reserved Availability Checker")
    parser.add_argument("--once", action="store_true", help="Run once and exit")
    parser.add_argument(
        "--interval", type=int, default=60, help="Seconds between full cycles (default 60)"
    )
    parser.add_argument(
        "--delay", type=float, default=5.0,
        help="Seconds between per-product requests (default 5)",
    )
    parser.add_argument(
        "--config", type=str, default="reserved_products.json",
        help="Path to Reserved products config (default reserved_products.json)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Detect only; don't email")
    parser.add_argument(
        "--log-level", type=str, choices=["DEBUG", "INFO", "WARNING", "ERROR"],
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    try:
        env_config = load_env_config()
    except Exception as e:
        logging.error(f"Failed to load environment configuration: {e}")
        sys.exit(1)

    setup_logging(args.log_level or env_config.log_level)
    logger = logging.getLogger(__name__)
    logger.info("=" * 60)
    logger.info("Reserved Product Availability Checker Starting")
    logger.info("=" * 60)

    try:
        products = load_reserved_products(args.config)
        logger.info(f"Loaded {len(products)} product(s) from {args.config}")
    except Exception as e:
        logger.error(f"Failed to load products: {e}")
        sys.exit(1)

    client = ReservedClient(
        user_agent=env_config.zara_user_agent,
        timeout=env_config.browser_timeout,
    )
    state = MangoStateManager("reserved_state.json")
    checker = ReservedChecker(
        products=products,
        env_config=env_config,
        client=client,
        state=state,
        delay_between=args.delay,
        dry_run=args.dry_run,
    )

    try:
        if args.once:
            logger.info("Running in single-check mode")
            checker.check_once()
            logger.info("Check completed. Exiting.")
        else:
            checker.run_continuous(args.interval)
    except KeyboardInterrupt:
        logger.info("Interrupted by user; state saved.")
        state.save()
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        state.save()
        sys.exit(1)


if __name__ == "__main__":
    main()
