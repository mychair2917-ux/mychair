from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

from beanie import PydanticObjectId

from app.auth.rbac_config import (
    ROLE_EMPLOYEE,
    ROLE_SALON_ADMIN,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    normalize_role,
)
from app.core import tenant_context
from app.core.exceptions import (
    ImmutableResourceException,
    PermissionDeniedException,
    ResourceNotFoundException,
)
from app.db.connection import optional_mongo_transaction
from app.models.salon import Salon
from app.models.staff import Staff
from app.models.tip import (
    StaffTip,
    TipAdjustment,
    TipAuditEntry,
    TipLineItem,
    TipPayout,
    TipPayoutAllocation,
)
from app.models.user import User
from app.utils.timezone import KOLKATA_TZ, make_aware, now_utc
from app.utils.user_name import user_display_name

ELIGIBLE_TIP_STAFF_ROLES = {
    ROLE_SALON_MANAGER,
    ROLE_EMPLOYEE,
    ROLE_SALON_ADMIN,
    ROLE_SALON_OWNER,
}


def _d(value: Any) -> Decimal:
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value))


def _r(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _round2(value: float) -> float:
    return _r(_d(value))


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def resolve_tip_date_range(
    *,
    period: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    month: Optional[int] = None,
    year: Optional[int] = None,
) -> Tuple[Optional[datetime], Optional[datetime]]:
    """
    Resolve [start_utc, end_utc) date bounds supporting:
    today, yesterday, this_week/weekly, this_month/monthly, daily, custom.
    Returns (None, None) when no date filter is specified.
    """
    now_local = datetime.now(KOLKATA_TZ)
    normalized = (period or "").strip().lower()

    if normalized in {"today", "daily"}:
        start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        end_local = start_local + timedelta(days=1)
        return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)

    if normalized == "yesterday":
        end_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        start_local = end_local - timedelta(days=1)
        return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)

    if normalized in {"this_week", "weekly"}:
        start_local = (
            now_local.replace(hour=0, minute=0, second=0, microsecond=0)
            - timedelta(days=now_local.weekday())
        )
        end_local = start_local + timedelta(days=7)
        return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)

    if normalized in {"this_month", "monthly"} and month is None and year is None:
        start_local = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if now_local.month == 12:
            end_local = start_local.replace(year=now_local.year + 1, month=1)
        else:
            end_local = start_local.replace(month=now_local.month + 1)
        return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)

    if normalized == "custom" or start_date or end_date:
        s_dt: Optional[datetime] = None
        e_dt: Optional[datetime] = None
        if start_date:
            parsed = datetime.fromisoformat(start_date)
            s_dt = (
                parsed.replace(tzinfo=KOLKATA_TZ)
                if parsed.tzinfo is None
                else parsed.astimezone(KOLKATA_TZ)
            ).replace(hour=0, minute=0, second=0, microsecond=0)
        if end_date:
            parsed = datetime.fromisoformat(end_date)
            e_dt = (
                parsed.replace(tzinfo=KOLKATA_TZ)
                if parsed.tzinfo is None
                else parsed.astimezone(KOLKATA_TZ)
            ).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        if s_dt and not e_dt:
            e_dt = s_dt + timedelta(days=1)
        if e_dt and not s_dt:
            s_dt = e_dt - timedelta(days=1)
        if s_dt and e_dt:
            if s_dt > e_dt:
                s_dt, e_dt = e_dt - timedelta(days=1), s_dt + timedelta(days=1)
            return s_dt.astimezone(timezone.utc), e_dt.astimezone(timezone.utc)

    if month is not None or year is not None:
        resolved_year = year if year is not None else now_local.year
        if month is not None:
            start_local = datetime(resolved_year, month, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            if month == 12:
                end_local = datetime(resolved_year + 1, 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            else:
                end_local = datetime(resolved_year, month + 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
        else:
            start_local = datetime(resolved_year, 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            end_local = datetime(resolved_year + 1, 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
        return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)

    return None, None


class TipService:
    """Authoritative service for staff tip validation, collection allocation, ledger, payouts, and adjustments."""

    @staticmethod
    async def _resolve_salon_tenant(
        salon_id: str,
        tenant_id: Optional[str] = None,
        session: Any = None,
    ) -> str:
        resolved = (tenant_id or "").strip()
        if resolved and resolved != "system":
            return resolved
        ctx_tenant = (tenant_context.get_tenant_id() or "").strip()
        if ctx_tenant and ctx_tenant != "system":
            return ctx_tenant
        try:
            sk: Dict[str, Any] = {"session": session} if session is not None else {}
            salon = await Salon.find_one(
                {"_id": PydanticObjectId(salon_id), "is_deleted": False},
                **sk,
            )
            if salon and getattr(salon, "tenant_id", None):
                return str(salon.tenant_id).strip()
        except Exception:
            pass
        return salon_id

    async def resolve_and_validate_staff(
        self,
        *,
        staff_id: str,
        salon_id: str,
        tenant_id: Optional[str] = None,
        require_active: bool = True,
        session: Any = None,
    ) -> Tuple[str, str]:
        """
        Validate that `staff_id` exists, belongs to the current salon/tenant,
        is active (when required), and has an eligible staff role.
        Returns (canonical_staff_id, staff_name).
        """
        cleaned_id = (staff_id or "").strip()
        if not cleaned_id:
            raise ResourceNotFoundException("Staff selection is mandatory for tips")

        try:
            staff_oid = PydanticObjectId(cleaned_id)
        except Exception as exc:
            raise ResourceNotFoundException(f"Staff ID '{cleaned_id}' not found") from exc

        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        expected_tenant = await self._resolve_salon_tenant(salon_id, tenant_id, session=session)

        staff_user = await User.find_one({"_id": staff_oid, "is_deleted": False}, **sk)
        canonical_id = cleaned_id
        if staff_user is None:
            staff_doc = await Staff.find_one({"_id": staff_oid, "is_deleted": False}, **sk)
            if not staff_doc:
                raise ResourceNotFoundException(f"Staff ID '{cleaned_id}' not found")
            if getattr(staff_doc, "salon_id", None) and staff_doc.salon_id != salon_id:
                raise PermissionDeniedException(
                    detail="Cross-salon staff assignment is not allowed"
                )
            if getattr(staff_doc, "tenant_id", None) and staff_doc.tenant_id != expected_tenant:
                raise PermissionDeniedException(
                    detail="Cross-salon staff assignment is not allowed"
                )
            if staff_doc.user_id:
                try:
                    staff_user = await User.find_one(
                        {"_id": PydanticObjectId(staff_doc.user_id), "is_deleted": False},
                        **sk,
                    )
                    if staff_user:
                        canonical_id = str(staff_user.id)
                except Exception:
                    staff_user = None
            if staff_user is None:
                return canonical_id, "Staff"

        # Tenant / salon isolation checks
        user_tenant = (getattr(staff_user, "tenant_id", None) or "").strip()
        if user_tenant and expected_tenant and user_tenant != expected_tenant:
            raise PermissionDeniedException(
                detail="Cross-salon staff assignment is not allowed"
            )
        user_branch = (getattr(staff_user, "branch_id", None) or "").strip()
        if (
            user_branch
            and salon_id
            and salon_id != expected_tenant
            and user_branch != salon_id
        ):
            raise PermissionDeniedException(
                detail="Staff member does not belong to this salon branch"
            )

        if require_active and not getattr(staff_user, "is_active", True):
            raise ImmutableResourceException("Selected staff member is inactive")

        norm_role = normalize_role(getattr(staff_user, "role", None))
        if norm_role and norm_role not in ELIGIBLE_TIP_STAFF_ROLES:
            raise PermissionDeniedException(
                detail="Selected user is not eligible to receive staff tips"
            )

        return str(staff_user.id), user_display_name(staff_user)

    async def validate_tip_entries(
        self,
        *,
        salon_id: str,
        tenant_id: Optional[str],
        tips_payload: List[Dict[str, Any]],
        existing_staff_ids: Optional[set[str]] = None,
        session: Any = None,
    ) -> List[Dict[str, Any]]:
        """Validate all tip entries independently on backend and resolve staff display names."""
        validated: List[Dict[str, Any]] = []
        existing_ids = existing_staff_ids or set()
        for raw in tips_payload or []:
            staff_id = str(raw.get("staff_id") or "").strip()
            if not staff_id:
                raise ImmutableResourceException("Staff selection is mandatory for every tip entry")
            raw_amount = raw.get("amount")
            try:
                amt_float = float(raw_amount)
            except (TypeError, ValueError) as exc:
                raise ImmutableResourceException("Tip amount must be a valid number greater than zero") from exc
            if not math.isfinite(amt_float) or amt_float <= 0:
                raise ImmutableResourceException("Tip amount must be greater than zero")
            amount = _round2(amt_float)
            if amount <= 0:
                raise ImmutableResourceException("Tip amount must be greater than zero")

            canonical_staff_id, staff_name = await self.resolve_and_validate_staff(
                staff_id=staff_id,
                salon_id=salon_id,
                tenant_id=tenant_id,
                require_active=(staff_id not in existing_ids),
                session=session,
            )
            validated.append(
                {
                    "tip_id": str(raw["tip_id"]).strip() if raw.get("tip_id") else None,
                    "staff_id": canonical_staff_id,
                    "staff_name": staff_name,
                    "amount": amount,
                }
            )
        return validated

    @staticmethod
    def compute_tips_total(tips: List[Dict[str, Any]]) -> float:
        total = sum((_d(t.get("amount")) for t in (tips or [])), Decimal("0.00"))
        return _r(total)

    @staticmethod
    def calculate_invoice_collected_ratio(
        *,
        total_amount: float,
        paid_amount: float,
        payment_status: str,
        is_voided_or_cancelled: bool = False,
    ) -> Decimal:
        if is_voided_or_cancelled:
            return Decimal("0")
        total = _d(total_amount)
        paid = _d(paid_amount)
        if total <= Decimal("0"):
            return Decimal("0")
        p_status = (payment_status or "PENDING").strip().upper()
        if p_status in {"PENDING", "UNPAID"} and paid <= Decimal("0"):
            return Decimal("0")
        if p_status == "PAID" or paid >= total:
            return Decimal("1")
        ratio = paid / total
        if ratio < Decimal("0"):
            return Decimal("0")
        if ratio > Decimal("1"):
            return Decimal("1")
        return ratio

    @staticmethod
    def allocate_tip_collections(
        tip_amounts: List[float],
        collected_ratio: Decimal,
    ) -> List[float]:
        """
        Deterministically allocate collected tip pool across individual tip entries
        with exact 2-decimal precision and zero rounding drift.
        """
        if not tip_amounts:
            return []
        if collected_ratio <= Decimal("0"):
            return [0.0 for _ in tip_amounts]

        decimals = [_d(a) for a in tip_amounts]
        total_tips = sum(decimals, Decimal("0.00"))
        if total_tips <= Decimal("0"):
            return [0.0 for _ in tip_amounts]

        if collected_ratio >= Decimal("1"):
            return [_r(d) for d in decimals]

        target_pool = (total_tips * collected_ratio).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        allocated: List[Decimal] = []
        running = Decimal("0.00")
        for idx, amt in enumerate(decimals):
            if idx == len(decimals) - 1:
                share = max(target_pool - running, Decimal("0.00"))
            else:
                share = (target_pool * (amt / total_tips)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if running + share > target_pool:
                    share = max(target_pool - running, Decimal("0.00"))
            allocated.append(share)
            running += share

        return [_r(x) for x in allocated]

    async def sync_invoice_tips(
        self,
        *,
        invoice: Any,
        tips_payload: List[Dict[str, Any]],
        customer_id: Optional[str],
        customer_name: Optional[str],
        customer_phone: Optional[str],
        appointment_id: Optional[str] = None,
        bill_id: Optional[str] = None,
        actor_id: Optional[str] = None,
        appointment_status: Optional[str] = None,
        session: Any = None,
    ) -> List[TipLineItem]:
        """
        Idempotently synchronize StaffTip ledger records for an invoice on create or edit.
        Updates existing tip records in place without creating duplicates.
        """
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        invoice_id = str(invoice.id)
        salon_id = str(invoice.salon_id)
        tenant_id = getattr(invoice, "tenant_id", None) or await self._resolve_salon_tenant(
            salon_id,
            session=session,
        )

        existing_tips = await StaffTip.find(
            {"invoice_id": invoice_id, "is_deleted": False, "is_cancelled": False},
            **sk,
        ).sort("+created_at", "+_id").to_list()

        existing_staff_ids = {t.staff_id for t in existing_tips}
        validated = await self.validate_tip_entries(
            salon_id=salon_id,
            tenant_id=tenant_id,
            tips_payload=tips_payload,
            existing_staff_ids=existing_staff_ids,
            session=session,
        )

        by_id: Dict[str, StaffTip] = {str(t.id): t for t in existing_tips if getattr(t, "id", None)}
        matched_ids: set[str] = set()
        matches: List[Tuple[Optional[StaffTip], Dict[str, Any]]] = []

        # Pass 1: Match by explicit tip_id
        unmatched_inputs: List[Tuple[int, Dict[str, Any]]] = []
        ordered_results: List[Optional[Tuple[Optional[StaffTip], Dict[str, Any]]]] = [None] * len(validated)

        for idx, entry in enumerate(validated):
            tid = entry.get("tip_id")
            if tid and tid in by_id and tid not in matched_ids:
                matched_ids.add(tid)
                ordered_results[idx] = (by_id[tid], entry)
            else:
                unmatched_inputs.append((idx, entry))

        # Pass 2: Match remaining by staff_id in positional order
        remaining_existing = [t for t in existing_tips if str(t.id) not in matched_ids]
        still_unmatched: List[Tuple[int, Dict[str, Any]]] = []
        for idx, entry in unmatched_inputs:
            staff_match = next(
                (t for t in remaining_existing if t.staff_id == entry["staff_id"] and str(t.id) not in matched_ids),
                None,
            )
            if staff_match is not None:
                matched_ids.add(str(staff_match.id))
                ordered_results[idx] = (staff_match, entry)
            else:
                still_unmatched.append((idx, entry))

        # Pass 3: Match remaining 1-to-1 only if unpaid (staff reassignment on unpaid tip)
        remaining_unpaid = [
            t for t in remaining_existing
            if str(t.id) not in matched_ids and float(t.paid_out_amount or 0.0) <= 0.005
        ]
        for idx, entry in still_unmatched:
            if remaining_unpaid:
                reassigned = remaining_unpaid.pop(0)
                matched_ids.add(str(reassigned.id))
                ordered_results[idx] = (reassigned, entry)
            else:
                ordered_results[idx] = (None, entry)

        matches = [pair for pair in ordered_results if pair is not None]

        # Handle removed tips (in existing_tips but not matched)
        for old_tip in existing_tips:
            if str(old_tip.id) in matched_ids:
                continue
            paid_out = _d(old_tip.paid_out_amount)
            prev_tip_amt = float(old_tip.tip_amount or 0.0)
            prev_collected = float(old_tip.collected_amount or 0.0)
            if paid_out <= Decimal("0.005"):
                old_tip.is_deleted = True
                old_tip.deleted_at = now_utc()
                old_tip.is_cancelled = True
                old_tip.tip_amount = 0.0
                old_tip.collected_amount = 0.0
                old_tip.remaining_payable = 0.0
                old_tip.collection_status = "CANCELLED"
                old_tip.payout_status = "CANCELLED"
                old_tip.reversal_reason = "Removed during invoice edit"
                old_tip.audit_history.append(
                    TipAuditEntry(
                        event="CANCELLED",
                        previous_tip_amount=prev_tip_amt,
                        new_tip_amount=0.0,
                        previous_collected_amount=prev_collected,
                        new_collected_amount=0.0,
                        actor_id=actor_id,
                        note="Tip removed during invoice edit",
                    )
                )
                await old_tip.save(**sk)
            else:
                # Paid-out tips must NEVER silently disappear -> record recovery adjustment
                recovery_amt = _r(paid_out)
                old_tip.is_cancelled = True
                old_tip.tip_amount = 0.0
                old_tip.collected_amount = 0.0
                old_tip.remaining_payable = 0.0
                old_tip.overpaid_recovery_balance = recovery_amt
                old_tip.collection_status = "CANCELLED"
                old_tip.payout_status = "RECOVERABLE"
                old_tip.reversal_reason = "Tip removed after staff payout"
                old_tip.audit_history.append(
                    TipAuditEntry(
                        event="RECOVERY_CREATED",
                        previous_tip_amount=prev_tip_amt,
                        new_tip_amount=0.0,
                        previous_collected_amount=prev_collected,
                        new_collected_amount=0.0,
                        previous_paid_out_amount=recovery_amt,
                        new_paid_out_amount=recovery_amt,
                        actor_id=actor_id,
                        note=f"Tip removed after Rs. {recovery_amt:.2f} already paid out; recovery created",
                    )
                )
                await old_tip.save(**sk)
                await TipAdjustment(
                    tenant_id=tenant_id,
                    salon_id=salon_id,
                    staff_id=old_tip.staff_id,
                    staff_name=old_tip.staff_name,
                    tip_id=str(old_tip.id),
                    invoice_id=invoice_id,
                    invoice_number=getattr(invoice, "invoice_number", None),
                    appointment_id=appointment_id or getattr(invoice, "appointment_id", None),
                    adjustment_type="EDIT_REDUCTION_AFTER_PAYOUT",
                    amount=recovery_amt,
                    previous_collected_amount=prev_collected,
                    new_collected_amount=0.0,
                    already_paid_out_amount=recovery_amt,
                    reason="Tip removed during invoice edit after payout",
                    performed_by=actor_id,
                ).insert(**sk)

        # Update or create matched tips
        active_tip_docs: List[StaffTip] = []
        inv_date = _ensure_utc(getattr(invoice, "finalized_at", None) or getattr(invoice, "created_at", None)) or now_utc()
        for existing_doc, entry in matches:
            if existing_doc is not None:
                if existing_doc.staff_id != entry["staff_id"] and _d(existing_doc.paid_out_amount) > Decimal("0.005"):
                    raise ImmutableResourceException(
                        "Cannot reassign staff for a tip that has already been paid out"
                    )
                changed = (
                    existing_doc.staff_id != entry["staff_id"]
                    or abs(float(existing_doc.tip_amount or 0.0) - entry["amount"]) > 0.005
                )
                prev_amt = float(existing_doc.tip_amount or 0.0)
                existing_doc.staff_id = entry["staff_id"]
                existing_doc.staff_name = entry["staff_name"]
                existing_doc.tip_amount = entry["amount"]
                existing_doc.invoice_number = getattr(invoice, "invoice_number", existing_doc.invoice_number)
                existing_doc.appointment_id = appointment_id or getattr(invoice, "appointment_id", existing_doc.appointment_id)
                if bill_id:
                    existing_doc.bill_id = bill_id
                existing_doc.client_id = customer_id
                existing_doc.client_name = customer_name
                existing_doc.client_phone = customer_phone
                if changed:
                    existing_doc.audit_history.append(
                        TipAuditEntry(
                            event="EDITED",
                            previous_tip_amount=prev_amt,
                            new_tip_amount=entry["amount"],
                            actor_id=actor_id,
                            note="Tip updated via invoice edit",
                        )
                    )
                await existing_doc.save(**sk)
                active_tip_docs.append(existing_doc)
            else:
                new_tip = StaffTip(
                    tenant_id=tenant_id,
                    salon_id=salon_id,
                    invoice_id=invoice_id,
                    invoice_number=getattr(invoice, "invoice_number", None),
                    appointment_id=appointment_id or getattr(invoice, "appointment_id", None),
                    bill_id=bill_id,
                    client_id=customer_id,
                    client_name=customer_name,
                    client_phone=customer_phone,
                    staff_id=entry["staff_id"],
                    staff_name=entry["staff_name"],
                    tip_amount=entry["amount"],
                    collected_amount=0.0,
                    refunded_amount=0.0,
                    paid_out_amount=0.0,
                    remaining_payable=0.0,
                    overpaid_recovery_balance=0.0,
                    collection_status="PENDING",
                    payout_status="UNPAID",
                    invoice_date=inv_date,
                    audit_history=[
                        TipAuditEntry(
                            event="CREATED",
                            new_tip_amount=entry["amount"],
                            actor_id=actor_id,
                            note=f"Tip recorded on invoice {getattr(invoice, 'invoice_number', '')}".strip(),
                        )
                    ],
                )
                await new_tip.insert(**sk)
                active_tip_docs.append(new_tip)

        await self.reconcile_invoice_tip_collections(
            invoice=invoice,
            appointment_status=appointment_status,
            actor_id=actor_id,
            reason="Invoice sync",
            is_refund=False,
            session=session,
        )

        snapshots = [
            TipLineItem(
                tip_id=str(t.id),
                staff_id=t.staff_id,
                staff_name=t.staff_name,
                amount=t.tip_amount,
            )
            for t in active_tip_docs
        ]
        return snapshots

    async def reconcile_invoice_tip_collections(
        self,
        *,
        invoice: Any,
        appointment_status: Optional[str] = None,
        actor_id: Optional[str] = None,
        reason: Optional[str] = None,
        is_refund: bool = False,
        session: Any = None,
    ) -> List[StaffTip]:
        """
        Recomputes collected tip amounts, payout eligibility, and refund/recovery adjustments
        whenever an invoice's payment, refund, edit, or cancellation state changes.
        """
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        invoice_id = str(invoice.id)
        salon_id = str(invoice.salon_id)
        tenant_id = getattr(invoice, "tenant_id", None) or await self._resolve_salon_tenant(
            salon_id,
            session=session,
        )

        tips = await StaffTip.find(
            {"invoice_id": invoice_id, "is_deleted": False, "is_cancelled": False},
            **sk,
        ).sort("+created_at", "+_id").to_list()
        if not tips:
            return []

        is_voided_or_cancelled = (
            (getattr(invoice, "status", "") or "").strip().upper() == "VOIDED"
            or (appointment_status or "").strip().upper() == "CANCELLED"
            or bool(getattr(invoice, "is_deleted", False))
        )

        ratio = self.calculate_invoice_collected_ratio(
            total_amount=float(getattr(invoice, "total_amount", 0.0) or 0.0),
            paid_amount=float(getattr(invoice, "paid_amount", 0.0) or 0.0),
            payment_status=getattr(invoice, "payment_status", "PENDING") or "PENDING",
            is_voided_or_cancelled=is_voided_or_cancelled,
        )
        allocated_collected = self.allocate_tip_collections(
            [float(t.tip_amount or 0.0) for t in tips],
            ratio,
        )

        for tip, new_coll_val in zip(tips, allocated_collected):
            prev_coll = _d(tip.collected_amount)
            new_coll = _d(new_coll_val)
            paid_out = _d(tip.paid_out_amount)
            tip_amt = _d(tip.tip_amount)
            prev_recovery = _d(tip.overpaid_recovery_balance)

            if is_voided_or_cancelled:
                tip.is_cancelled = True
                tip.reversal_reason = reason or "Invoice cancelled/voided"
                tip.collection_status = "CANCELLED"
                tip.collected_amount = 0.0
                tip.remaining_payable = 0.0
                if paid_out > Decimal("0.005"):
                    recovery = _r(paid_out)
                    tip.overpaid_recovery_balance = recovery
                    tip.payout_status = "RECOVERABLE"
                    delta_rec = _d(recovery) - prev_recovery
                    if delta_rec > Decimal("0.005"):
                        await TipAdjustment(
                            tenant_id=tenant_id,
                            salon_id=salon_id,
                            staff_id=tip.staff_id,
                            staff_name=tip.staff_name,
                            tip_id=str(tip.id),
                            invoice_id=invoice_id,
                            invoice_number=getattr(invoice, "invoice_number", None),
                            appointment_id=getattr(invoice, "appointment_id", None),
                            adjustment_type="CANCELLATION_AFTER_PAYOUT",
                            amount=_r(delta_rec),
                            previous_collected_amount=_r(prev_coll),
                            new_collected_amount=0.0,
                            already_paid_out_amount=_r(paid_out),
                            reason=reason or "Invoice cancelled after staff payout",
                            performed_by=actor_id,
                        ).insert(**sk)
                else:
                    tip.overpaid_recovery_balance = 0.0
                    tip.payout_status = "CANCELLED"

                tip.audit_history.append(
                    TipAuditEntry(
                        event="CANCELLED",
                        previous_collected_amount=_r(prev_coll),
                        new_collected_amount=0.0,
                        previous_paid_out_amount=_r(paid_out),
                        new_paid_out_amount=_r(paid_out),
                        actor_id=actor_id,
                        note=reason or "Invoice cancelled/voided",
                    )
                )
                await tip.save(**sk)
                continue

            # Active (non-cancelled) invoice reconciliation
            tip.collected_amount = _r(new_coll)
            if new_coll > Decimal("0") and tip.collection_date is None:
                tip.collection_date = now_utc()

            if is_refund and new_coll < prev_coll:
                refund_delta = prev_coll - new_coll
                tip.refunded_amount = _r(_d(tip.refunded_amount) + refund_delta)

            refunded_amt = _d(tip.refunded_amount)
            if refunded_amt > Decimal("0.005"):
                if new_coll <= Decimal("0.005"):
                    tip.collection_status = "REFUNDED"
                elif new_coll < tip_amt:
                    tip.collection_status = "PARTIALLY_REFUNDED"
                else:
                    tip.collection_status = "COLLECTED"
            else:
                if new_coll >= tip_amt and tip_amt > Decimal("0"):
                    tip.collection_status = "COLLECTED"
                elif new_coll > Decimal("0.005"):
                    tip.collection_status = "PARTIALLY_COLLECTED"
                else:
                    tip.collection_status = "PENDING"

            offset_amt = _d(getattr(tip, "recovered_offset_amount", 0.0))
            settled_total = paid_out + offset_amt
            if new_coll >= settled_total:
                tip.remaining_payable = _r(new_coll - settled_total)
                tip.overpaid_recovery_balance = 0.0
                if settled_total <= Decimal("0.005"):
                    tip.payout_status = "UNPAID"
                elif tip.remaining_payable <= 0.005:
                    tip.payout_status = "PAID"
                else:
                    tip.payout_status = "PARTIALLY_PAID"
            else:
                # Collected dropped below already settled/paid-out amount!
                tip.remaining_payable = 0.0
                recovery = _r(settled_total - new_coll)
                tip.overpaid_recovery_balance = recovery
                tip.payout_status = "RECOVERABLE"
                delta_rec = _d(recovery) - prev_recovery
                if delta_rec > Decimal("0.005"):
                    adj_type = "REFUND_AFTER_PAYOUT" if is_refund else "EDIT_REDUCTION_AFTER_PAYOUT"
                    await TipAdjustment(
                        tenant_id=tenant_id,
                        salon_id=salon_id,
                        staff_id=tip.staff_id,
                        staff_name=tip.staff_name,
                        tip_id=str(tip.id),
                        invoice_id=invoice_id,
                        invoice_number=getattr(invoice, "invoice_number", None),
                        appointment_id=getattr(invoice, "appointment_id", None),
                        adjustment_type=adj_type,
                        amount=_r(delta_rec),
                        previous_collected_amount=_r(prev_coll),
                        new_collected_amount=_r(new_coll),
                        already_paid_out_amount=_r(paid_out),
                        reason=reason or "Collected tip reduced below paid-out balance",
                        performed_by=actor_id,
                    ).insert(**sk)

            if abs(_r(prev_coll) - _r(new_coll)) > 0.005 or is_refund:
                tip.audit_history.append(
                    TipAuditEntry(
                        event="REFUNDED" if is_refund else "COLLECTED_UPDATED",
                        previous_collected_amount=_r(prev_coll),
                        new_collected_amount=_r(new_coll),
                        previous_paid_out_amount=_r(paid_out),
                        new_paid_out_amount=_r(paid_out),
                        actor_id=actor_id,
                        note=reason or "Payment collection reconciled",
                    )
                )
            await tip.save(**sk)

        return tips

    async def get_invoice_tips(
        self,
        *,
        invoice_id: str,
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        query: Dict[str, Any] = {"invoice_id": invoice_id, "is_deleted": False}
        if tenant_id:
            query["tenant_id"] = tenant_id
        tips = await StaffTip.find(query).sort("+created_at", "+_id").to_list()
        adjustments = await TipAdjustment.find(
            {"invoice_id": invoice_id, "is_deleted": False, **({"tenant_id": tenant_id} if tenant_id else {})}
        ).sort("-created_at").to_list()
        return {
            "invoice_id": invoice_id,
            "items": [self._tip_to_dict(t) for t in tips],
            "adjustments": [self._adjustment_to_dict(a) for a in adjustments],
        }

    async def record_payout(
        self,
        *,
        salon_id: str,
        tenant_id: Optional[str],
        staff_id: str,
        payout_amount: float,
        payment_method: str,
        payment_date: Optional[datetime] = None,
        transaction_reference: Optional[str] = None,
        notes: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        tip_ids: Optional[List[str]] = None,
        actor: User,
    ) -> TipPayout:
        """
        Records a full or partial payout of collected tips to a staff member.
        Allocates across unpaid collected StaffTip records in FIFO order (or selected tip_ids).
        Prevents duplicate payouts, cross-salon payouts, and payouts exceeding eligible unpaid balance.
        """
        effective_tenant = await self._resolve_salon_tenant(salon_id, tenant_id)
        canonical_staff_id, staff_name = await self.resolve_and_validate_staff(
            staff_id=staff_id,
            salon_id=salon_id,
            tenant_id=effective_tenant,
            require_active=False,
        )

        # Duplicate payout prevention via idempotency key
        cleaned_idem = (idempotency_key or "").strip() or None
        if cleaned_idem:
            dup = await TipPayout.find_one(
                {
                    "tenant_id": effective_tenant,
                    "idempotency_key": cleaned_idem,
                    "is_deleted": False,
                }
            )
            if dup:
                raise ImmutableResourceException("Duplicate tip payout request detected")

        requested = _d(payout_amount)
        if requested <= Decimal("0"):
            raise ImmutableResourceException("Payout amount must be greater than zero")

        # Fetch all eligible unpaid tips for this staff in this salon/tenant
        tip_query: Dict[str, Any] = {
            "tenant_id": effective_tenant,
            "staff_id": canonical_staff_id,
            "is_deleted": False,
            "is_cancelled": False,
            "remaining_payable": {"$gt": 0.0},
        }
        if salon_id and salon_id != effective_tenant:
            tip_query["salon_id"] = salon_id

        all_eligible_tips = await StaffTip.find(tip_query).sort("+invoice_date", "+created_at", "+_id").to_list()
        total_eligible_all = sum((_d(t.remaining_payable) for t in all_eligible_tips), Decimal("0.00"))

        # Account for any open recovery adjustments on this staff member
        adj_query: Dict[str, Any] = {
            "tenant_id": effective_tenant,
            "staff_id": canonical_staff_id,
            "status": "OPEN",
            "is_deleted": False,
        }
        if salon_id and salon_id != effective_tenant:
            adj_query["salon_id"] = salon_id
        open_adjustments = await TipAdjustment.find(adj_query).to_list()
        recovery_due = sum((_d(a.amount) for a in open_adjustments), Decimal("0.00"))

        net_eligible_all = max(total_eligible_all - recovery_due, Decimal("0.00"))

        if tip_ids:
            wanted = {str(x).strip() for x in tip_ids if str(x).strip()}
            selected_tips = [t for t in all_eligible_tips if str(t.id) in wanted]
            if len(selected_tips) != len(wanted):
                raise ResourceNotFoundException("One or more selected tip records are invalid or belong to another salon/staff")
            selected_eligible = sum((_d(t.remaining_payable) for t in selected_tips), Decimal("0.00"))
            max_allowed = min(selected_eligible, net_eligible_all)
        else:
            selected_tips = all_eligible_tips
            max_allowed = net_eligible_all

        if max_allowed <= Decimal("0.005"):
            raise ImmutableResourceException(
                "No eligible collected tip balance available for payout"
                if recovery_due <= Decimal("0")
                else f"Staff has an open recovery balance of Rs. {_r(recovery_due):.2f} exceeding unpaid tips"
            )

        if requested > max_allowed + Decimal("0.005"):
            raise ImmutableResourceException(
                f"Payout amount Rs. {_r(requested):.2f} exceeds eligible unpaid tips balance Rs. {_r(max_allowed):.2f}"
            )

        effective_date = make_aware(payment_date) if payment_date else now_utc()
        actor_id = str(actor.id)
        actor_name = user_display_name(actor)

        allocations: List[TipPayoutAllocation] = []
        remaining_to_pay = requested

        async with optional_mongo_transaction() as session:
            sk: Dict[str, Any] = {"session": session} if session is not None else {}

            # Double check inside transaction to prevent concurrent double payout
            if cleaned_idem:
                dup_tx = await TipPayout.find_one(
                    {
                        "tenant_id": effective_tenant,
                        "idempotency_key": cleaned_idem,
                        "is_deleted": False,
                    },
                    **sk,
                )
                if dup_tx:
                    raise ImmutableResourceException("Duplicate tip payout request detected")

            for tip in selected_tips:
                if remaining_to_pay <= Decimal("0.001"):
                    break
                avail = _d(tip.remaining_payable)
                if avail <= Decimal("0.001"):
                    continue
                alloc = min(remaining_to_pay, avail).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if alloc <= Decimal("0"):
                    continue

                prev_paid_out = _d(tip.paid_out_amount)
                new_paid_out = prev_paid_out + alloc
                settled_total = new_paid_out + _d(getattr(tip, "recovered_offset_amount", 0.0))
                new_remaining = max(_d(tip.collected_amount) - settled_total, Decimal("0.00"))

                tip.paid_out_amount = _r(new_paid_out)
                tip.remaining_payable = _r(new_remaining)
                tip.payout_status = "PAID" if new_remaining <= Decimal("0.005") else "PARTIALLY_PAID"
                tip.audit_history.append(
                    TipAuditEntry(
                        event="PAYOUT_RECORDED",
                        previous_paid_out_amount=_r(prev_paid_out),
                        new_paid_out_amount=_r(new_paid_out),
                        actor_id=actor_id,
                        note=f"Payout of Rs. {_r(alloc):.2f} via {payment_method}",
                    )
                )
                await tip.save(**sk)

                allocations.append(
                    TipPayoutAllocation(
                        tip_id=str(tip.id),
                        invoice_id=tip.invoice_id,
                        invoice_number=tip.invoice_number,
                        allocated_amount=_r(alloc),
                    )
                )
                remaining_to_pay = (remaining_to_pay - alloc).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

            if not allocations:
                raise ImmutableResourceException("No eligible tip records could be allocated for this payout")

            recovery_applied_total = Decimal("0.00")
            if open_adjustments and recovery_due > Decimal("0.005"):
                avail_for_offset = sum((_d(t.remaining_payable) for t in selected_tips), Decimal("0.00"))
                offset_to_apply = min(recovery_due, avail_for_offset).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                recovery_left = offset_to_apply
                for tip in selected_tips:
                    if recovery_left <= Decimal("0.001"):
                        break
                    avail_tip = _d(tip.remaining_payable)
                    if avail_tip <= Decimal("0.001"):
                        continue
                    off = min(recovery_left, avail_tip).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    tip.recovered_offset_amount = _r(_d(getattr(tip, "recovered_offset_amount", 0.0)) + off)
                    tip.remaining_payable = _r(avail_tip - off)
                    tip.payout_status = "PAID" if tip.remaining_payable <= 0.005 else "PARTIALLY_PAID"
                    tip.audit_history.append(
                        TipAuditEntry(
                            event="RECOVERY_OFFSET",
                            actor_id=actor_id,
                            note=f"Offset Rs. {_r(off):.2f} against prior tip recovery",
                        )
                    )
                    await tip.save(**sk)
                    recovery_left = (recovery_left - off).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    recovery_applied_total += off

                adj_left = recovery_applied_total
                for adj in open_adjustments:
                    if adj_left <= Decimal("0.001"):
                        break
                    adj_amt = _d(adj.amount)
                    if adj_amt <= adj_left + Decimal("0.005"):
                        adj.status = "SETTLED"
                        adj.settled_at = now_utc()
                        adj.settled_by = actor_id
                        adj.settlement_note = "Automatically offset against subsequent tip payout"
                        await adj.save(**sk)
                        try:
                            src_tip = await StaffTip.get(PydanticObjectId(adj.tip_id), **sk)
                            if src_tip and not src_tip.is_deleted:
                                src_tip.overpaid_recovery_balance = _r(
                                    max(_d(src_tip.overpaid_recovery_balance) - adj_amt, Decimal("0.00"))
                                )
                                await src_tip.save(**sk)
                        except Exception:
                            pass
                        adj_left = (adj_left - adj_amt).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            payout = TipPayout(
                tenant_id=effective_tenant,
                salon_id=salon_id,
                staff_id=canonical_staff_id,
                staff_name=staff_name,
                payout_amount=_r(requested),
                recovery_deducted=_r(recovery_applied_total),
                payment_date=effective_date,
                payment_method=payment_method,
                transaction_reference=transaction_reference,
                notes=notes,
                idempotency_key=cleaned_idem,
                allocations=allocations,
                status="COMPLETED",
                performed_by=actor_id,
                performed_by_name=actor_name,
            )
            await payout.insert(**sk)

        return payout

    async def settle_adjustment(
        self,
        *,
        adjustment_id: str,
        tenant_id: str,
        actor: User,
        settlement_note: Optional[str] = None,
    ) -> TipAdjustment:
        try:
            adj_oid = PydanticObjectId(adjustment_id)
        except Exception as exc:
            raise ResourceNotFoundException("Adjustment not found") from exc

        adj = await TipAdjustment.find_one(
            {"_id": adj_oid, "tenant_id": tenant_id, "is_deleted": False}
        )
        if not adj:
            raise ResourceNotFoundException("Tip adjustment not found")
        if adj.status == "SETTLED":
            raise ImmutableResourceException("Tip adjustment is already settled")

        adj.status = "SETTLED"
        adj.settled_at = now_utc()
        adj.settled_by = str(actor.id)
        adj.settlement_note = settlement_note
        await adj.save()

        try:
            tip = await StaffTip.get(PydanticObjectId(adj.tip_id))
            if tip and not tip.is_deleted:
                new_rec = max(_d(tip.overpaid_recovery_balance) - _d(adj.amount), Decimal("0.00"))
                tip.overpaid_recovery_balance = _r(new_rec)
                if new_rec <= Decimal("0.005"):
                    if tip.is_cancelled:
                        tip.payout_status = "CANCELLED"
                    elif _d(tip.remaining_payable) > Decimal("0.005"):
                        tip.payout_status = "PARTIALLY_PAID" if _d(tip.paid_out_amount) > Decimal("0") else "UNPAID"
                    elif _d(tip.paid_out_amount) > Decimal("0.005"):
                        tip.payout_status = "PAID"
                    else:
                        tip.payout_status = "UNPAID"
                tip.audit_history.append(
                    TipAuditEntry(
                        event="RECOVERY_SETTLED",
                        actor_id=str(actor.id),
                        note=settlement_note or f"Recovery adjustment of Rs. {adj.amount:.2f} settled",
                    )
                )
                await tip.save()
        except Exception:
            pass

        return adj

    @staticmethod
    def _tip_to_dict(tip: StaffTip) -> Dict[str, Any]:
        return {
            "id": str(tip.id),
            "salon_id": tip.salon_id,
            "invoice_id": tip.invoice_id,
            "invoice_number": tip.invoice_number,
            "appointment_id": tip.appointment_id,
            "bill_id": tip.bill_id,
            "client_id": tip.client_id,
            "client_name": tip.client_name,
            "client_phone": tip.client_phone,
            "staff_id": tip.staff_id,
            "staff_name": tip.staff_name,
            "tip_amount": round(float(tip.tip_amount or 0.0), 2),
            "collected_amount": round(float(tip.collected_amount or 0.0), 2),
            "refunded_amount": round(float(tip.refunded_amount or 0.0), 2),
            "paid_out_amount": round(float(tip.paid_out_amount or 0.0), 2),
            "remaining_payable": round(float(tip.remaining_payable or 0.0), 2),
            "overpaid_recovery_balance": round(float(tip.overpaid_recovery_balance or 0.0), 2),
            "collection_status": tip.collection_status,
            "payout_status": tip.payout_status,
            "is_cancelled": bool(tip.is_cancelled),
            "reversal_reason": tip.reversal_reason,
            "invoice_date": tip.invoice_date.isoformat() if tip.invoice_date else None,
            "collection_date": tip.collection_date.isoformat() if tip.collection_date else None,
            "created_at": tip.created_at.isoformat() if tip.created_at else None,
            "updated_at": tip.updated_at.isoformat() if tip.updated_at else None,
            "created_by": tip.created_by,
        }

    @staticmethod
    def _payout_to_dict(payout: TipPayout) -> Dict[str, Any]:
        pid = str(payout.id)
        return {
            "id": pid,
            "payout_reference": f"TP-{pid[-6:].upper()}",
            "salon_id": payout.salon_id,
            "staff_id": payout.staff_id,
            "staff_name": payout.staff_name,
            "payout_amount": round(float(payout.payout_amount or 0.0), 2),
            "recovery_deducted": round(float(getattr(payout, "recovery_deducted", 0.0) or 0.0), 2),
            "payment_date": payout.payment_date.isoformat() if payout.payment_date else None,
            "payment_method": payout.payment_method,
            "transaction_reference": payout.transaction_reference,
            "notes": payout.notes,
            "status": payout.status,
            "performed_by": payout.performed_by,
            "performed_by_name": payout.performed_by_name,
            "allocations": [
                {
                    "tip_id": a.tip_id,
                    "invoice_id": a.invoice_id,
                    "invoice_number": a.invoice_number,
                    "allocated_amount": round(float(a.allocated_amount or 0.0), 2),
                }
                for a in (payout.allocations or [])
            ],
            "created_at": payout.created_at.isoformat() if payout.created_at else None,
        }

    @staticmethod
    def _adjustment_to_dict(adj: TipAdjustment) -> Dict[str, Any]:
        amt = round(float(adj.amount or 0.0), 2)
        return {
            "id": str(adj.id),
            "salon_id": adj.salon_id,
            "staff_id": adj.staff_id,
            "staff_name": adj.staff_name,
            "tip_id": adj.tip_id,
            "invoice_id": adj.invoice_id,
            "invoice_number": adj.invoice_number,
            "appointment_id": adj.appointment_id,
            "adjustment_type": adj.adjustment_type,
            "amount": amt,
            "remaining_adjustment": 0.0 if adj.status == "SETTLED" else amt,
            "previous_collected_amount": round(float(adj.previous_collected_amount or 0.0), 2),
            "new_collected_amount": round(float(adj.new_collected_amount or 0.0), 2),
            "already_paid_out_amount": round(float(adj.already_paid_out_amount or 0.0), 2),
            "reason": adj.reason,
            "status": adj.status,
            "settled_at": adj.settled_at.isoformat() if adj.settled_at else None,
            "settled_by": adj.settled_by,
            "settlement_note": adj.settlement_note,
            "performed_by": adj.performed_by,
            "created_at": adj.created_at.isoformat() if adj.created_at else None,
        }

    def _build_tip_scope_query(
        self,
        *,
        tenant_id: str,
        salon_id: Optional[str] = None,
        staff_id: Optional[str] = None,
        collection_status: Optional[str] = None,
        payout_status: Optional[str] = None,
        start_dt: Optional[datetime] = None,
        end_dt: Optional[datetime] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        query: Dict[str, Any] = {"tenant_id": tenant_id, "is_deleted": False}
        if salon_id and salon_id != tenant_id:
            query["salon_id"] = salon_id
        if staff_id:
            query["staff_id"] = staff_id
        if collection_status:
            query["collection_status"] = collection_status.strip().upper()
        if payout_status:
            query["payout_status"] = payout_status.strip().upper()
        if start_dt or end_dt:
            date_filter: Dict[str, Any] = {}
            if start_dt:
                date_filter["$gte"] = start_dt
            if end_dt:
                date_filter["$lt"] = end_dt
            query["invoice_date"] = date_filter
        if search and search.strip():
            term = search.strip()
            query["$or"] = [
                {"staff_name": {"$regex": term, "$options": "i"}},
                {"client_name": {"$regex": term, "$options": "i"}},
                {"invoice_number": {"$regex": term, "$options": "i"}},
                {"client_phone": {"$regex": term, "$options": "i"}},
            ]
        return query

    async def get_summary(
        self,
        *,
        tenant_id: str,
        salon_id: Optional[str] = None,
        staff_id: Optional[str] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        month: Optional[int] = None,
        year: Optional[int] = None,
    ) -> Dict[str, Any]:
        start_dt, end_dt = resolve_tip_date_range(
            period=period,
            start_date=start_date,
            end_date=end_date,
            month=month,
            year=year,
        )
        query = self._build_tip_scope_query(
            tenant_id=tenant_id,
            salon_id=salon_id,
            staff_id=staff_id,
            start_dt=start_dt,
            end_dt=end_dt,
        )
        tips = await StaffTip.find(query).to_list()

        total_earned = Decimal("0.00")
        total_collected = Decimal("0.00")
        total_paid = Decimal("0.00")
        total_pending_payout = Decimal("0.00")
        total_refunded = Decimal("0.00")
        total_recovery_due = Decimal("0.00")
        active_tx_count = 0

        for t in tips:
            if not t.is_cancelled:
                active_tx_count += 1
                total_earned += _d(t.tip_amount)
                total_collected += _d(t.collected_amount)
            total_paid += _d(t.paid_out_amount)
            total_pending_payout += _d(t.remaining_payable)
            total_refunded += _d(t.refunded_amount)
            total_recovery_due += _d(t.overpaid_recovery_balance)

        net_payable = max(total_pending_payout - total_recovery_due, Decimal("0.00"))
        return {
            "total_tips_earned": _r(total_earned),
            "total_tips_collected": _r(total_collected),
            "total_tips_payable": _r(total_collected),
            "total_tips_paid": _r(total_paid),
            "pending_staff_payouts": _r(total_pending_payout),
            "net_pending_payout": _r(net_payable),
            "total_refunded": _r(total_refunded),
            "total_recovery_due": _r(total_recovery_due),
            "transaction_count": active_tx_count,
        }

    async def get_staff_summary(
        self,
        *,
        tenant_id: str,
        salon_id: Optional[str] = None,
        staff_id: Optional[str] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        month: Optional[int] = None,
        year: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        start_dt, end_dt = resolve_tip_date_range(
            period=period,
            start_date=start_date,
            end_date=end_date,
            month=month,
            year=year,
        )
        query = self._build_tip_scope_query(
            tenant_id=tenant_id,
            salon_id=salon_id,
            staff_id=staff_id,
            start_dt=start_dt,
            end_dt=end_dt,
        )
        tips = await StaffTip.find(query).to_list()

        buckets: Dict[str, Dict[str, Any]] = {}
        for t in tips:
            sid = t.staff_id
            if sid not in buckets:
                buckets[sid] = {
                    "staff_id": sid,
                    "staff_name": t.staff_name,
                    "total_tips_earned": Decimal("0.00"),
                    "total_tips_collected": Decimal("0.00"),
                    "total_tips_paid": Decimal("0.00"),
                    "pending_payout": Decimal("0.00"),
                    "recovery_due": Decimal("0.00"),
                    "refunded_amount": Decimal("0.00"),
                    "transaction_count": 0,
                }
            b = buckets[sid]
            if not t.is_cancelled:
                b["transaction_count"] += 1
                b["total_tips_earned"] += _d(t.tip_amount)
                b["total_tips_collected"] += _d(t.collected_amount)
            b["total_tips_paid"] += _d(t.paid_out_amount)
            b["pending_payout"] += _d(t.remaining_payable)
            b["recovery_due"] += _d(t.overpaid_recovery_balance)
            b["refunded_amount"] += _d(t.refunded_amount)

        rows: List[Dict[str, Any]] = []
        for b in buckets.values():
            net_eligible = max(b["pending_payout"] - b["recovery_due"], Decimal("0.00"))
            rows.append(
                {
                    "staff_id": b["staff_id"],
                    "staff_name": b["staff_name"],
                    "total_tips_earned": _r(b["total_tips_earned"]),
                    "total_tips_collected": _r(b["total_tips_collected"]),
                    "total_tips_paid": _r(b["total_tips_paid"]),
                    "pending_payout": _r(b["pending_payout"]),
                    "recovery_due": _r(b["recovery_due"]),
                    "net_eligible_payout": _r(net_eligible),
                    "refunded_amount": _r(b["refunded_amount"]),
                    "transaction_count": b["transaction_count"],
                }
            )
        rows.sort(key=lambda r: (-r["pending_payout"], -r["total_tips_collected"], r["staff_name"]))
        return rows

    async def list_ledger(
        self,
        *,
        tenant_id: str,
        salon_id: Optional[str] = None,
        staff_id: Optional[str] = None,
        collection_status: Optional[str] = None,
        payout_status: Optional[str] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        month: Optional[int] = None,
        year: Optional[int] = None,
        search: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Dict[str, Any]:
        start_dt, end_dt = resolve_tip_date_range(
            period=period,
            start_date=start_date,
            end_date=end_date,
            month=month,
            year=year,
        )
        query = self._build_tip_scope_query(
            tenant_id=tenant_id,
            salon_id=salon_id,
            staff_id=staff_id,
            collection_status=collection_status,
            payout_status=payout_status,
            start_dt=start_dt,
            end_dt=end_dt,
            search=search,
        )
        total = await StaffTip.find(query).count()
        skip = (max(page, 1) - 1) * max(limit, 1)
        items = (
            await StaffTip.find(query)
            .sort("-invoice_date", "-created_at", "-_id")
            .skip(skip)
            .limit(limit)
            .to_list()
        )
        pages = max(1, (total + limit - 1) // limit) if total > 0 else 1
        return {
            "items": [self._tip_to_dict(t) for t in items],
            "total": total,
            "page": page,
            "limit": limit,
            "pages": pages,
        }

    async def list_payouts(
        self,
        *,
        tenant_id: str,
        salon_id: Optional[str] = None,
        staff_id: Optional[str] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        month: Optional[int] = None,
        year: Optional[int] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Dict[str, Any]:
        start_dt, end_dt = resolve_tip_date_range(
            period=period,
            start_date=start_date,
            end_date=end_date,
            month=month,
            year=year,
        )
        query: Dict[str, Any] = {"tenant_id": tenant_id, "is_deleted": False}
        if salon_id and salon_id != tenant_id:
            query["salon_id"] = salon_id
        if staff_id:
            query["staff_id"] = staff_id
        if start_dt or end_dt:
            df: Dict[str, Any] = {}
            if start_dt:
                df["$gte"] = start_dt
            if end_dt:
                df["$lt"] = end_dt
            query["payment_date"] = df

        total = await TipPayout.find(query).count()
        skip = (max(page, 1) - 1) * max(limit, 1)
        items = (
            await TipPayout.find(query)
            .sort("-payment_date", "-created_at", "-_id")
            .skip(skip)
            .limit(limit)
            .to_list()
        )
        pages = max(1, (total + limit - 1) // limit) if total > 0 else 1
        return {
            "items": [self._payout_to_dict(p) for p in items],
            "total": total,
            "page": page,
            "limit": limit,
            "pages": pages,
        }

    async def list_adjustments(
        self,
        *,
        tenant_id: str,
        salon_id: Optional[str] = None,
        staff_id: Optional[str] = None,
        status: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Dict[str, Any]:
        query: Dict[str, Any] = {"tenant_id": tenant_id, "is_deleted": False}
        if salon_id and salon_id != tenant_id:
            query["salon_id"] = salon_id
        if staff_id:
            query["staff_id"] = staff_id
        if status:
            query["status"] = status.strip().upper()

        total = await TipAdjustment.find(query).count()
        skip = (max(page, 1) - 1) * max(limit, 1)
        items = (
            await TipAdjustment.find(query)
            .sort("-created_at", "-_id")
            .skip(skip)
            .limit(limit)
            .to_list()
        )
        pages = max(1, (total + limit - 1) // limit) if total > 0 else 1
        return {
            "items": [self._adjustment_to_dict(a) for a in items],
            "total": total,
            "page": page,
            "limit": limit,
            "pages": pages,
        }


tip_service = TipService()
