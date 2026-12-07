from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field
from app.models.base import BaseTenantDocument
from app.utils.timezone import now_utc


class TipLineItem(BaseModel):
    """Snapshotted tip entry embedded on an Appointment, Invoice, or Bill."""
    tip_id: Optional[str] = Field(default=None)
    staff_id: str
    staff_name: str
    amount: float = Field(..., gt=0.0)


class TipAuditEntry(BaseModel):
    """Immutable audit log entry for lifecycle events on a StaffTip record."""
    event: str  # CREATED | EDITED | COLLECTED_UPDATED | PAYOUT_RECORDED | REFUNDED | CANCELLED | RECOVERY_CREATED | RECOVERY_SETTLED
    previous_tip_amount: Optional[float] = None
    new_tip_amount: Optional[float] = None
    previous_collected_amount: Optional[float] = None
    new_collected_amount: Optional[float] = None
    previous_paid_out_amount: Optional[float] = None
    new_paid_out_amount: Optional[float] = None
    actor_id: Optional[str] = None
    note: Optional[str] = None
    created_at: datetime = Field(default_factory=now_utc)


class StaffTip(BaseTenantDocument):
    """
    Persistent Staff Tip Ledger record linked to an Invoice / Appointment / Bill.
    Tracks billing, client collection, refunds, payouts, and recovery balances separately.
    """
    salon_id: str = Field(..., index=True)
    invoice_id: str = Field(..., index=True)
    invoice_number: Optional[str] = Field(default=None, index=True)
    appointment_id: Optional[str] = Field(default=None, index=True)
    bill_id: Optional[str] = Field(default=None, index=True)

    client_id: Optional[str] = Field(default=None, index=True)
    client_name: Optional[str] = Field(default=None)
    client_phone: Optional[str] = Field(default=None)

    staff_id: str = Field(..., index=True)
    staff_name: str = Field(...)

    tip_amount: float = Field(..., ge=0.0)
    collected_amount: float = Field(default=0.0, ge=0.0)
    refunded_amount: float = Field(default=0.0, ge=0.0)
    paid_out_amount: float = Field(default=0.0, ge=0.0)
    recovered_offset_amount: float = Field(default=0.0, ge=0.0)
    remaining_payable: float = Field(default=0.0, ge=0.0)
    overpaid_recovery_balance: float = Field(default=0.0, ge=0.0)

    # PENDING | PARTIALLY_COLLECTED | COLLECTED | PARTIALLY_REFUNDED | REFUNDED | CANCELLED
    collection_status: str = Field(default="PENDING", index=True)
    # UNPAID | PARTIALLY_PAID | PAID | RECOVERABLE | CANCELLED
    payout_status: str = Field(default="UNPAID", index=True)

    is_cancelled: bool = Field(default=False, index=True)
    reversal_reason: Optional[str] = Field(default=None)

    invoice_date: datetime = Field(default_factory=now_utc, index=True)
    collection_date: Optional[datetime] = Field(default=None, index=True)

    audit_history: List[TipAuditEntry] = Field(default_factory=list)

    class Settings:
        name = "staff_tips"
        indexes = [
            "tenant_id",
            "salon_id",
            "invoice_id",
            "appointment_id",
            "staff_id",
            "client_id",
            "collection_status",
            "payout_status",
            "is_deleted",
            [
                ("tenant_id", 1),
                ("salon_id", 1),
                ("staff_id", 1),
                ("is_deleted", 1),
                ("invoice_date", -1),
            ],
            [
                ("tenant_id", 1),
                ("salon_id", 1),
                ("payout_status", 1),
                ("is_deleted", 1),
            ],
            [
                ("invoice_id", 1),
                ("is_deleted", 1),
            ],
        ]


class TipPayoutAllocation(BaseModel):
    """Links a TipPayout transaction to specific StaffTip & Invoice records."""
    tip_id: str
    invoice_id: str
    invoice_number: Optional[str] = None
    allocated_amount: float = Field(..., gt=0.0)


class TipPayout(BaseTenantDocument):
    """
    Staff tip payout transaction recorded by the salon when paying collected tips to staff.
    Supports consolidated multi-invoice payouts with per-tip allocation traceability.
    """
    salon_id: str = Field(..., index=True)
    staff_id: str = Field(..., index=True)
    staff_name: str = Field(...)

    payout_amount: float = Field(..., gt=0.0)
    recovery_deducted: float = Field(default=0.0, ge=0.0)
    payment_date: datetime = Field(default_factory=now_utc, index=True)
    payment_method: str = Field(..., index=True)  # CASH | UPI | BANK_TRANSFER | CARD | OTHER
    transaction_reference: Optional[str] = Field(default=None)
    notes: Optional[str] = Field(default=None)
    idempotency_key: Optional[str] = Field(default=None, index=True)

    allocations: List[TipPayoutAllocation] = Field(default_factory=list)
    status: str = Field(default="COMPLETED", index=True)

    performed_by: str = Field(..., index=True)
    performed_by_name: Optional[str] = Field(default=None)

    class Settings:
        name = "tip_payouts"
        indexes = [
            "tenant_id",
            "salon_id",
            "staff_id",
            "payment_date",
            "idempotency_key",
            "is_deleted",
            [
                ("tenant_id", 1),
                ("salon_id", 1),
                ("staff_id", 1),
                ("payment_date", -1),
            ],
        ]


class TipAdjustment(BaseTenantDocument):
    """
    Explicit audit/recovery record created when an invoice refund, cancellation, or edit
    reduces collected tip amounts below what has already been paid out to staff.
    """
    salon_id: str = Field(..., index=True)
    staff_id: str = Field(..., index=True)
    staff_name: str = Field(...)
    tip_id: str = Field(..., index=True)
    invoice_id: str = Field(..., index=True)
    invoice_number: Optional[str] = Field(default=None)
    appointment_id: Optional[str] = Field(default=None)

    # REFUND_AFTER_PAYOUT | CANCELLATION_AFTER_PAYOUT | EDIT_REDUCTION_AFTER_PAYOUT
    adjustment_type: str = Field(..., index=True)
    amount: float = Field(..., gt=0.0)
    previous_collected_amount: float = Field(default=0.0)
    new_collected_amount: float = Field(default=0.0)
    already_paid_out_amount: float = Field(default=0.0)

    reason: Optional[str] = Field(default=None)
    status: str = Field(default="OPEN", index=True)  # OPEN | SETTLED
    settled_at: Optional[datetime] = Field(default=None)
    settled_by: Optional[str] = Field(default=None)
    settlement_note: Optional[str] = Field(default=None)
    performed_by: Optional[str] = Field(default=None)

    class Settings:
        name = "tip_adjustments"
        indexes = [
            "tenant_id",
            "salon_id",
            "staff_id",
            "tip_id",
            "invoice_id",
            "status",
            "is_deleted",
            [
                ("tenant_id", 1),
                ("salon_id", 1),
                ("staff_id", 1),
                ("status", 1),
                ("is_deleted", 1),
            ],
        ]
