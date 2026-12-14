"""
Canonical payment transaction resolution, filtering, and collection aggregation.

Reuses existing Payment, Invoice, Bill, and Appointment documents so dashboard
summaries and Billing -> History views reconcile with a single source of truth.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

from beanie import PydanticObjectId

from app.models.appointment import Appointment
from app.models.bill import Bill
from app.models.billing import Invoice, Payment
from app.models.salon import Salon
from app.models.tenant import Tenant
from app.schemas.dashboard import DashboardPaymentSummary, PaymentMethodTotals
from app.utils.timezone import KOLKATA_TZ, make_aware, now_utc

EXCLUDED_PAYMENT_STATUSES: Set[str] = {
    "FAILED",
    "CANCELLED",
    "VOIDED",
    "REVERSED",
    "REFUNDED",
}

PAID_INVOICE_STATUSES: Set[str] = {"PAID", "PARTIALLY_PAID"}


def normalize_payment_method(method: Optional[str]) -> Optional[str]:
    """Normalize a payment method identifier to uppercase or None."""
    if not isinstance(method, str):
        return None
    cleaned = method.strip().upper()
    return cleaned or None


def is_payment_excluded(status: Optional[str]) -> bool:
    """Return True when a payment status represents a failed/reversed/refunded payment."""
    normalized = (status or "").strip().upper()
    return normalized in EXCLUDED_PAYMENT_STATUSES


def payment_net_amount(payment: Any) -> float:
    """Compute net collected amount for one Payment transaction after refunds."""
    if getattr(payment, "is_deleted", False):
        return 0.0
    if is_payment_excluded(getattr(payment, "status", None)):
        return 0.0
    amount = max(float(getattr(payment, "amount", 0.0) or 0.0), 0.0)
    refunded = max(float(getattr(payment, "refunded_amount", 0.0) or 0.0), 0.0)
    return round(max(amount - refunded, 0.0), 2)


def _payment_refund_total(payment: Any) -> float:
    if getattr(payment, "is_deleted", False):
        return 0.0
    status = (getattr(payment, "status", "") or "").strip().upper()
    amount = max(float(getattr(payment, "amount", 0.0) or 0.0), 0.0)
    refunded = max(float(getattr(payment, "refunded_amount", 0.0) or 0.0), 0.0)
    if status == "REFUNDED" and refunded <= 0.0:
        return round(amount, 2)
    return round(min(refunded, amount) if amount > 0 else refunded, 2)


def _to_object_ids(raw_ids: Iterable[Optional[str]]) -> List[PydanticObjectId]:
    oids: List[PydanticObjectId] = []
    seen: Set[str] = set()
    for raw in raw_ids:
        val = str(raw or "").strip()
        if not val or val in seen:
            continue
        try:
            oids.append(PydanticObjectId(val))
            seen.add(val)
        except Exception:
            continue
    return oids


async def fetch_payments_by_invoice_ids(invoice_ids: Sequence[str]) -> Dict[str, List[Payment]]:
    """Batch-fetch non-deleted Payment records grouped by invoice_id."""
    cleaned_ids = [str(iid).strip() for iid in invoice_ids if iid]
    if not cleaned_ids:
        return {}
    try:
        payments = (
            await Payment.find(
                {"invoice_id": {"$in": cleaned_ids}, "is_deleted": False}
            )
            .sort("+payment_date", "+_id")
            .to_list()
        )
    except Exception:
        return {}

    grouped: Dict[str, List[Payment]] = {}
    for payment in payments:
        inv_id = str(getattr(payment, "invoice_id", "") or "")
        if inv_id:
            grouped.setdefault(inv_id, []).append(payment)
    return grouped


def resolve_payment_breakdown(
    payments: Optional[Sequence[Any]] = None,
    *,
    payment_history: Optional[Sequence[Any]] = None,
    payment_breakdown: Optional[Sequence[Any]] = None,
    fallback_method: Optional[str] = None,
    fallback_paid: float = 0.0,
    payment_status: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Build an accurate per-bill payment method summary from transaction records.

    Priority:
    1. Actual Payment documents (supporting split installments and partial refunds).
    2. Embedded payment_breakdown entries (with amount > 0) when Payment docs are absent.
    3. Embedded payment_history entries (with amount > 0) when Payment docs are absent.
    4. Bill/Invoice/Appointment single payment_method fallback for legacy or PENDING bills.
    """
    payment_list = list(payments or [])
    fallback_norm = normalize_payment_method(fallback_method)
    p_status = (payment_status or "").strip().upper()

    if payment_list:
        seen_ids: Set[str] = set()
        method_totals: Dict[str, float] = {}
        recorded_methods: List[str] = []
        refunded_total = 0.0

        for payment in payment_list:
            if getattr(payment, "is_deleted", False):
                continue
            pid = getattr(payment, "id", None)
            if pid is not None:
                pid_str = str(pid)
                if pid_str in seen_ids:
                    continue
                seen_ids.add(pid_str)

            method = normalize_payment_method(getattr(payment, "payment_method", None)) or "OTHER"
            status = (getattr(payment, "status", "") or "").strip().upper()
            refunded_total = round(refunded_total + _payment_refund_total(payment), 2)

            if status not in {"FAILED", "CANCELLED", "VOIDED", "REVERSED"} and method not in recorded_methods:
                recorded_methods.append(method)

            net = payment_net_amount(payment)
            if net > 0:
                method_totals[method] = round(method_totals.get(method, 0.0) + net, 2)

        active_methods = [m for m, amt in method_totals.items() if amt > 0]
        methods_out = active_methods or recorded_methods or ([fallback_norm] if fallback_norm else [])
        breakdown = [
            {"method": method, "amount": round(amount, 2)}
            for method, amount in method_totals.items()
            if amount > 0
        ]
        net_paid = round(sum(item["amount"] for item in breakdown), 2)
        is_split = len(breakdown) > 1 or len(methods_out) > 1 or "SPLIT" in methods_out

        return {
            "payment_methods": methods_out,
            "payment_breakdown": breakdown,
            "is_split_payment": is_split,
            "refunded_amount": refunded_total,
            "net_paid_amount": net_paid,
        }

    breakdown_entries = [
        entry
        for entry in (payment_breakdown or [])
        if float(
            (entry.get("amount") if isinstance(entry, dict) else getattr(entry, "amount", 0.0))
            or 0.0
        )
        > 0
    ]
    if breakdown_entries:
        method_totals = {}
        for entry in breakdown_entries:
            raw_m = entry.get("method") if isinstance(entry, dict) else getattr(entry, "method", None)
            raw_a = entry.get("amount") if isinstance(entry, dict) else getattr(entry, "amount", 0.0)
            method = normalize_payment_method(raw_m) or "OTHER"
            amt = round(float(raw_a or 0.0), 2)
            if amt > 0:
                method_totals[method] = round(method_totals.get(method, 0.0) + amt, 2)
        if method_totals:
            methods_out = list(method_totals.keys())
            breakdown = [{"method": m, "amount": amt} for m, amt in method_totals.items()]
            net_paid = round(sum(item["amount"] for item in breakdown), 2)
            is_split = len(breakdown) > 1 or "SPLIT" in methods_out
            return {
                "payment_methods": methods_out,
                "payment_breakdown": breakdown,
                "is_split_payment": is_split,
                "refunded_amount": 0.0,
                "net_paid_amount": net_paid,
            }

    history_entries = [
        entry
        for entry in (payment_history or [])
        if float(getattr(entry, "amount", 0.0) or 0.0) > 0
    ]
    if history_entries:
        method_totals = {}
        for entry in history_entries:
            method = normalize_payment_method(getattr(entry, "payment_method", None)) or fallback_norm or "CASH"
            amt = round(float(getattr(entry, "amount", 0.0) or 0.0), 2)
            if amt > 0:
                method_totals[method] = round(method_totals.get(method, 0.0) + amt, 2)

        methods_out = list(method_totals.keys())
        breakdown = [{"method": m, "amount": amt} for m, amt in method_totals.items()]
        net_paid = round(sum(item["amount"] for item in breakdown), 2)
        is_split = len(breakdown) > 1 or "SPLIT" in methods_out
        return {
            "payment_methods": methods_out,
            "payment_breakdown": breakdown,
            "is_split_payment": is_split,
            "refunded_amount": 0.0,
            "net_paid_amount": net_paid,
        }

    methods_out = [fallback_norm] if fallback_norm else []
    paid_val = max(float(fallback_paid or 0.0), 0.0)
    breakdown = (
        [{"method": fallback_norm or "OTHER", "amount": round(paid_val, 2)}]
        if paid_val > 0 and p_status in PAID_INVOICE_STATUSES
        else []
    )
    return {
        "payment_methods": methods_out,
        "payment_breakdown": breakdown,
        "is_split_payment": fallback_norm == "SPLIT",
        "refunded_amount": 0.0,
        "net_paid_amount": round(sum(item["amount"] for item in breakdown), 2),
    }


def matches_payment_method_filter(
    payment_info: Dict[str, Any],
    payment_method_filter: Optional[str],
) -> bool:
    """Check whether a resolved bill/appointment payment summary matches a filter option."""
    target = normalize_payment_method(payment_method_filter)
    if not target:
        return True

    methods = {
        m
        for m in (payment_info.get("payment_methods") or [])
        if isinstance(m, str) and m.strip()
    }
    if target == "SPLIT":
        return bool(payment_info.get("is_split_payment")) or "SPLIT" in methods
    if target == "OTHER":
        return any(m not in {"CASH", "UPI", "CARD"} for m in methods)
    return target in methods


def collected_amount_for_filter(
    payment_info: Dict[str, Any],
    payment_method_filter: Optional[str],
) -> float:
    """Return the net collected amount attributable to the active payment method filter."""
    breakdown = payment_info.get("payment_breakdown") or []
    target = normalize_payment_method(payment_method_filter)
    if not target:
        return round(sum(float(item.get("amount") or 0.0) for item in breakdown), 2)
    if target == "SPLIT":
        if payment_info.get("is_split_payment"):
            return round(sum(float(item.get("amount") or 0.0) for item in breakdown), 2)
        return 0.0
    if target == "OTHER":
        return round(
            sum(
                float(item.get("amount") or 0.0)
                for item in breakdown
                if item.get("method") not in {"CASH", "UPI", "CARD"}
            ),
            2,
        )
    return round(
        sum(
            float(item.get("amount") or 0.0)
            for item in breakdown
            if item.get("method") == target
        ),
        2,
    )


async def resolve_salon_timezone(tenant_id: str) -> ZoneInfo:
    """
    Resolve salon local timezone.

    Uses explicitly configured non-UTC Salon/Tenant timezone when present,
    defaulting to Asia/Kolkata (matching billing & appointment modules).
    """
    tz_candidate: Optional[str] = None
    try:
        try:
            scope_oid = PydanticObjectId(tenant_id)
            branch_salon = await Salon.find_one({"_id": scope_oid, "is_deleted": False})
            if branch_salon and getattr(branch_salon, "timezone", None):
                tz_candidate = str(branch_salon.timezone).strip()
        except Exception:
            pass
        if not tz_candidate or tz_candidate.upper() == "UTC":
            salon = await Salon.find_one({"tenant_id": tenant_id, "is_deleted": False})
            if salon and getattr(salon, "timezone", None):
                tz_candidate = str(salon.timezone).strip()
    except Exception:
        tz_candidate = None

    if not tz_candidate or tz_candidate.upper() == "UTC":
        try:
            tenant_oid = PydanticObjectId(tenant_id)
            tenant = await Tenant.find_one({"_id": tenant_oid, "is_deleted": False})
            if tenant and getattr(tenant, "timezone", None):
                tz_candidate = str(tenant.timezone).strip()
        except Exception:
            pass

    if tz_candidate and tz_candidate.upper() != "UTC":
        try:
            return ZoneInfo(tz_candidate)
        except Exception:
            pass
    return KOLKATA_TZ


def new_method_bucket() -> Dict[str, float]:
    return {"cash": 0.0, "upi": 0.0, "card": 0.0, "other": 0.0}


def accumulate_method_amount(bucket: Dict[str, float], method: Optional[str], amount: float) -> None:
    if amount <= 0:
        return
    norm = normalize_payment_method(method) or "OTHER"
    if norm == "CASH":
        bucket["cash"] = round(bucket["cash"] + amount, 2)
    elif norm == "UPI":
        bucket["upi"] = round(bucket["upi"] + amount, 2)
    elif norm == "CARD":
        bucket["card"] = round(bucket["card"] + amount, 2)
    else:
        bucket["other"] = round(bucket["other"] + amount, 2)


def finalize_method_bucket(bucket: Dict[str, float], tx_count: int) -> PaymentMethodTotals:
    cash = round(bucket["cash"], 2)
    upi = round(bucket["upi"], 2)
    card = round(bucket["card"], 2)
    other = round(bucket["other"], 2)
    total = round(cash + upi + card + other, 2)
    return PaymentMethodTotals(
        cash=cash,
        upi=upi,
        card=card,
        other=other,
        total=total,
        transaction_count=tx_count,
    )


def _accumulate_method(bucket: Dict[str, float], method: Optional[str], amount: float) -> None:
    accumulate_method_amount(bucket, method, amount)


def _finalize_bucket(bucket: Dict[str, float], tx_count: int) -> PaymentMethodTotals:
    return finalize_method_bucket(bucket, tx_count)


def invoice_has_additive_tax(invoice: Any) -> bool:
    """
    MyChair Frontdesk POS service/product prices are tax-inclusive
    (effective total == (subtotal - discount_amount) + tip_amount).
    Draft/manual/bulk tax-exclusive invoices add tax on top of line subtotals.
    Returns True only when persisted tax_amount is positive AND total_amount
    reflects additive tax rather than a tax-inclusive POS total.
    """
    tax_amt = float(getattr(invoice, "tax_amount", 0.0) or 0.0)
    if tax_amt <= 0.005:
        return False
    subtotal = float(getattr(invoice, "subtotal", 0.0) or 0.0)
    discount = float(getattr(invoice, "discount_amount", 0.0) or 0.0)
    tips = float(getattr(invoice, "tip_amount", 0.0) or 0.0)
    total = float(getattr(invoice, "total_amount", 0.0) or 0.0)
    pre_tax_total = round(max(subtotal - discount, 0.0) + tips, 2)
    if abs(total - pre_tax_total) <= 0.01:
        return False
    return True


async def compute_salon_payment_summary(
    tenant_id: str,
    *,
    salon_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> DashboardPaymentSummary:
    """
    Compute today's and current calendar month's Cash, UPI, Other, and Total
    collections for one salon tenant (or one specific branch when salon_id != tenant_id)
    from actual payment transaction records.
    """
    branch_filter = str(salon_id or "").strip()
    is_branch_scoped = bool(branch_filter and branch_filter != tenant_id)
    salon_tz = await resolve_salon_timezone(tenant_id)
    now_utc_dt = make_aware(now) if now else now_utc()
    now_local = now_utc_dt.astimezone(salon_tz)

    today_local_start = datetime(
        now_local.year, now_local.month, now_local.day, 0, 0, 0, tzinfo=salon_tz
    )
    today_local_end = today_local_start + timedelta(days=1)

    month_local_start = datetime(now_local.year, now_local.month, 1, 0, 0, 0, tzinfo=salon_tz)
    if now_local.month == 12:
        month_local_end = datetime(now_local.year + 1, 1, 1, 0, 0, 0, tzinfo=salon_tz)
    else:
        month_local_end = datetime(now_local.year, now_local.month + 1, 1, 0, 0, 0, tzinfo=salon_tz)

    today_utc_start = today_local_start.astimezone(timezone.utc)
    today_utc_end = today_local_end.astimezone(timezone.utc)
    month_utc_start = month_local_start.astimezone(timezone.utc)
    month_utc_end = month_local_end.astimezone(timezone.utc)

    # Query payments within current local calendar month (includes today).
    payment_scope_clause: Dict[str, Any] = (
        {
            "salon_id": branch_filter,
            "$or": [
                {"tenant_id": tenant_id},
                {"tenant_id": None},
            ],
        }
        if is_branch_scoped
        else {
            "$or": [
                {"tenant_id": tenant_id},
                {"tenant_id": None, "salon_id": tenant_id},
            ]
        }
    )
    month_payments = await Payment.find(
        {
            "is_deleted": False,
            "$and": [
                payment_scope_clause,
                {
                    "$or": [
                        {"payment_date": {"$gte": month_utc_start, "$lt": month_utc_end}},
                        {
                            "payment_date": None,
                            "created_at": {"$gte": month_utc_start, "$lt": month_utc_end},
                        },
                    ]
                },
            ],
        }
    ).to_list()

    # Load all eligible non-voided, non-draft invoices for the month so we can validate payments and
    # optionally fall back only for legacy invoices that lack Payment documents.
    invoice_query: Dict[str, Any] = {
        "tenant_id": tenant_id,
        "is_deleted": False,
        "status": {"$nin": ["VOIDED", "DRAFT"]},
        "$or": [
            {"finalized_at": {"$gte": month_utc_start, "$lt": month_utc_end}},
            {
                "finalized_at": None,
                "created_at": {"$gte": month_utc_start, "$lt": month_utc_end},
            },
        ],
    }
    if is_branch_scoped:
        invoice_query["salon_id"] = branch_filter
    month_invoices = await Invoice.find(invoice_query).to_list()

    invoice_map: Dict[str, Invoice] = {str(inv.id): inv for inv in month_invoices if getattr(inv, "id", None)}

    extra_invoice_ids = [
        str(p.invoice_id)
        for p in month_payments
        if getattr(p, "invoice_id", None) and str(p.invoice_id) not in invoice_map
    ]
    extra_inv_oids = _to_object_ids(extra_invoice_ids)
    if extra_inv_oids:
        # Intentionally include soft-deleted invoices in lookup so we exclude their payments.
        extra_invoices = await Invoice.find({"_id": {"$in": extra_inv_oids}}).to_list()
        for inv in extra_invoices:
            if getattr(inv, "id", None):
                invoice_map[str(inv.id)] = inv

    appointment_ids = {
        str(inv.appointment_id)
        for inv in invoice_map.values()
        if getattr(inv, "appointment_id", None)
    }
    appointment_map: Dict[str, Appointment] = {}
    appt_oids = _to_object_ids(appointment_ids)
    if appt_oids:
        # Intentionally include soft-deleted/cancelled appointments so we exclude their payments.
        appts = await Appointment.find({"_id": {"$in": appt_oids}}).to_list()
        for appt in appts:
            if getattr(appt, "id", None):
                appointment_map[str(appt.id)] = appt

    today_bucket = new_method_bucket()
    month_bucket = new_method_bucket()
    today_tx_count = 0
    month_tx_count = 0

    seen_payment_ids: Set[str] = set()
    invoices_with_payments: Set[str] = set()

    for payment in month_payments:
        if getattr(payment, "is_deleted", False):
            continue
        pid = getattr(payment, "id", None)
        if pid is not None:
            pid_str = str(pid)
            if pid_str in seen_payment_ids:
                continue
            seen_payment_ids.add(pid_str)

        inv_id = str(getattr(payment, "invoice_id", "") or "")
        if inv_id:
            invoices_with_payments.add(inv_id)

        inv = invoice_map.get(inv_id)
        if inv is not None:
            if getattr(inv, "is_deleted", False):
                continue
            if (getattr(inv, "status", "") or "").strip().upper() in {"VOIDED", "DRAFT"}:
                continue
            inv_tenant = getattr(inv, "tenant_id", None)
            if inv_tenant and inv_tenant != tenant_id:
                continue
            if is_branch_scoped and getattr(inv, "salon_id", None) and str(inv.salon_id) != branch_filter:
                continue
            if getattr(inv, "appointment_id", None):
                appt = appointment_map.get(str(inv.appointment_id))
                if appt is not None and (
                    getattr(appt, "is_deleted", False)
                    or (getattr(appt, "status", "") or "").strip().upper() == "CANCELLED"
                ):
                    continue
        elif is_branch_scoped and getattr(payment, "salon_id", None) != branch_filter:
            continue

        net = payment_net_amount(payment)
        if net <= 0:
            continue

        raw_dt = getattr(payment, "payment_date", None) or getattr(payment, "created_at", None)
        if not raw_dt:
            continue
        pay_utc = make_aware(raw_dt)
        if not (month_utc_start <= pay_utc < month_utc_end):
            continue

        _accumulate_method(month_bucket, getattr(payment, "payment_method", None), net)
        month_tx_count += 1
        if today_utc_start <= pay_utc < today_utc_end:
            _accumulate_method(today_bucket, getattr(payment, "payment_method", None), net)
            today_tx_count += 1

    # Fallback ONLY for eligible paid invoices in the month that have zero Payment records
    # anywhere in the payments collection (e.g., legacy records or pre-ledger invoices).
    candidate_fallback_invoices = [
        inv
        for inv in month_invoices
        if getattr(inv, "id", None)
        and str(inv.id) not in invoices_with_payments
        and float(getattr(inv, "paid_amount", 0.0) or 0.0) > 0
        and (getattr(inv, "payment_status", "") or "").strip().upper() in PAID_INVOICE_STATUSES
    ]

    if candidate_fallback_invoices:
        candidate_ids = [str(inv.id) for inv in candidate_fallback_invoices]
        existing_elsewhere = await Payment.find(
            {"invoice_id": {"$in": candidate_ids}, "is_deleted": False}
        ).to_list()
        for p in existing_elsewhere:
            if getattr(p, "invoice_id", None):
                invoices_with_payments.add(str(p.invoice_id))

        missing_invoices = [
            inv for inv in candidate_fallback_invoices if str(inv.id) not in invoices_with_payments
        ]
        bill_map: Dict[str, Bill] = {}
        missing_appt_ids = [
            str(inv.appointment_id)
            for inv in missing_invoices
            if getattr(inv, "appointment_id", None)
        ]
        if missing_appt_ids:
            bills = await Bill.find(
                {"appointment_id": {"$in": missing_appt_ids}, "is_deleted": False}
            ).to_list()
            for b in bills:
                if getattr(b, "appointment_id", None):
                    bill_map[str(b.appointment_id)] = b

        for inv in missing_invoices:
            appt_id = str(getattr(inv, "appointment_id", "") or "")
            appt = appointment_map.get(appt_id) if appt_id else None
            if appt is not None and (
                getattr(appt, "is_deleted", False)
                or (getattr(appt, "status", "") or "").strip().upper() == "CANCELLED"
            ):
                continue

            history_source = None
            bill_doc = bill_map.get(appt_id) if appt_id else None
            if bill_doc and getattr(bill_doc, "payment_history", None):
                history_source = [
                    e for e in bill_doc.payment_history if float(getattr(e, "amount", 0.0) or 0.0) > 0
                ]
            elif appt and getattr(appt, "payment_history", None):
                history_source = [
                    e for e in appt.payment_history if float(getattr(e, "amount", 0.0) or 0.0) > 0
                ]

            if history_source:
                for entry in history_source:
                    amt = round(float(getattr(entry, "amount", 0.0) or 0.0), 2)
                    raw_dt = getattr(entry, "paid_at", None) or getattr(inv, "finalized_at", None) or getattr(inv, "created_at", None)
                    if amt <= 0 or not raw_dt:
                        continue
                    entry_utc = make_aware(raw_dt)
                    if not (month_utc_start <= entry_utc < month_utc_end):
                        continue
                    method = getattr(entry, "payment_method", None) or getattr(inv, "payment_method", None)
                    _accumulate_method(month_bucket, method, amt)
                    month_tx_count += 1
                    if today_utc_start <= entry_utc < today_utc_end:
                        _accumulate_method(today_bucket, method, amt)
                        today_tx_count += 1
            elif getattr(inv, "payment_breakdown", None):
                inv_dt = getattr(inv, "finalized_at", None) or getattr(inv, "created_at", None)
                if not inv_dt:
                    continue
                inv_utc = make_aware(inv_dt)
                if not (month_utc_start <= inv_utc < month_utc_end):
                    continue
                for pb in inv.payment_breakdown:
                    pb_amt = round(float(getattr(pb, "amount", 0.0) or 0.0), 2)
                    pb_method = getattr(pb, "method", None)
                    if pb_amt <= 0:
                        continue
                    _accumulate_method(month_bucket, pb_method, pb_amt)
                    month_tx_count += 1
                    if today_utc_start <= inv_utc < today_utc_end:
                        _accumulate_method(today_bucket, pb_method, pb_amt)
                        today_tx_count += 1
            else:
                paid_amt = round(float(getattr(inv, "paid_amount", 0.0) or 0.0), 2)
                raw_dt = getattr(inv, "finalized_at", None) or getattr(inv, "created_at", None)
                if paid_amt <= 0 or not raw_dt:
                    continue
                inv_utc = make_aware(raw_dt)
                if not (month_utc_start <= inv_utc < month_utc_end):
                    continue
                _accumulate_method(month_bucket, getattr(inv, "payment_method", None), paid_amt)
                month_tx_count += 1
                if today_utc_start <= inv_utc < today_utc_end:
                    _accumulate_method(today_bucket, getattr(inv, "payment_method", None), paid_amt)
                    today_tx_count += 1

    return DashboardPaymentSummary(
        today=_finalize_bucket(today_bucket, today_tx_count),
        monthly=_finalize_bucket(month_bucket, month_tx_count),
        today_date=now_local.strftime("%Y-%m-%d"),
        month_label=now_local.strftime("%B %Y"),
        currency="INR",
        timezone=getattr(salon_tz, "key", "Asia/Kolkata"),
    )
