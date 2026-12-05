"""Data models for the Uniqlo availability checker.

Uniqlo's commerce product endpoint returns one ``l2s`` row per color and size:

    {
      "status": "ok",
      "result": {
        "productId": "E488191-000",
        "l2s": [
          {"color": {"displayCode": "06", "name": "GRAU"},
           "size": {"name": "M"},
           "sales": true}
        ]
      }
    }

``sales`` is the online availability flag for that colorway/size. A tracked
item is identified by ``product_id`` plus an optional color and size list.
"""

from typing import Optional

from pydantic import BaseModel


class UniqloProduct(BaseModel):
    """A single Uniqlo product whose colors and sizes we track.

    ``product_id`` is the id from the product URL, e.g. ``E488191-000``.
    ``color`` matches a color display code (``06``) or name (``GRAU``). Leave
    it empty to watch every color. ``sizes`` are the size labels shown on the
    site (``XS``, ``M``, ``L``). Leave them empty to watch every size.
    """

    product_id: str
    color: Optional[str] = None
    sizes: list[str] = []
    name: Optional[str] = None
    link: Optional[str] = None
    country: str = "de"

    @property
    def watch_any(self) -> bool:
        return not self.sizes

    @property
    def price_group(self) -> str:
        """Price group in the storefront path (``E488191-000`` -> ``00``)."""
        suffix = self.product_id.rsplit("-", 1)[-1] if "-" in self.product_id else ""
        if suffix.isdigit():
            return suffix.lstrip("0").zfill(2) or "00"
        return "00"

    @property
    def endpoint(self) -> str:
        """Product API URL including the online stock data for each variant."""
        return (
            f"https://www.uniqlo.com/{self.country}/api/commerce/v5/"
            f"{self.country}/products/{self.product_id}/price-groups/"
            f"{self.price_group}/l2s?withPrices=true&withStocks=true&"
            "includePreviousPrice=false&httpFailure=true"
        )

    @property
    def page_url(self) -> str:
        """Storefront URL, also sent as the Referer."""
        return (
            f"https://www.uniqlo.com/{self.country}/{self.country}/products/"
            f"{self.product_id}/{self.price_group}"
        )

    @property
    def client_id(self) -> str:
        """``x-fr-clientid`` the DE web app sends (``uq.de.web-spa``)."""
        return f"uq.{self.country}.web-spa"

    @property
    def display_name(self) -> str:
        return self.name or f"Uniqlo {self.product_id}"


class UniqloProductsConfig(BaseModel):
    """uniqlo_products.json file model."""

    products: list[UniqloProduct]
