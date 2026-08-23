"""Data models for the Reserved availability checker.

Reserved's product endpoint returns a ``sizes`` list, one entry per size:

    {
      "sku": "814II-00X",
      "name": "Bluse mit Kragen",
      "sizes": [
        {"sizeName": "L", "isInStock": true, "stock": true,
         "stockQuantity": 2, "sku": "814II-00X-L", ...},
        ...
      ]
    }

so a tracked item is identified by (product_sku, sizeName). Unlike Zara/H&M,
this endpoint answers a plain HTTP GET (no Akamai browser session needed), so
the checker uses a simple ``urllib`` client like Mango does.
"""

from typing import Optional

from pydantic import BaseModel


class ReservedProduct(BaseModel):
    """A single Reserved product whose sizes we track."""

    # The product SKU, e.g. "814II-00X" (the colorway-level SKU from the URL).
    product_sku: str
    # Size names to watch (as shown on the site: "XS", "S", "M", "L", "XL").
    # Leave empty to watch the whole product and notify as soon as *any* size
    # comes back in stock.
    sizes: list[str] = []
    name: Optional[str] = None
    link: Optional[str] = None
    # Store id in the API path (129 = reserved.com de/de).
    store_id: str = "129"

    @property
    def watch_any(self) -> bool:
        return not self.sizes

    @property
    def endpoint(self) -> str:
        """The product/stock API URL for this product."""
        return f"https://arch.reserved.com/api/{self.store_id}/product/{self.product_sku}"

    @property
    def display_name(self) -> str:
        return self.name or f"Reserved {self.product_sku}"


class ReservedProductsConfig(BaseModel):
    """reserved_products.json file model."""

    products: list[ReservedProduct]
