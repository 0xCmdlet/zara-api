"""Data models for Zara product availability checker"""

from typing import Literal, Optional
from pydantic import BaseModel, HttpUrl, model_validator


class Product(BaseModel):
    """Product configuration model"""
    name: str
    link: HttpUrl
    api_endpoint: HttpUrl
    size: str
    sku: int


class SkuAvailability(BaseModel):
    """SKU availability from API response"""
    sku: int
    availability: Literal["in_stock", "out_of_stock", "low_on_stock"]


class ApiResponse(BaseModel):
    """Zara API response model

    Zara's availability endpoint used to wrap sizes under ``skusAvailability``;
    as of 2026-10 it serves them under ``sizes`` instead (same per-size
    ``sku``/``availability`` fields, plus an unused ``colorId``). Accept either
    key so a mid-rollout response in the old shape still parses.
    """
    skusAvailability: list[SkuAvailability]

    @model_validator(mode="before")
    @classmethod
    def _normalize_sizes_key(cls, data):
        if isinstance(data, dict) and "skusAvailability" not in data and "sizes" in data:
            data = {**data, "skusAvailability": data["sizes"]}
        return data


class ProductState(BaseModel):
    """Product state tracking model"""
    sku: int
    last_status: Literal["in_stock", "out_of_stock", "low_on_stock", "unknown"]
    last_checked: str  # ISO timestamp
    last_notified: Optional[str] = None  # ISO timestamp


class ProductsConfig(BaseModel):
    """Products configuration file model"""
    products: list[Product]
