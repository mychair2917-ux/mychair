import math
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator


def round_money(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


class TipEntryInput(BaseModel):
    tip_id: Optional[str] = Field(default=None)
    staff_id: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0.0)

    @field_validator("tip_id")
    @classmethod
    def normalize_tip_id(cls, v: Optional[str]) -> Optional[str]:
        cleaned = (v or "").strip()
        return cleaned or None

    @field_validator("staff_id")
    @classmethod
    def normalize_staff_id(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not cleaned:
            raise ValueError("staff_id is required for a tip entry")
        return cleaned

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, v: float) -> float:
        if v is None or not math.isfinite(float(v)) or float(v) <= 0:
            raise ValueError("Tip amount must be greater than zero")
        rounded = round_money(float(v))
        if rounded <= 0:
            raise ValueError("Tip amount must be greater than zero")
        return rounded


class TipLineResponse(BaseModel):
    tip_id: Optional[str] = None
    staff_id: str
    staff_name: str
    amount: float


class InvoiceTipsUpdate(BaseModel):
    tips: List[TipEntryInput] = Field(default_factory=list)


class TipPayoutCreate(BaseModel):
    salon_id: Optional[str] = None
    staff_id: str = Field(..., min_length=1)
    payout_amount: float = Field(..., gt=0.0)
    payment_date: Optional[datetime] = None
    payment_method: str = Field(default="CASH")
    transaction_reference: Optional[str] = None
    notes: Optional[str] = None
    idempotency_key: Optional[str] = None
    tip_ids: Optional[List[str]] = None

    @field_validator("staff_id")
    @classmethod
    def validate_staff_id(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not cleaned:
            raise ValueError("staff_id is required")
        return cleaned

    @field_validator("payout_amount")
    @classmethod
    def validate_payout_amount(cls, v: float) -> float:
        if v is None or not math.isfinite(float(v)) or float(v) <= 0:
            raise ValueError("Payout amount must be greater than zero")
        rounded = round_money(float(v))
        if rounded <= 0:
            raise ValueError("Payout amount must be greater than zero")
        return rounded

    @field_validator("payment_method")
    @classmethod
    def validate_payment_method(cls, v: str) -> str:
        normalized = (v or "CASH").strip().upper()
        allowed = {"CASH", "UPI", "BANK_TRANSFER", "CARD", "OTHER"}
        if normalized not in allowed:
            raise ValueError(f"Payment method must be one of {sorted(allowed)}")
        return normalized


class TipAdjustmentSettleRequest(BaseModel):
    settlement_note: Optional[str] = None
