from datetime import datetime
import math
from typing import Optional
from pydantic import BaseModel, Field, model_validator

class InventoryItemCreate(BaseModel):
    name: str = Field(..., max_length=100)
    sku: str = Field(..., description="Unique product stock code")
    description: Optional[str] = None
    
    cost_price: float = Field(..., ge=0.0)
    retail_price: float = Field(..., ge=0.0)
    alert_threshold: int = Field(default=5, ge=0)
    
    supplier_name: Optional[str] = None


class StockInRequest(BaseModel):
    quantity: int = Field(..., gt=0, description="Number of units added")
    unit_cost: float = Field(..., ge=0.0, description="Actual purchase cost per unit")
    notes: Optional[str] = None


class StockReconciliationRequest(BaseModel):
    physical_count: int = Field(..., ge=0, description="Manual physical count observed")
    notes: Optional[str] = None


class InventoryPurchaseRequest(BaseModel):
    inventory_id: Optional[str] = None
    product_id: Optional[str] = None
    custom_product_name: Optional[str] = Field(default=None, max_length=150)
    brand_id: Optional[str] = None
    custom_brand_name: Optional[str] = Field(default=None, max_length=100)
    buying_price: float = Field(..., ge=0)
    selling_price: Optional[float] = Field(default=None, ge=0)
    quantity: int = Field(..., gt=0)
    category: str = Field(default="General", max_length=80)
    product_type: Optional[str] = Field(default="SELLING", max_length=20)
    min_threshold: int = Field(default=5, ge=0)
    notes: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_purchase_fields(self) -> "InventoryPurchaseRequest":
        self.product_type = (self.product_type or "SELLING").strip().upper()
        if self.product_type not in {"SELLING", "SERVICE"}:
            raise ValueError("product_type must be either SELLING or SERVICE")
        if not math.isfinite(self.buying_price) or self.buying_price < 0:
            raise ValueError("Buying price must be a non-negative number")
        if self.selling_price is not None:
            if not math.isfinite(self.selling_price) or self.selling_price < 0:
                raise ValueError("Selling price must be a valid non-negative number")
            if self.product_type == "SELLING" and self.selling_price <= 0:
                raise ValueError("Selling price must be strictly greater than ₹0 for selling products")
        if self.brand_id is not None:
            self.brand_id = self.brand_id.strip() or None
        if self.product_id is not None:
            self.product_id = self.product_id.strip() or None
        if self.custom_product_name is not None:
            self.custom_product_name = self.custom_product_name.strip() or None
        if self.custom_brand_name is not None:
            self.custom_brand_name = self.custom_brand_name.strip() or None
        self.category = (self.category or "General").strip() or "General"
        return self


class InventoryStockUpdateRequest(BaseModel):
    product_name: str = Field(..., min_length=1, max_length=150)
    brand_id: Optional[str] = None
    custom_brand_name: Optional[str] = Field(default=None, max_length=100)
    category: str = Field(default="General", max_length=80)
    product_type: str = Field(default="SELLING", max_length=20)
    buying_price: float = Field(..., ge=0)
    selling_price: float = Field(..., ge=0)
    min_threshold: int = Field(default=5, ge=0)

    @model_validator(mode="after")
    def validate_stock_update(self) -> "InventoryStockUpdateRequest":
        self.product_name = (self.product_name or "").strip()
        if not self.product_name:
            raise ValueError("Product name is required")
        self.product_type = (self.product_type or "SELLING").strip().upper()
        if self.product_type not in {"SELLING", "SERVICE"}:
            raise ValueError("product_type must be either SELLING or SERVICE")
        if not math.isfinite(self.buying_price) or self.buying_price < 0:
            raise ValueError("Buying price must be a non-negative number")
        if not math.isfinite(self.selling_price) or self.selling_price < 0:
            raise ValueError("Selling price must be a valid non-negative number")
        if self.product_type == "SELLING" and self.selling_price <= 0:
            raise ValueError("Selling price must be strictly greater than ₹0 for selling products")
        if self.brand_id is not None:
            self.brand_id = self.brand_id.strip() or None
        if self.custom_brand_name is not None:
            self.custom_brand_name = self.custom_brand_name.strip() or None
        self.category = (self.category or "General").strip() or "General"
        return self


class InventoryUseRequest(BaseModel):
    inventory_id: Optional[str] = None
    product_id: Optional[str] = None
    brand_id: Optional[str] = None
    quantity: int = Field(..., gt=0)
    type: str = Field(default="USAGE", description="USAGE or SALE")
    reference_id: Optional[str] = None
    notes: Optional[str] = Field(default=None, max_length=500)


class InventoryStockItem(BaseModel):
    id: str
    salon_id: str
    product_id: Optional[str] = None
    brand_id: Optional[str] = None
    product_name: str
    brand_name: Optional[str] = None
    display_name: str
    category: str
    product_type: str = "SELLING"
    stock_quantity: int
    min_threshold: int
    buying_price: float
    selling_price: float
    total_value: float
    status: str
    last_updated: datetime


class InventoryTransactionItem(BaseModel):
    id: str
    salon_id: str
    product_id: Optional[str] = None
    brand_id: Optional[str] = None
    type: str
    quantity: int
    reference_id: Optional[str] = None
    price: Optional[float] = None
    notes: Optional[str] = None
    created_at: datetime
    stock_before: Optional[int] = None
    stock_after: Optional[int] = None
    sold_while_out_of_stock: Optional[bool] = None
    product_name: Optional[str] = None
    brand_name: Optional[str] = None


class InventoryOverview(BaseModel):
    total_products: int
    low_stock_alerts: int
    critical_alerts: int
    category_breakdown: list[dict]
    brand_distribution: list[dict]
    usage_trend: list[dict]
    warnings: list[dict]


class InventoryReports(BaseModel):
    total_purchase_cost: float
    usage_cost_summary: float
    profit_impact_estimation: float
    category_consumption: list[dict]
    brand_spending: list[dict]
    transactions: list[InventoryTransactionItem]
