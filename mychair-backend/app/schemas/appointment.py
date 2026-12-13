from datetime import datetime
from typing import Any, List, Optional
from pydantic import BaseModel, Field, field_validator, model_validator
from app.schemas.billing import PaymentSplitInput, merge_split_payments, quantize_currency
from app.schemas.tip import TipEntryInput, TipLineResponse
from app.utils.timezone import now_utc, make_aware


class AppointmentServiceCreate(BaseModel):
    service_id: Optional[str] = None
    salon_service_id: Optional[str] = None
    staff_id: str
    price: float = Field(..., ge=0)

    @field_validator("service_id", "salon_service_id")
    @classmethod
    def normalize_optional_ids(cls, v: Optional[str]) -> Optional[str]:
        cleaned = (v or "").strip()
        return cleaned or None

    @field_validator("staff_id")
    @classmethod
    def normalize_staff_id(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("staff_id is required")
        return cleaned

    @field_validator("price")
    @classmethod
    def validate_price(cls, v: float) -> float:
        if v < 0:
            raise ValueError("price must be greater than or equal to 0")
        return v

    @model_validator(mode="after")
    def validate_service_identity(self) -> "AppointmentServiceCreate":
        if not self.service_id and not self.salon_service_id:
            raise ValueError("Either service_id or salon_service_id is required")
        return self


class AppointmentProductCreate(BaseModel):
    product_id: Optional[str] = None
    salon_product_id: Optional[str] = None
    staff_id: str
    price: float = Field(..., ge=0)
    quantity: int = Field(default=1, ge=1)

    @field_validator("product_id", "salon_product_id")
    @classmethod
    def normalize_optional_ids(cls, v: Optional[str]) -> Optional[str]:
        cleaned = (v or "").strip()
        return cleaned or None

    @field_validator("staff_id")
    @classmethod
    def normalize_staff_id(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("staff_id is required")
        return cleaned

    @field_validator("quantity", mode="before")
    @classmethod
    def normalize_quantity(cls, v) -> int:
        if v is None or v == "":
            return 1
        try:
            qty = int(v)
        except (TypeError, ValueError) as exc:
            raise ValueError("quantity must be a positive integer") from exc
        if qty < 1:
            raise ValueError("quantity must be at least 1")
        return qty

    @model_validator(mode="after")
    def validate_product_identity(self) -> "AppointmentProductCreate":
        if not self.product_id and not self.salon_product_id:
            raise ValueError("Either product_id or salon_product_id is required")
        return self


class CustomerQuickCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    phone: str = Field(..., min_length=5, max_length=20)
    email: Optional[str] = Field(default=None, max_length=120)
    gender: Optional[str] = Field(default=None, max_length=30)
    dob: Optional[str] = Field(default=None, description="ISO date string YYYY-MM-DD")
    anniversary_date: Optional[str] = Field(default=None, description="ISO date string YYYY-MM-DD")
    is_member: bool = False
    membership_duration_number: Optional[int] = Field(default=None, ge=1)
    membership_duration_unit: Optional[str] = Field(default=None)
    membership_start_date: Optional[str] = Field(default=None)
    membership_end_date: Optional[str] = Field(default=None)

    @field_validator("gender")
    @classmethod
    def validate_gender(cls, v: Optional[str]) -> Optional[str]:
        if not v or not str(v).strip():
            return None
        return str(v).strip().upper()


class QuickAppointmentCreate(BaseModel):
    customer_name: str = Field(..., min_length=1, max_length=100)
    phone: str = Field(..., min_length=5, max_length=20)
    appointment_date: str = Field(..., description="YYYY-MM-DD")
    appointment_time: str = Field(..., description="HH:MM")
    notes: Optional[str] = Field(default=None)
    type: Optional[str] = Field(default="Appointment", description="Appointment or Walk-in")
    salon_id: str = Field(..., min_length=1)


class FrontDeskAppointmentCreate(BaseModel):
    salon_id: str
    customer_id: str
    appointment_id: Optional[str] = None
    start_datetime: datetime
    services: List[AppointmentServiceCreate] = Field(default_factory=list)
    products: List[AppointmentProductCreate] = Field(default_factory=list)
    tips: List[TipEntryInput] = Field(default_factory=list)
    payment_type: str = Field(..., description="Payment method: CASH, UPI, CARD, or SPLIT")
    payments: Optional[List[PaymentSplitInput]] = Field(
        default=None,
        description="Optional breakdown of individual payment methods and amounts",
    )
    payment_status: str = Field(default="PAID", description="PAID, PENDING, or PARTIALLY_PAID")
    paid_amount: Optional[float] = Field(default=None, ge=0, description="Required for PARTIALLY_PAID")
    total_amount: Optional[float] = Field(default=None, ge=0)
    booking_source: str = Field(default="WALK_IN")
    notes: Optional[str] = None
    idempotency_key: Optional[str] = None
    send_whatsapp: bool = Field(default=False, description="Send outbound WhatsApp message upon billing completion")
    send_bill_pdf: bool = Field(default=False, description="Attach generated invoice PDF to outbound WhatsApp message")

    @field_validator("payment_type")
    @classmethod
    def validate_payment_type(cls, v: str) -> str:
        normalized = (v or "").strip().upper()
        if normalized not in {"CASH", "UPI", "CARD", "SPLIT"}:
            raise ValueError("Payment type must be CASH, UPI, CARD, or SPLIT")
        return normalized

    @field_validator("payment_status")
    @classmethod
    def validate_payment_status(cls, v: str) -> str:
        normalized = (v or "").strip().upper()
        if normalized not in {"PAID", "PENDING", "PARTIALLY_PAID"}:
            raise ValueError("Payment status must be PAID, PENDING, or PARTIALLY_PAID")
        return normalized

    @model_validator(mode="after")
    def validate_line_items(self) -> "FrontDeskAppointmentCreate":
        # Normalize invalid combination: if not send_whatsapp, force send_bill_pdf = False
        if not self.send_whatsapp:
            self.send_bill_pdf = False

        if not self.services and not self.products:
            raise ValueError("At least one service or product is required")

        merged_payments = merge_split_payments(self.payments)

        if self.payment_status == "PENDING":
            if merged_payments:
                raise ValueError("Cannot allocate payment amounts when payment_status is PENDING")
        elif self.payment_type == "SPLIT":
            if len(merged_payments) < 2:
                raise ValueError("Split payment requires at least two payment methods with positive amounts")
        elif self.payments is not None and not merged_payments:
            raise ValueError("At least one payment method must have an amount greater than 0")

        if merged_payments:
            allocated_total = round(sum(item["amount"] for item in merged_payments), 2)
            if len(merged_payments) > 1:
                self.payment_type = "SPLIT"
            elif self.payment_type == "SPLIT":
                raise ValueError("Split payment requires at least two payment methods with positive amounts")

            if self.payment_status == "PARTIALLY_PAID":
                if allocated_total <= 0:
                    raise ValueError("Total allocated payment must be greater than 0 for PARTIALLY_PAID status")
                if self.paid_amount is not None and abs(quantize_currency(self.paid_amount) - allocated_total) > 0.01:
                    raise ValueError("paid_amount must match total allocated payments")
                self.paid_amount = allocated_total
                if self.total_amount is not None:
                    if allocated_total > self.total_amount + 0.01:
                        raise ValueError("Total allocated payment cannot exceed bill total")
                    if allocated_total >= self.total_amount - 0.005:
                        raise ValueError("paid_amount must be less than total_amount for PARTIALLY_PAID status")
            elif self.payment_status == "PAID" and self.total_amount is not None:
                if allocated_total > self.total_amount + 0.01:
                    raise ValueError("Total allocated payment cannot exceed bill total")
                if allocated_total < self.total_amount - 0.01:
                    raise ValueError("Total allocated payment is less than bill total for PAID status")
        elif self.payment_status == "PARTIALLY_PAID":
            if self.paid_amount is None or self.paid_amount <= 0:
                raise ValueError("paid_amount is required when payment_status is PARTIALLY_PAID")
            if self.total_amount is not None and self.paid_amount >= self.total_amount:
                raise ValueError("paid_amount must be less than total_amount for PARTIALLY_PAID status")
        return self


class AppointmentServiceResponse(BaseModel):
    service_id: str
    name: str
    price: float
    duration_minutes: int
    tax_rate: float
    pricing_type: Optional[str] = None
    staff_id: Optional[str] = None
    staff_name: Optional[str] = None


class AppointmentProductResponse(BaseModel):
    product_id: str
    salon_product_id: Optional[str] = None
    brand_id: Optional[str] = None
    name: str
    price: float
    tax_rate: float
    quantity: int = 1
    staff_id: Optional[str] = None
    staff_name: Optional[str] = None

class AppointmentCreate(BaseModel):
    salon_id: str = Field(..., description="Target Salon Branch ID")
    customer_id: str = Field(..., description="Client Customer ID")
    staff_id: str = Field(..., description="Booked Stylist/Staff ID")
    
    start_datetime: datetime = Field(..., description="UTC-aware start time of the booking")
    service_ids: List[str] = Field(..., min_items=1, description="List of booked Service IDs")
    
    notes: Optional[str] = Field(default=None)
    booking_source: Optional[str] = Field(default="RECEPTIONIST")

    @field_validator("start_datetime")
    @classmethod
    def validate_future_date(cls, v: datetime) -> datetime:
        """Enforces that bookings can only be placed for future timeframes."""
        aware_v = make_aware(v)
        if aware_v <= now_utc():
            raise ValueError("Appointments must be booked in the future.")
        return aware_v

class AppointmentStatusUpdate(BaseModel):
    status: str = Field(..., description="BOOKED, CONFIRMED, CHECKED_IN, IN_PROGRESS, COMPLETED, CANCELLED, NO_SHOW")
    reason: Optional[str] = Field(default=None, description="Reason for status change (required for cancellation)")

    @field_validator("status")
    @classmethod
    def validate_status_term(cls, v: str) -> str:
        allowed = {"BOOKED", "CONFIRMED", "CHECKED_IN", "IN_PROGRESS", "COMPLETED", "CANCELLED", "NO_SHOW"}
        upper_v = v.upper()
        if upper_v not in allowed:
            raise ValueError(f"Invalid status '{v}'. Allowed: {allowed}")
        return upper_v


class AppointmentPaymentUpdate(BaseModel):
    """Update remaining payment on an appointment (PENDING/PARTIAL only)."""

    payment_status: str = Field(..., description="PARTIALLY_PAID or PAID")
    paid_amount: Optional[float] = Field(
        default=None,
        ge=0,
        description="Required when payment_status is PARTIALLY_PAID",
    )
    payment_type: Optional[str] = Field(
        default=None,
        description="Optional payment method override: CASH, UPI, CARD, or SPLIT",
    )
    payments: Optional[List[PaymentSplitInput]] = Field(
        default=None,
        description="Split payment breakdown for this payment update",
    )
    idempotency_key: Optional[str] = None

    @field_validator("payment_status")
    @classmethod
    def validate_payment_status(cls, v: str) -> str:
        normalized = (v or "").strip().upper()
        if normalized not in {"PAID", "PARTIALLY_PAID"}:
            raise ValueError("Payment status must be PAID or PARTIALLY_PAID")
        return normalized

    @field_validator("payment_type")
    @classmethod
    def validate_payment_type(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        normalized = v.strip().upper()
        if normalized not in {"CASH", "UPI", "CARD", "SPLIT"}:
            raise ValueError("Payment type must be CASH, UPI, CARD, or SPLIT")
        return normalized

    @model_validator(mode="after")
    def validate_partial_amount(self) -> "AppointmentPaymentUpdate":
        merged_payments = merge_split_payments(self.payments)
        if self.payment_type == "SPLIT" and len(merged_payments) < 2:
            raise ValueError("Split payment requires at least two payment methods with positive amounts")
        if self.payments is not None and not merged_payments:
            raise ValueError("At least one payment method must have an amount greater than 0")
        if self.payment_status == "PARTIALLY_PAID":
            if self.paid_amount is None and not merged_payments:
                raise ValueError("paid_amount is required when payment_status is PARTIALLY_PAID")
            if merged_payments and self.paid_amount is None:
                self.paid_amount = round(sum(item["amount"] for item in merged_payments), 2)
        return self


class AppointmentResponse(BaseModel):
    id: str
    salon_id: str
    customer_id: str
    staff_id: Optional[str] = None
    start_datetime: datetime
    end_datetime: datetime
    total_price: float
    status: str
    notes: Optional[str]
    booking_source: str
    services: List[AppointmentServiceResponse] = Field(default_factory=list)
    products: List[AppointmentProductResponse] = Field(default_factory=list)
    tips: List[TipLineResponse] = Field(default_factory=list)
    tip_amount: float = 0.0
    payment_type: Optional[str] = None
    payment_status: str = "PENDING"
    paid_amount: float = 0.0

    @field_validator("id", mode="before")
    @classmethod
    def coerce_id_to_str(cls, v: Any) -> str:
        return str(v) if v is not None else ""
