from datetime import datetime
from typing import List, Optional, Dict, Any
from pydantic import Field, BaseModel
from pymongo import ASCENDING, IndexModel
from app.models.base import BaseTenantDocument
from app.models.tip import TipLineItem
from app.utils.timezone import now_utc

class InvoiceItem(BaseModel):
    """Represents a snapshotted line item inside an invoice."""
    item_type: str  # "SERVICE" or "PRODUCT"
    item_id: str
    salon_product_id: Optional[str] = None
    brand_id: Optional[str] = None
    name: str
    quantity: int = Field(default=1, ge=1)
    unit_price: float = Field(..., ge=0.0)
    tax_rate: float = Field(default=0.0, ge=0.0)
    discount: float = Field(default=0.0, ge=0.0)
    staff_id: Optional[str] = Field(default=None)
    staff_name: Optional[str] = Field(default=None)

    @property
    def subtotal(self) -> float:
        return (self.unit_price * self.quantity) - self.discount

    @property
    def tax_amount(self) -> float:
        return self.subtotal * (self.tax_rate / 100)

    @property
    def total(self) -> float:
        return self.subtotal + self.tax_amount


class PaymentBreakdownItem(BaseModel):
    """Represents one payment method allocation in a single or split bill payment."""
    method: str  # CASH, UPI, CARD, LOYALTY, OTHER
    amount: float = Field(default=0.0, ge=0.0)


class PaymentHistoryEntry(BaseModel):
    """
    One step in a payment flow (e.g. partial then remaining balance).
    Stored on appointments/bills so the full journey is auditable end-to-end.
    """
    installment_number: int = Field(..., ge=1)
    amount: float = Field(default=0.0, ge=0.0)
    payment_method: Optional[str] = None
    status_before: str
    status_after: str  # PENDING | PARTIALLY_PAID | PAID
    paid_amount_after: float = Field(default=0.0, ge=0.0)
    remaining_amount_after: float = Field(default=0.0, ge=0.0)
    note: str
    paid_at: datetime = Field(default_factory=now_utc)


def build_payment_history_note(
    status_before: str,
    status_after: str,
    installment_number: int,
    amount: float,
    remaining_after: float,
) -> str:
    """Human-readable note for bill/PDF payment trail (ASCII-safe for PDF fonts)."""
    before = (status_before or "PENDING").upper()
    after = (status_after or "PENDING").upper()
    if after == "PENDING" and amount <= 0:
        return "Bill created — payment pending"
    if before == "PENDING" and after == "PAID":
        return f"Installment {installment_number} — full payment received (Rs. {amount:.2f})"
    if before == "PENDING" and after == "PARTIALLY_PAID":
        return (
            f"Installment {installment_number} — partial payment received (Rs. {amount:.2f}); "
            f"remaining Rs. {remaining_after:.2f}"
        )
    if before == "PARTIALLY_PAID" and after == "PAID":
        return (
            f"Installment {installment_number} — remaining balance paid (Rs. {amount:.2f}); "
            "payment complete"
        )
    if before == "PARTIALLY_PAID" and after == "PARTIALLY_PAID":
        return (
            f"Installment {installment_number} — additional partial payment (Rs. {amount:.2f}); "
            f"remaining Rs. {remaining_after:.2f}"
        )
    if after == "PAID":
        return f"Installment {installment_number} — payment of Rs. {amount:.2f}; payment complete"
    return f"Installment {installment_number} — payment of Rs. {amount:.2f}"


def resolve_target_payment_breakdown(
    payment_method: Optional[str],
    effective_paid: float,
    payments: Optional[List[Dict[str, Any]]] = None,
) -> tuple[Optional[str], List[PaymentBreakdownItem]]:
    """
    Resolve canonical (payment_method, payment_breakdown) for Bill/Invoice/Appointment.

    - Split payments with >= 2 positive methods resolve to payment_method="SPLIT"
      with individual method entries preserved in payment_breakdown.
    - Single payments resolve to that method (e.g. "CASH") with 1 breakdown entry.
    - Unpaid (effective_paid <= 0) returns empty breakdown.
    """
    paid_val = round(max(float(effective_paid or 0.0), 0.0), 2)
    normalized_fallback = (payment_method or "").strip().upper() or None

    if paid_val <= 0.005:
        return normalized_fallback, []

    if payments:
        merged: Dict[str, float] = {}
        for item in payments:
            raw_m = item.get("method") if isinstance(item, dict) else getattr(item, "method", None)
            raw_a = item.get("amount") if isinstance(item, dict) else getattr(item, "amount", 0.0)
            m = (str(raw_m or "").strip().upper())
            a = round(max(float(raw_a or 0.0), 0.0), 2)
            if m and a > 0:
                merged[m] = round(merged.get(m, 0.0) + a, 2)
        if len(merged) > 1:
            return "SPLIT", [
                PaymentBreakdownItem(method=m, amount=a) for m, a in merged.items()
            ]
        if len(merged) == 1:
            only_m, only_a = next(iter(merged.items()))
            return only_m, [PaymentBreakdownItem(method=only_m, amount=only_a)]

    single_m = normalized_fallback or "CASH"
    return single_m, [PaymentBreakdownItem(method=single_m, amount=paid_val)]


def build_payment_history_entries(
    *,
    status_before: str,
    status_after: str,
    total_amount: float,
    effective_paid: float,
    payment_method: Optional[str],
    breakdown: List[PaymentBreakdownItem],
    start_installment: int = 1,
    paid_before: float = 0.0,
) -> List[PaymentHistoryEntry]:
    """Build PaymentHistoryEntry items for single or split checkout payments."""
    paid_val = round(max(float(effective_paid or 0.0), 0.0), 2)
    remaining_final = round(max(float(total_amount or 0.0) - paid_val, 0.0), 2)
    timestamp = now_utc()

    if paid_val <= 0.005 or len(breakdown) <= 1:
        single_method = breakdown[0].method if breakdown else payment_method
        delta_amt = round(max(paid_val - float(paid_before or 0.0), 0.0), 2) if paid_before > 0 else paid_val
        note = build_payment_history_note(
            status_before=status_before,
            status_after=status_after,
            installment_number=start_installment,
            amount=delta_amt,
            remaining_after=remaining_final,
        )
        return [
            PaymentHistoryEntry(
                installment_number=start_installment,
                amount=delta_amt,
                payment_method=single_method,
                status_before=status_before,
                status_after=status_after,
                paid_amount_after=paid_val,
                remaining_amount_after=remaining_final,
                note=note,
                paid_at=timestamp,
            )
        ]

    entries: List[PaymentHistoryEntry] = []
    running_paid = round(max(float(paid_before or 0.0), 0.0), 2)
    prev_status = status_before
    total_parts = len(breakdown)
    for idx, item in enumerate(breakdown, start=1):
        is_last = idx == total_parts
        running_paid = round(running_paid + item.amount, 2)
        if is_last:
            running_paid = paid_val
        rem_after = round(max(float(total_amount or 0.0) - running_paid, 0.0), 2)
        step_status_after = status_after if is_last else ("PARTIALLY_PAID" if rem_after > 0.01 else status_after)
        note_suffix = (
            "; payment complete"
            if is_last and step_status_after == "PAID"
            else (f"; remaining Rs. {rem_after:.2f}" if is_last and rem_after > 0.01 else "")
        )
        entries.append(
            PaymentHistoryEntry(
                installment_number=start_installment + idx - 1,
                amount=round(item.amount, 2),
                payment_method=item.method,
                status_before=prev_status,
                status_after=step_status_after,
                paid_amount_after=running_paid,
                remaining_amount_after=rem_after,
                note=f"Split payment ({idx}/{total_parts}) — {item.method} Rs. {item.amount:.2f}{note_suffix}",
                paid_at=timestamp,
            )
        )
        prev_status = step_status_after
    return entries


class Invoice(BaseTenantDocument):
    """
    Invoice Model representing a permanent finance record.
    Auto-generated from appointment submission — no manual creation flow.
    """
    salon_id: str = Field(..., index=True)
    salon_name: Optional[str] = Field(default=None)
    salon_phone: Optional[str] = Field(default=None)
    salon_address: Optional[str] = Field(default=None)

    customer_id: str = Field(..., index=True)
    customer_name: Optional[str] = Field(default=None)
    customer_phone: Optional[str] = Field(default=None)
    appointment_id: Optional[str] = Field(default=None, index=True)

    invoice_number: str = Field(..., index=True)  # e.g. "INV-A1B2-0001"
    original_bill_reference: Optional[str] = Field(default=None, index=True)
    import_batch_id: Optional[str] = Field(default=None, index=True)
    status: str = Field(default="FINALIZED", index=True)  # FINALIZED, VOIDED

    # Payment tracking
    payment_status: str = Field(default="PENDING", index=True)  # PAID, PENDING, PARTIALLY_PAID
    payment_method: Optional[str] = Field(default=None)  # CASH, UPI, CARD, SPLIT
    payment_breakdown: List[PaymentBreakdownItem] = Field(default_factory=list)
    notes: Optional[str] = Field(default=None)

    items: List[InvoiceItem] = Field(default_factory=list)
    tips: List[TipLineItem] = Field(default_factory=list)

    subtotal: float = Field(default=0.0)
    tax_amount: float = Field(default=0.0)
    discount_amount: float = Field(default=0.0)
    tip_amount: float = Field(default=0.0, ge=0.0)
    total_amount: float = Field(default=0.0)
    paid_amount: float = Field(default=0.0)
    remaining_amount: float = Field(default=0.0)

    finalized_at: Optional[datetime] = Field(default=None)

    class Settings:
        name = "invoices"
        indexes = [
            "tenant_id",
            "salon_id",
            "invoice_number",
            "original_bill_reference",
            "import_batch_id",
            "status",
            "payment_status",
            "finalized_at",
            "created_at",
            "is_deleted",
            [("tenant_id", 1), ("is_deleted", 1), ("status", 1), ("finalized_at", -1)],
            [("tenant_id", 1), ("items.staff_id", 1), ("is_deleted", 1)],
        ]

    def finalize(self) -> None:
        """Transitions invoice status to FINALIZED and captures timestamp."""
        self.status = "FINALIZED"
        self.finalized_at = now_utc()


class Payment(BaseTenantDocument):
    """
    Payment Model representing a separate transaction event.
    Kept separate from Invoices to support independent tracking, refunds, and audits.
    """
    invoice_id: str = Field(..., index=True)
    salon_id: str = Field(..., index=True)

    amount: float = Field(..., gt=0.0)
    payment_method: str = Field(..., index=True)  # CASH, CARD, UPI, LOYALTY
    status: str = Field(default="SUCCESSFUL", index=True)  # SUCCESSFUL, FAILED, REFUNDED

    transaction_reference: Optional[str] = Field(default=None)  # e.g., UPI ID or gateway ID
    note: Optional[str] = Field(default=None)
    installment_number: Optional[int] = Field(default=None, ge=1)
    status_after: Optional[str] = Field(default=None)  # PENDING | PARTIALLY_PAID | PAID
    paid_amount_after: Optional[float] = Field(default=None, ge=0.0)
    remaining_amount_after: Optional[float] = Field(default=None, ge=0.0)

    # Audit tracking for refunds
    refunded_amount: float = Field(default=0.0)
    refund_reason: Optional[str] = Field(default=None)
    idempotency_key: Optional[str] = Field(default=None, index=True)
    payment_date: datetime = Field(default_factory=now_utc)

    class Settings:
        name = "payments"
        indexes = [
            "tenant_id",
            "invoice_id",
            "payment_method",
            "status",
            "is_deleted",
            IndexModel(
                [("invoice_id", ASCENDING), ("idempotency_key", ASCENDING)],
                name="idx_payments_invoice_idempotency_key",
            ),
        ]
