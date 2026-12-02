from __future__ import annotations

import math
from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class MasterProductItem(BaseModel):
    id: str
    name: str
    status: str
    created_at: datetime
    updated_at: datetime


class SalonProductCreate(BaseModel):
    product_id: str | None = None
    brand_id: str | None = None
    custom_product_name: str | None = Field(default=None, max_length=150)
    custom_brand_name: str | None = Field(default=None, max_length=100)
    price: float = Field(..., description="Selling price")
    product_type: str = Field(default="SELLING", max_length=20)

    @model_validator(mode="after")
    def validate_product_source(self) -> "SalonProductCreate":
        if self.product_type:
            self.product_type = self.product_type.strip().upper()
        else:
            self.product_type = "SELLING"
        if self.product_type not in {"SELLING", "SERVICE"}:
            raise ValueError("product_type must be either SELLING or SERVICE")

        if self.price is None or not math.isfinite(self.price):
            raise ValueError("Selling price must be a valid number")
        if self.product_type == "SERVICE":
            if self.price < 0:
                raise ValueError("Selling price cannot be negative")
        else:
            if self.price <= 0:
                raise ValueError("Selling price must be strictly greater than ₹0")

        has_product_id = bool((self.product_id or "").strip())
        has_custom_name = bool((self.custom_product_name or "").strip())
        if has_product_id == has_custom_name:
            raise ValueError(
                "Provide either product_id or custom_product_name, but not both"
            )
        if self.product_id is not None:
            self.product_id = self.product_id.strip() or None
        if self.brand_id is not None:
            self.brand_id = self.brand_id.strip() or None
        if self.custom_product_name is not None:
            self.custom_product_name = self.custom_product_name.strip()
        if self.custom_brand_name is not None:
            self.custom_brand_name = self.custom_brand_name.strip()
        return self


class SalonProductUpdate(BaseModel):
    product_id: str | None = None
    brand_id: str | None = None
    custom_product_name: str | None = Field(default=None, max_length=150)
    custom_brand_name: str | None = Field(default=None, max_length=100)
    price: float = Field(..., description="Selling price")
    status: str = Field(default="ACTIVE", max_length=20)
    product_type: str | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def validate_product_source(self) -> "SalonProductUpdate":
        if self.product_type is not None:
            self.product_type = self.product_type.strip().upper() or None
        if self.product_type is not None and self.product_type not in {"SELLING", "SERVICE"}:
            raise ValueError("product_type must be either SELLING or SERVICE")

        effective_type = self.product_type or "SELLING"
        if self.price is None or not math.isfinite(self.price):
            raise ValueError("Selling price must be a valid number")
        if effective_type == "SERVICE":
            if self.price < 0:
                raise ValueError("Selling price cannot be negative")
        else:
            if self.price <= 0:
                raise ValueError("Selling price must be strictly greater than ₹0")

        has_product_id = bool((self.product_id or "").strip())
        has_custom_name = bool((self.custom_product_name or "").strip())
        if has_product_id == has_custom_name:
            raise ValueError(
                "Provide either product_id or custom_product_name, but not both"
            )
        if self.product_id is not None:
            self.product_id = self.product_id.strip() or None
        if self.brand_id is not None:
            self.brand_id = self.brand_id.strip() or None
        if self.custom_product_name is not None:
            self.custom_product_name = self.custom_product_name.strip()
        if self.custom_brand_name is not None:
            self.custom_brand_name = self.custom_brand_name.strip()
        self.status = self.status.strip().upper()
        return self


class SalonProductListItem(BaseModel):
    id: str
    salon_id: str
    product_id: str | None = None
    brand_id: str | None = None
    custom_product_name: str | None = None
    custom_brand_name: str | None = None
    product_name: str
    base_product_name: str | None = None
    brand_name: str | None = None
    price: float
    status: str
    product_type: str = "SELLING"
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime


class SalonProductBulkDelete(BaseModel):
    ids: list[str] = Field(..., min_length=1)
