from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from app.models.billing import Payment, PaymentBreakdownItem
from app.schemas.tip import TipEntryInput

ALLOWED_INDIVIDUAL_PAYMENT_METHODS = {"CASH", "UPI", "CARD"}


def quantize_currency(value: Any) -> float:
    """Validate finite numeric value and round to 2-decimal currency precision."""
    if isinstance(value, bool):
        raise ValueError("Payment amount must be a valid number")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Payment amount must be a valid number") from exc
    if not math.isfinite(num):
        raise ValueError("Payment amount must be a finite number")
    if num < 0:
        raise ValueError("Payment amounts must be non-negative")
    try:
        dec = Decimal(str(num)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("Payment amount must be a valid decimal number") from exc
    return float(dec)


class PaymentSplitInput(BaseModel):
    method: str = Field(..., description="CASH, UPI, or CARD")
    amount: float = Field(..., ge=0.0)
    transaction_reference: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def accept_payment_method_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "method" not in data and "payment_method" in data:
            return {**data, "method": data.get("payment_method")}
        return data

    @field_validator("method")
    @classmethod
    def validate_method(cls, v: str) -> str:
        normalized = (v or "").strip().upper()
        if normalized not in ALLOWED_INDIVIDUAL_PAYMENT_METHODS:
            raise ValueError(
                f"Invalid payment method '{v}'. Allowed split payment methods: CASH, UPI, CARD"
            )
        return normalized

    @field_validator("amount", mode="before")
    @classmethod
    def validate_amount(cls, v: Any) -> float:
        if v is None or v == "":
            raise ValueError("Payment amount is required")
        return quantize_currency(v)


def merge_split_payments(entries: Optional[List[PaymentSplitInput]]) -> List[Dict[str, Any]]:
    """
    Merge positive split payment entries by method while preserving order.
    Zero-amount entries are filtered out after validation.
    """
    if not entries:
        return []
    totals: Dict[str, float] = {}
    refs: Dict[str, Optional[str]] = {}
    for entry in entries:
        amt = quantize_currency(entry.amount)
        if amt <= 0:
            continue
        method = entry.method
        totals[method] = float(
            (Decimal(str(totals.get(method, 0.0))) + Decimal(str(amt))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )
        if entry.transaction_reference and method not in refs:
            refs[method] = entry.transaction_reference
    return [
        {"method": method, "amount": amount, "transaction_reference": refs.get(method)}
        for method, amount in totals.items()
        if amount > 0
    ]

class InvoiceItemPayload(BaseModel):
    item_type: str = Field(..., description="SERVICE or PRODUCT")
    item_id: str
    name: str
    quantity: int = Field(default=1, ge=1)
    unit_price: float = Field(..., ge=0.0)
    tax_rate: float = Field(default=0.0, ge=0.0)
    discount: float = Field(default=0.0, ge=0.0)


class InvoiceCreate(BaseModel):
    salon_id: str
    customer_id: str
    appointment_id: Optional[str] = None
    items: List[InvoiceItemPayload] = Field(..., min_items=1)
    tips: List[TipEntryInput] = Field(default_factory=list)
    send_whatsapp: bool = Field(default=False, description="Send outbound WhatsApp message upon billing completion")
    send_bill_pdf: bool = Field(default=False, description="Attach generated invoice PDF to outbound WhatsApp message")

    @model_validator(mode="after")
    def validate_whatsapp_options(self) -> "InvoiceCreate":
        if not self.send_whatsapp:
            self.send_bill_pdf = False
        return self


class InvoiceUpdate(BaseModel):
    items: Optional[List[InvoiceItemPayload]] = None
    tips: Optional[List[TipEntryInput]] = None


class InvoiceCancelRequest(BaseModel):
    reason: Optional[str] = None


class PaymentCreate(BaseModel):
    amount: Optional[float] = Field(default=None, gt=0.0)
    payment_method: Optional[str] = Field(default=None, description="CASH, CARD, UPI, LOYALTY, SPLIT")
    transaction_reference: Optional[str] = None
    payments: Optional[List[PaymentSplitInput]] = None
    idempotency_key: Optional[str] = None

    @model_validator(mode="after")
    def validate_payment_create(self) -> "PaymentCreate":
        if self.payments is not None:
            merged = merge_split_payments(self.payments)
            if not merged:
                raise ValueError("At least one positive payment allocation is required")
            if (self.payment_method or "").strip().upper() == "SPLIT" and len(merged) < 2:
                raise ValueError("Split payment requires at least two payment methods")
            total = round(sum(item["amount"] for item in merged), 2)
            if self.amount is not None and abs(float(self.amount) - total) > 0.01:
                raise ValueError("amount must match total of split payments")
            self.amount = total
            if len(merged) > 1:
                self.payment_method = "SPLIT"
            elif not self.payment_method:
                self.payment_method = merged[0]["method"]
            return self

        if self.amount is None or self.amount <= 0:
            raise ValueError("amount must be greater than 0")
        if not self.payment_method or not self.payment_method.strip():
            raise ValueError("payment_method is required")
        normalized = self.payment_method.strip().upper()
        if normalized == "SPLIT":
            raise ValueError("Split payment requires a payments breakdown with at least two methods")
        if normalized not in ALLOWED_INDIVIDUAL_PAYMENT_METHODS | {"LOYALTY"}:
            raise ValueError(f"Invalid payment method '{self.payment_method}'")
        self.payment_method = normalized
        return self


class RefundCreate(BaseModel):
    amount: float = Field(..., gt=0.0)
    reason: Optional[str] = None
    idempotency_key: Optional[str] = None


class PaymentRecordResponse(BaseModel):
    """
    Backward-compatible response for POST /api/v1/billing/invoices/{id}/payments.

    Retains top-level singular Payment fields (`id`, `amount`, `payment_method`, etc.)
    so existing single-payment clients continue working unchanged, while exposing the
    full split-payment list (`payments`) and updated invoice payment breakdown.
    """

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)

    id: str
    invoice_id: str
    salon_id: str
    tenant_id: Optional[str] = None
    amount: float
    payment_method: str
    status: str
    transaction_reference: Optional[str] = None
    note: Optional[str] = None
    installment_number: Optional[int] = None
    status_after: Optional[str] = None
    paid_amount_after: Optional[float] = None
    remaining_amount_after: Optional[float] = None
    refunded_amount: float = 0.0
    refund_reason: Optional[str] = None
    idempotency_key: Optional[str] = None
    payment_date: datetime
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    payments: List[Payment] = Field(default_factory=list)
    payment_breakdown: List[PaymentBreakdownItem] = Field(default_factory=list)
    is_split_payment: bool = False
    total_paid_in_request: float = 0.0
    invoice_paid_amount: float = 0.0
    invoice_remaining_amount: float = 0.0
    invoice_payment_status: str = "PENDING"
    idempotent_replay: bool = False
