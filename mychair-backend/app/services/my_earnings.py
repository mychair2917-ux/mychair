from __future__ import annotations

import calendar
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from beanie import PydanticObjectId

from app.core import tenant_context
from app.models.appointment import Appointment
from app.models.billing import Invoice, Payment
from app.models.payroll import Payroll
from app.models.salon import Salon
from app.models.staff import Staff
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.my_earnings import (
    BestEarningDay,
    BreakdownMetric,
    DailyEarningsRow,
    EarningsActivityItem,
    EarningsSummary,
    EarningsTransactionsResponse,
    EarningsTrendPoint,
    IncentiveBreakdown,
    SalaryHistoryItem,
    SalaryHistoryResponse,
    WalletOverview,
    WalletTransaction,
)
from app.utils.timezone import KOLKATA_TZ, now_utc
from app.services.incentive import IncentiveCalculationService, StaffIncentiveConfig
from app.services.payment_summary import invoice_has_additive_tax, resolve_salon_timezone


PAID_INVOICE_STATUSES = {"PAID", "PARTIALLY_PAID"}
COMPLETED_APPOINTMENT_STATUSES = {"COMPLETED"}


@dataclass
class _LineLedger:
    key: str
    date: datetime
    item_type: str
    item_name: str
    quantity: int
    staff_id: str
    staff_name: Optional[str]
    client_name: Optional[str]
    appointment_id: Optional[str]
    invoice_id: str
    invoice_number: str
    gross_amount: float
    net_amount: float
    commission_rate_pct: float
    incentive_amount: float
    refund_amount: float
    tax_amount: float
    payment_status: str
    earning_status: str
    is_eligible: bool


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Normalize a potentially naive datetime to UTC-aware."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class MyEarningsService:
    def _resolve_tenant_id(self, actor: User) -> str:
        """Return the tenant/org ID for the given user (used for DB tenant isolation)."""
        actor_tenant = str(getattr(actor, "tenant_id", None) or "").strip()
        if actor_tenant and actor_tenant != "system":
            return actor_tenant
        return tenant_context.get_tenant_id() or actor_tenant

    def _resolve_salon_id(self, actor: User) -> str:
        """Return the salon/branch ID for the given user. Falls back to tenant_id if branch_id is not set."""
        return str(actor.branch_id or "").strip() or self._resolve_tenant_id(actor)

    @staticmethod
    def _safe_round(value: float) -> float:
        return round(value, 2)

    @staticmethod
    def _line_total(unit_price: float, quantity: int, discount: float) -> float:
        return round(max((unit_price * quantity) - discount, 0.0), 2)

    @staticmethod
    def _line_tax(subtotal: float, tax_rate: float) -> float:
        return round(max(subtotal, 0.0) * max(tax_rate, 0.0) / 100.0, 2)

    @staticmethod
    def _day_range(day: datetime, tz: ZoneInfo = KOLKATA_TZ) -> Tuple[datetime, datetime]:
        local = day.astimezone(tz)
        local_start = datetime(local.year, local.month, local.day, 0, 0, 0, tzinfo=tz)
        local_end = local_start + timedelta(days=1)
        return local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)

    @staticmethod
    def _month_range(month: int, year: int, tz: ZoneInfo = KOLKATA_TZ) -> Tuple[datetime, datetime]:
        local_start = datetime(year, month, 1, 0, 0, 0, tzinfo=tz)
        if month == 12:
            local_end = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=tz)
        else:
            local_end = datetime(year, month + 1, 1, 0, 0, 0, tzinfo=tz)
        return local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)

    @staticmethod
    def _shift_month(month: int, year: int, delta: int) -> Tuple[int, int]:
        absolute = (year * 12 + (month - 1)) + delta
        shifted_year = absolute // 12
        shifted_month = (absolute % 12) + 1
        return shifted_month, shifted_year

    @staticmethod
    def _week_range(day: datetime, tz: ZoneInfo = KOLKATA_TZ) -> Tuple[datetime, datetime]:
        local = day.astimezone(tz)
        local_day_start = datetime(local.year, local.month, local.day, 0, 0, 0, tzinfo=tz)
        local_start = local_day_start - timedelta(days=local_day_start.weekday())
        local_end = local_start + timedelta(days=7)
        return local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)

    @staticmethod
    def _parse_iso_date(value: Optional[str], tz: ZoneInfo = KOLKATA_TZ) -> Optional[datetime]:
        if not value:
            return None
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=tz)
        return parsed.astimezone(tz)

    def _resolve_range(
        self,
        today: datetime,
        month: Optional[int],
        year: Optional[int],
        period: Optional[str],
        start_date: Optional[str],
        end_date: Optional[str],
        tz: ZoneInfo = KOLKATA_TZ,
    ) -> Tuple[datetime, datetime, int, int, str]:
        today_local = today.astimezone(tz)
        normalized_period = (period or "monthly").strip().lower()
        active_month = month or today_local.month
        active_year = year or today_local.year

        if normalized_period == "daily":
            start, end = self._day_range(today, tz)
            return start, end, today_local.month, today_local.year, "daily"

        if normalized_period == "weekly":
            start, end = self._week_range(today, tz)
            local_start = start.astimezone(tz)
            return start, end, local_start.month, local_start.year, "weekly"

        if normalized_period == "custom":
            start_local = self._parse_iso_date(start_date, tz)
            end_local = self._parse_iso_date(end_date, tz)
            if not start_local and not end_local:
                start, end = self._month_range(active_month, active_year, tz)
                return start, end, active_month, active_year, "custom"
            if not start_local:
                start_local = end_local
            if not end_local:
                end_local = start_local
            start_day = datetime(start_local.year, start_local.month, start_local.day, 0, 0, 0, tzinfo=tz)
            end_day = datetime(end_local.year, end_local.month, end_local.day, 0, 0, 0, tzinfo=tz) + timedelta(days=1)
            if start_day > end_day:
                start_day, end_day = end_day - timedelta(days=1), start_day + timedelta(days=1)
            return start_day.astimezone(timezone.utc), end_day.astimezone(timezone.utc), start_day.month, start_day.year, "custom"

        start, end = self._month_range(active_month, active_year, tz)
        return start, end, active_month, active_year, "monthly"

    @staticmethod
    def _elapsed_days(start: datetime, end: datetime, today: datetime) -> Tuple[int, int]:
        total_days = max(round((end - start).total_seconds() / 86400), 1)
        effective_end = min(end, today + timedelta(days=1))
        elapsed = max(int((effective_end - start).total_seconds() // 86400), 0)
        return min(elapsed, total_days), total_days

    def _salary_for_range(self, actor: User, start: datetime, end: datetime, today: datetime) -> float:
        salary = float(actor.salary or 0.0)
        salary_type = (actor.salary_type or "monthly").lower()
        elapsed_days, _ = self._elapsed_days(start, end, today)
        if elapsed_days <= 0:
            return 0.0
        if salary_type == "daily":
            return self._safe_round(salary * elapsed_days)
        if salary_type == "weekly":
            return self._safe_round((salary / 7.0) * elapsed_days)
        month_days = calendar.monthrange(start.year, start.month)[1]
        return self._safe_round((salary / max(month_days, 1)) * elapsed_days)

    async def _payment_map(self, invoice_ids: List[str]) -> Dict[str, List[Payment]]:
        if not invoice_ids:
            return {}
        payments = await Payment.find(
            {"invoice_id": {"$in": invoice_ids}, "is_deleted": False}
        ).sort("+payment_date").to_list()
        grouped: Dict[str, List[Payment]] = {}
        for payment in payments:
            grouped.setdefault(payment.invoice_id, []).append(payment)
        return grouped

    def _refund_ratio(self, invoice: Invoice, payments: List[Payment]) -> float:
        refunded_total = sum(max(payment.refunded_amount, 0.0) for payment in payments)
        if invoice.total_amount <= 0:
            return 0.0
        return min(max(refunded_total / invoice.total_amount, 0.0), 1.0)

    async def _appointment_map(self, appointment_ids: List[str]) -> Dict[str, Appointment]:
        object_ids = []
        for appointment_id in appointment_ids:
            try:
                object_ids.append(PydanticObjectId(appointment_id))
            except Exception:
                continue
        if not object_ids:
            return {}
        # Intentionally include soft-deleted appointments so their orphan invoices are excluded.
        appointments = await Appointment.find(
            {"_id": {"$in": object_ids}}
        ).to_list()
        return {str(appointment.id): appointment for appointment in appointments}

    def _eligible_for_incentive(
        self, invoice: Invoice, appointment: Optional[Appointment]
    ) -> bool:
        if invoice.status == "VOIDED":
            return False
        if appointment and appointment.status == "CANCELLED":
            return False
        if appointment and appointment.status in COMPLETED_APPOINTMENT_STATUSES:
            return True
        return (invoice.payment_status or "").upper() in PAID_INVOICE_STATUSES

    async def _resolve_staff_lookup_ids(self, actor: User) -> Set[str]:
        ids: Set[str] = {str(actor.id)}
        try:
            linked_staff = await Staff.find(
                {"user_id": str(actor.id), "is_deleted": False}
            ).to_list()
            for s in linked_staff:
                if getattr(s, "id", None):
                    ids.add(str(s.id))
        except Exception:
            pass
        return ids

    @staticmethod
    def _compute_earning_status(
        invoice: Invoice,
        appt_status: Optional[str],
        is_eligible: bool,
        refund_ratio: float,
        net_collection_ratio: float,
        incentive_amount: float,
        is_settled_in_payroll: bool,
    ) -> str:
        if (invoice.status or "").upper() == "VOIDED" or (appt_status or "").upper() == "CANCELLED":
            return "CANCELLED"
        if not is_eligible:
            return "PENDING_PAYMENT"
        if net_collection_ratio <= 0 and refund_ratio > 0:
            return "REFUNDED"
        if refund_ratio > 0:
            return "PARTIALLY_REFUNDED"
        if (invoice.payment_status or "").upper() == "PARTIALLY_PAID":
            return "PARTIALLY_PAID"
        if is_settled_in_payroll and incentive_amount > 0:
            return "SETTLED"
        if incentive_amount <= 0:
            return "NO_COMMISSION"
        return "EARNED"

    async def _load_locked_payroll_map(
        self, tenant_id: str, employee_id: str, month_years: Set[Tuple[int, int]]
    ) -> Dict[Tuple[int, int], Payroll]:
        if not month_years:
            return {}
        try:
            or_clauses = [{"month": m, "year": y} for m, y in month_years]
            payrolls = await Payroll.find(
                {
                    "tenant_id": tenant_id,
                    "employee_id": employee_id,
                    "is_deleted": False,
                    "$or": or_clauses,
                }
            ).to_list()
            return {(p.month, p.year): p for p in payrolls}
        except Exception:
            return {}

    async def _load_ledgers(
        self,
        actor: User,
        start: datetime,
        end: datetime,
        salon_tz: Optional[ZoneInfo] = None,
        include_ineligible: bool = False,
    ) -> List[_LineLedger]:
        tenant_id = self._resolve_tenant_id(actor)
        if salon_tz is None:
            salon_tz = await resolve_salon_timezone(tenant_id)
        salon_id = str(actor.branch_id or "").strip() if actor.branch_id else None
        staff_ids = await self._resolve_staff_lookup_ids(actor)

        query: Dict[str, Any] = {
            "tenant_id": tenant_id,
            "is_deleted": False,
            "status": {"$ne": "DRAFT"} if include_ineligible else {"$nin": ["VOIDED", "DRAFT"]},
            "$or": [
                {"finalized_at": {"$gte": start, "$lt": end}},
                {"finalized_at": None, "created_at": {"$gte": start, "$lt": end}},
            ],
            "items.staff_id": {"$in": list(staff_ids)} if len(staff_ids) > 1 else str(actor.id),
        }
        if salon_id:
            if salon_id != tenant_id:
                query["salon_id"] = salon_id
            else:
                query["salon_id"] = {"$in": list({salon_id, tenant_id})}

        invoices = await Invoice.find(query).sort("+created_at").to_list()
        if not invoices:
            return []

        payment_map = await self._payment_map([str(invoice.id) for invoice in invoices])
        appointment_map = await self._appointment_map(
            [invoice.appointment_id for invoice in invoices if invoice.appointment_id]
        )

        month_years: Set[Tuple[int, int]] = set()
        for invoice in invoices:
            raw_date = _ensure_utc(invoice.finalized_at or invoice.created_at) or start
            local_dt = raw_date.astimezone(salon_tz)
            month_years.add((local_dt.month, local_dt.year))

        payroll_by_period = await self._load_locked_payroll_map(
            tenant_id, str(actor.id), month_years
        )

        default_cfg = StaffIncentiveConfig(
            incentive_base=bool(actor.incentive_base),
            service_incentive_percent=float(actor.service_incentive_percent or 0.0),
            product_incentive_percent=float(actor.product_incentive_percent or 0.0),
        )

        ledgers: List[_LineLedger] = []
        for invoice in invoices:
            raw_date = invoice.finalized_at or invoice.created_at
            ledger_date = _ensure_utc(raw_date) or start
            if not (start <= ledger_date < end):
                continue

            appointment = appointment_map.get(invoice.appointment_id or "")
            appt_status = (
                "CANCELLED"
                if appointment and getattr(appointment, "is_deleted", False)
                else (appointment.status if appointment else None)
            )
            payments = payment_map.get(str(invoice.id), [])

            local_dt = ledger_date.astimezone(salon_tz)
            period_payroll = payroll_by_period.get((local_dt.month, local_dt.year))
            if period_payroll and getattr(period_payroll, "is_locked", True):
                svc_pct = float(period_payroll.service_incentive_percent or 0.0)
                prod_pct = float(period_payroll.product_incentive_percent or 0.0)
                effective_cfg = StaffIncentiveConfig(
                    incentive_base=(svc_pct > 0 or prod_pct > 0),
                    service_incentive_percent=svc_pct,
                    product_incentive_percent=prod_pct,
                )
            else:
                effective_cfg = default_cfg

            staff_cfg = {sid: effective_cfg for sid in staff_ids}
            summary = IncentiveCalculationService.calculate_invoice_incentives(
                invoice=invoice,
                staff_configs=staff_cfg,
                appointment_status=appt_status,
                payments=payments,
            )
            is_settled = bool(
                period_payroll and (period_payroll.payment_status or "").upper() == "PAID"
            )
            if not include_ineligible and (not summary.is_eligible or summary.net_collection_ratio <= 0):
                continue

            has_additive_tax = invoice_has_additive_tax(invoice)
            for index, line in enumerate(summary.lines):
                if line.staff_id not in staff_ids:
                    continue
                orig_item = invoice.items[index] if index < len(invoice.items) else None
                item_tax_rate = orig_item.tax_rate if orig_item else 0.0
                tax_amount = self._line_tax(line.sales_subtotal, item_tax_rate) if has_additive_tax else 0.0
                gross_with_tax = round(line.sales_subtotal + tax_amount, 2)
                earning_status = self._compute_earning_status(
                    invoice=invoice,
                    appt_status=appt_status,
                    is_eligible=summary.is_eligible,
                    refund_ratio=summary.refund_ratio,
                    net_collection_ratio=summary.net_collection_ratio,
                    incentive_amount=line.incentive_amount,
                    is_settled_in_payroll=is_settled,
                )
                ledgers.append(
                    _LineLedger(
                        key=f"{invoice.id}:{index}",
                        date=ledger_date,
                        item_type=line.item_type,
                        item_name=line.item_name,
                        quantity=line.quantity,
                        staff_id=str(actor.id),
                        staff_name=line.staff_name,
                        client_name=invoice.customer_name,
                        appointment_id=invoice.appointment_id,
                        invoice_id=str(invoice.id),
                        invoice_number=invoice.invoice_number,
                        gross_amount=gross_with_tax,
                        net_amount=line.net_collected_sales,
                        commission_rate_pct=line.incentive_rate_pct,
                        incentive_amount=line.incentive_amount,
                        refund_amount=line.refund_amount,
                        tax_amount=tax_amount,
                        payment_status=(invoice.payment_status or "PENDING").upper(),
                        earning_status=earning_status,
                        is_eligible=bool(summary.is_eligible and summary.net_collection_ratio > 0),
                    )
                )
        return ledgers

    def _group_daily(
        self, ledgers: List[_LineLedger], salon_tz: ZoneInfo = KOLKATA_TZ
    ) -> List[DailyEarningsRow]:
        grouped: Dict[str, DailyEarningsRow] = {}
        for entry in ledgers:
            key = entry.date.astimezone(salon_tz).strftime("%Y-%m-%d")
            if key not in grouped:
                grouped[key] = DailyEarningsRow(date=entry.date)
            row = grouped[key]
            if entry.item_type == "SERVICE":
                row.service_earnings += entry.net_amount
                row.service_incentive += entry.incentive_amount
            else:
                row.product_earnings += entry.net_amount
                row.product_incentive += entry.incentive_amount
            # Staff take-home for the day is incentive only (sales are attribution, not pay).
            row.total_incentives += entry.incentive_amount
            row.total_earnings += entry.incentive_amount
            if entry.appointment_id and entry.appointment_id not in row.appointment_references:
                row.appointment_references.append(entry.appointment_id)

        rows = list(grouped.values())
        rows.sort(key=lambda row: row.date, reverse=True)
        for row in rows:
            row.service_earnings = self._safe_round(row.service_earnings)
            row.product_earnings = self._safe_round(row.product_earnings)
            row.service_incentive = self._safe_round(row.service_incentive)
            row.product_incentive = self._safe_round(row.product_incentive)
            row.total_earnings = self._safe_round(row.total_earnings)
            row.total_incentives = self._safe_round(row.total_incentives)
        return rows

    async def get_summary(
        self,
        actor: User,
        month: Optional[int] = None,
        year: Optional[int] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> EarningsSummary:
        tenant_id = self._resolve_tenant_id(actor)
        salon_tz = await resolve_salon_timezone(tenant_id)
        today = now_utc()
        start, end, active_month, active_year, range_label = self._resolve_range(
            today, month, year, period, start_date, end_date, tz=salon_tz
        )
        ledgers = await self._load_ledgers(actor, start, end, salon_tz=salon_tz)
        today_start, today_end = self._day_range(today, salon_tz)
        if today_start >= start and today_end <= end:
            today_ledgers = [
                entry for entry in ledgers if today_start <= entry.date < today_end
            ]
        else:
            today_ledgers = await self._load_ledgers(
                actor, today_start, today_end, salon_tz=salon_tz
            )

        month_service_value = sum(
            entry.net_amount for entry in ledgers if entry.item_type == "SERVICE"
        )
        month_product_value = sum(
            entry.net_amount for entry in ledgers if entry.item_type == "PRODUCT"
        )
        month_services_count = sum(
            entry.quantity for entry in ledgers if entry.item_type == "SERVICE"
        )

        today_service_value = sum(
            entry.net_amount for entry in today_ledgers if entry.item_type == "SERVICE"
        )
        today_product_value = sum(
            entry.net_amount for entry in today_ledgers if entry.item_type == "PRODUCT"
        )
        today_services_count = sum(
            entry.quantity for entry in today_ledgers if entry.item_type == "SERVICE"
        )

        month_service = sum(
            entry.incentive_amount for entry in ledgers if entry.item_type == "SERVICE"
        )
        month_product = sum(
            entry.incentive_amount for entry in ledgers if entry.item_type == "PRODUCT"
        )
        today_service = sum(
            entry.incentive_amount for entry in today_ledgers if entry.item_type == "SERVICE"
        )
        today_product = sum(
            entry.incentive_amount for entry in today_ledgers if entry.item_type == "PRODUCT"
        )
        today_incentives = today_service + today_product
        today_earnings = today_incentives
        period_incentives = self._safe_round(month_service + month_product)
        # Current Earnings = real incentives only (never invent prorated salary).
        period_total = period_incentives
        base_to_date = self._salary_for_range(actor, start, end, today)
        credited_ledgers = [entry for entry in ledgers if entry.incentive_amount > 0]
        has_real_earnings = len(credited_ledgers) > 0

        payroll = await Payroll.find_one(
            {
                "tenant_id": tenant_id,
                "employee_id": str(actor.id),
                "month": active_month,
                "year": active_year,
                "is_deleted": False,
            }
        )
        if payroll and payroll.payment_status == "PAID":
            pending_payout = 0.0
        elif payroll:
            pending_payout = self._safe_round(
                float(payroll.final_salary or 0.0) - float(payroll.final_paid_amount or 0.0)
            )
        else:
            # No payroll row yet — pending is unpaid incentives for this period only.
            pending_payout = period_incentives

        elapsed_days, total_days = self._elapsed_days(start, end, today)

        # Progress / averages stay empty until real incentive credits exist.
        if not has_real_earnings:
            projected = 0.0
            daily_average = 0.0
            month_progress = 0.0
            target_progress = 0.0
        else:
            daily_average = (
                self._safe_round(period_incentives / max(elapsed_days, 1)) if elapsed_days else 0.0
            )
            projected = (
                self._safe_round((period_incentives / elapsed_days) * total_days)
                if elapsed_days > 0
                else period_incentives
            )
            earning_days = len(
                {entry.date.astimezone(salon_tz).strftime("%Y-%m-%d") for entry in credited_ledgers}
            )
            month_progress = self._safe_round(
                (earning_days / max(elapsed_days, 1)) * 100.0
            ) if elapsed_days else 0.0
            # Pace vs linear month projection (real incentives only).
            target_progress = (
                self._safe_round((period_incentives / projected) * 100.0) if projected > 0 else 0.0
            )

        unique_appointments = {
            (entry.appointment_id or entry.invoice_id) for entry in ledgers
        }

        # Live wallet = all-time unpaid incentives (auto-credited from eligible bills).
        wallet_balance = await self._wallet_balance(actor, salon_tz=salon_tz)

        eff_svc_pct = (
            float(payroll.service_incentive_percent or 0.0)
            if payroll and getattr(payroll, "is_locked", True)
            else (float(actor.service_incentive_percent or 0.0) if actor.incentive_base else 0.0)
        )
        eff_prod_pct = (
            float(payroll.product_incentive_percent or 0.0)
            if payroll and getattr(payroll, "is_locked", True)
            else (float(actor.product_incentive_percent or 0.0) if actor.incentive_base else 0.0)
        )
        eff_incentive_base = (
            (eff_svc_pct > 0 or eff_prod_pct > 0)
            if payroll and getattr(payroll, "is_locked", True)
            else bool(actor.incentive_base)
        )

        return EarningsSummary(
            month=active_month,
            year=active_year,
            range_label=range_label,
            base_salary_to_date=base_to_date if has_real_earnings else 0.0,
            today_earnings=self._safe_round(today_earnings),
            today_incentives=self._safe_round(today_incentives),
            service_incentive_today=self._safe_round(today_service),
            product_incentive_today=self._safe_round(today_product),
            today_services_count=int(today_services_count),
            today_service_value=self._safe_round(today_service_value),
            today_product_value=self._safe_round(today_product_value),
            today_service_earnings=self._safe_round(today_service),
            month_earnings_to_date=period_total,
            month_incentives_to_date=period_incentives,
            month_services_count=int(month_services_count),
            month_service_value=self._safe_round(month_service_value),
            month_product_value=self._safe_round(month_product_value),
            month_service_earnings=self._safe_round(month_service),
            pending_payout=self._safe_round(max(pending_payout, 0.0)),
            estimated_month_end_earnings=projected,
            wallet_balance=wallet_balance,
            total_service_incentive=self._safe_round(month_service),
            total_product_incentive=self._safe_round(month_product),
            service_incentive_percent=self._safe_round(eff_svc_pct),
            product_incentive_percent=self._safe_round(eff_prod_pct),
            incentive_base=eff_incentive_base,
            timezone=getattr(salon_tz, "key", "Asia/Kolkata"),
            daily_average_earnings=daily_average,
            completed_appointments_count=len(unique_appointments),
            incentive_entries_count=len(credited_ledgers),
            month_progress_percent=min(month_progress, 100.0),
            target_progress_percent=min(target_progress, 100.0),
        )

    async def list_daily_earnings(
        self,
        actor: User,
        month: Optional[int] = None,
        year: Optional[int] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> List[DailyEarningsRow]:
        tenant_id = self._resolve_tenant_id(actor)
        salon_tz = await resolve_salon_timezone(tenant_id)
        today = now_utc()
        start, end, _, _, _ = self._resolve_range(
            today, month, year, period, start_date, end_date, tz=salon_tz
        )
        ledgers = await self._load_ledgers(actor, start, end, salon_tz=salon_tz)
        return self._group_daily(ledgers, salon_tz=salon_tz)

    async def _lifetime_start(self) -> datetime:
        return datetime(2000, 1, 1, tzinfo=timezone.utc)

    async def _paid_incentive_total(self, actor: User) -> float:
        payrolls = await Payroll.find(
            {
                "tenant_id": self._resolve_tenant_id(actor),
                "employee_id": str(actor.id),
                "payment_status": "PAID",
                "is_deleted": False,
            }
        ).to_list()
        total = 0.0
        for payroll in payrolls:
            total += float(payroll.service_incentive or 0.0) + float(
                payroll.product_incentive or 0.0
            )
        return self._safe_round(total)

    async def _wallet_balance(
        self, actor: User, salon_tz: Optional[ZoneInfo] = None
    ) -> float:
        """Live unpaid incentive wallet: all-time earned incentives minus payroll payouts."""
        today = now_utc()
        lifetime_start = await self._lifetime_start()
        lifetime_end = today + timedelta(days=1)
        ledgers = await self._load_ledgers(
            actor, lifetime_start, lifetime_end, salon_tz=salon_tz
        )
        earned = self._safe_round(sum(entry.incentive_amount for entry in ledgers))
        paid_out = await self._paid_incentive_total(actor)
        return self._safe_round(max(earned - paid_out, 0.0))

    @staticmethod
    def _to_activity_item(row: _LineLedger) -> EarningsActivityItem:
        if row.earning_status == "CANCELLED":
            note = "Cancelled / voided"
        elif row.earning_status == "REFUNDED":
            note = "Fully refunded"
        elif row.earning_status == "PARTIALLY_REFUNDED":
            note = "Refund adjusted automatically"
        elif row.earning_status == "PENDING_PAYMENT":
            note = "Awaiting payment"
        elif row.earning_status == "PARTIALLY_PAID":
            note = "Proportional on partial payment"
        elif row.earning_status == "SETTLED":
            note = "Settled in payroll"
        elif row.earning_status == "NO_COMMISSION":
            note = "0% commission configured"
        else:
            note = "Earned from completed billing"

        return EarningsActivityItem(
            id=row.key,
            date=row.date,
            item_type=row.item_type,
            item_name=row.item_name,
            quantity=row.quantity,
            client_name=row.client_name,
            reference_label=row.invoice_number,
            invoice_id=row.invoice_id,
            appointment_id=row.appointment_id,
            gross_amount=round(row.gross_amount, 2),
            net_amount=round(row.net_amount, 2),
            commission_rate_pct=round(row.commission_rate_pct, 2),
            incentive_amount=round(row.incentive_amount, 2),
            refund_amount=round(row.refund_amount, 2),
            payment_status=row.payment_status,
            earning_status=row.earning_status,
            note=note,
        )

    async def list_recent_activity(
        self,
        actor: User,
        month: Optional[int] = None,
        year: Optional[int] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 12,
    ) -> List[EarningsActivityItem]:
        tenant_id = self._resolve_tenant_id(actor)
        salon_tz = await resolve_salon_timezone(tenant_id)
        today = now_utc()
        start, end, _, _, _ = self._resolve_range(
            today, month, year, period, start_date, end_date, tz=salon_tz
        )
        ledgers = await self._load_ledgers(actor, start, end, salon_tz=salon_tz)
        rows = sorted(ledgers, key=lambda item: item.date, reverse=True)[:limit]
        return [self._to_activity_item(row) for row in rows]

    async def list_transactions(
        self,
        actor: User,
        month: Optional[int] = None,
        year: Optional[int] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        item_type: Optional[str] = None,
        earning_status: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> EarningsTransactionsResponse:
        tenant_id = self._resolve_tenant_id(actor)
        salon_tz = await resolve_salon_timezone(tenant_id)
        today = now_utc()
        start, end, _, _, _ = self._resolve_range(
            today, month, year, period, start_date, end_date, tz=salon_tz
        )
        all_ledgers = await self._load_ledgers(
            actor, start, end, salon_tz=salon_tz, include_ineligible=True
        )
        today_start, today_end = self._day_range(today, salon_tz)
        if today_start >= start and today_end <= end:
            today_ledgers = [e for e in all_ledgers if e.is_eligible and today_start <= e.date < today_end]
        else:
            today_ledgers = await self._load_ledgers(actor, today_start, today_end, salon_tz=salon_tz)

        eligible_period = [e for e in all_ledgers if e.is_eligible]

        filtered = all_ledgers
        if item_type:
            norm_type = item_type.strip().upper()
            filtered = [e for e in filtered if e.item_type == norm_type]
        if earning_status:
            norm_status = earning_status.strip().upper()
            filtered = [e for e in filtered if e.earning_status == norm_status]

        filtered.sort(key=lambda item: item.date, reverse=True)
        total = len(filtered)
        pages = max(math.ceil(total / max(limit, 1)), 1)
        safe_page = min(max(page, 1), pages)
        start_idx = (safe_page - 1) * limit
        page_rows = [self._to_activity_item(r) for r in filtered[start_idx : start_idx + limit]]

        return EarningsTransactionsResponse(
            items=page_rows,
            total=total,
            page=safe_page,
            limit=limit,
            pages=pages,
            today_services_count=sum(e.quantity for e in today_ledgers if e.item_type == "SERVICE"),
            today_service_value=self._safe_round(
                sum(e.net_amount for e in today_ledgers if e.item_type == "SERVICE")
            ),
            today_earnings=self._safe_round(sum(e.incentive_amount for e in today_ledgers)),
            period_services_count=sum(e.quantity for e in eligible_period if e.item_type == "SERVICE"),
            period_service_value=self._safe_round(
                sum(e.net_amount for e in eligible_period if e.item_type == "SERVICE")
            ),
            period_earnings=self._safe_round(sum(e.incentive_amount for e in eligible_period)),
        )

    async def get_wallet(
        self,
        actor: User,
        month: Optional[int] = None,
        year: Optional[int] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> WalletOverview:
        tenant_id = self._resolve_tenant_id(actor)
        salon_tz = await resolve_salon_timezone(tenant_id)
        today = now_utc()
        start, end, _, _, _ = self._resolve_range(
            today, month, year, period, start_date, end_date, tz=salon_tz
        )
        period_ledgers = await self._load_ledgers(actor, start, end, salon_tz=salon_tz)

        # Lifetime earned for true wallet balance (auto-credit from all eligible bills).
        lifetime_start = await self._lifetime_start()
        lifetime_end = today + timedelta(days=1)
        lifetime_ledgers = await self._load_ledgers(
            actor, lifetime_start, lifetime_end, salon_tz=salon_tz
        )
        earned_lifetime = self._safe_round(
            sum(entry.incentive_amount for entry in lifetime_ledgers if entry.incentive_amount > 0)
        )

        payrolls = await Payroll.find(
            {
                "tenant_id": self._resolve_tenant_id(actor),
                "employee_id": str(actor.id),
                "payment_status": "PAID",
                "is_deleted": False,
            }
        ).sort("+year", "+month").to_list()

        paid_out_total = 0.0
        payout_txns: List[WalletTransaction] = []
        for payroll in payrolls:
            payout = float(payroll.service_incentive or 0.0) + float(
                payroll.product_incentive or 0.0
            )
            if payout <= 0:
                continue
            paid_out_total += payout
            payment_date = _ensure_utc(payroll.payment_date or payroll.generated_at) or now_utc()
            # Include payouts that fall in the selected period for the ledger view.
            if start <= payment_date < end:
                payout_txns.append(
                    WalletTransaction(
                        id=f"payroll:{payroll.id}",
                        date=payment_date,
                        transaction_type="PAYOUT",
                        category="INCENTIVE_PAYOUT",
                        amount=self._safe_round(-payout),
                        running_balance=0.0,
                        reference_id=str(payroll.id),
                        reference_label=f"Payroll {payroll.month:02d}/{payroll.year}",
                        note="Settled through salary payout",
                    )
                )
        paid_out_total = self._safe_round(paid_out_total)

        # Build period credit transactions (only real incentive credits).
        credit_txns: List[WalletTransaction] = []
        for entry in sorted(period_ledgers, key=lambda item: item.date):
            if entry.incentive_amount <= 0:
                continue
            credit_txns.append(
                WalletTransaction(
                    id=entry.key,
                    date=entry.date,
                    transaction_type="EARNED",
                    category="SERVICE_INCENTIVE"
                    if entry.item_type == "SERVICE"
                    else "PRODUCT_INCENTIVE",
                    amount=self._safe_round(entry.incentive_amount),
                    running_balance=0.0,
                    reference_id=entry.invoice_id,
                    reference_label=entry.invoice_number,
                    appointment_id=entry.appointment_id,
                    item_name=entry.item_name,
                    note=(
                        "Refund adjusted automatically"
                        if entry.refund_amount > 0
                        else "Auto-added to wallet from billing"
                    ),
                )
            )

        # Reconstruct running balance chronologically across lifetime for accuracy,
        # then attach period-visible rows with their lifetime running balance.
        chronological = sorted(
            [
                *(
                    ("EARNED", entry.date, entry.incentive_amount, entry.key)
                    for entry in lifetime_ledgers
                    if entry.incentive_amount > 0
                ),
                *(
                    (
                        "PAYOUT",
                        _ensure_utc(p.payment_date or p.generated_at) or now_utc(),
                        -(float(p.service_incentive or 0.0) + float(p.product_incentive or 0.0)),
                        f"payroll:{p.id}",
                    )
                    for p in payrolls
                    if (float(p.service_incentive or 0.0) + float(p.product_incentive or 0.0)) > 0
                ),
            ],
            key=lambda item: item[1],
        )
        running = 0.0
        balance_by_id: Dict[str, float] = {}
        for _, _, amount, key in chronological:
            running = self._safe_round(running + amount)
            balance_by_id[key] = max(running, 0.0)

        transactions = credit_txns + payout_txns
        for txn in transactions:
            txn.running_balance = self._safe_round(balance_by_id.get(txn.id, 0.0))
        transactions.sort(key=lambda item: item.date, reverse=True)

        period_earned = self._safe_round(
            sum(entry.incentive_amount for entry in period_ledgers if entry.incentive_amount > 0)
        )
        balance = self._safe_round(max(earned_lifetime - paid_out_total, 0.0))

        return WalletOverview(
            balance=balance,
            earned_total=period_earned,
            paid_out_total=self._safe_round(
                sum(abs(txn.amount) for txn in payout_txns)
            ),
            transactions=transactions,
        )

    async def list_salary_history(
        self, actor: User, page: int = 1, limit: int = 12
    ) -> SalaryHistoryResponse:
        query = {
            "tenant_id": self._resolve_tenant_id(actor),
            "employee_id": str(actor.id),
            "is_deleted": False,
        }
        total = await Payroll.find(query).count()
        skip = (page - 1) * limit
        payrolls = (
            await Payroll.find(query)
            .sort("-year", "-month")
            .skip(skip)
            .limit(limit)
            .to_list()
        )

        items: List[SalaryHistoryItem] = []
        for payroll in payrolls:
            total_earnings = float(
                payroll.base_salary
                + payroll.service_incentive
                + payroll.product_incentive
                + payroll.bonus
                - payroll.deduction
            )
            final_paid_amount = (
                float(payroll.final_paid_amount or payroll.final_salary or 0.0)
                if payroll.payment_status == "PAID"
                else 0.0
            )
            pending_amount = 0.0 if payroll.payment_status == "PAID" else total_earnings
            items.append(
                SalaryHistoryItem(
                    id=str(payroll.id),
                    month=payroll.month,
                    year=payroll.year,
                    salary_type=payroll.salary_type,
                    base_salary=self._safe_round(payroll.base_salary),
                    service_incentive=self._safe_round(payroll.service_incentive),
                    product_incentive=self._safe_round(payroll.product_incentive),
                    bonus=self._safe_round(payroll.bonus),
                    deduction=self._safe_round(payroll.deduction),
                    total_earnings=self._safe_round(total_earnings),
                    paid_amount=self._safe_round(final_paid_amount),
                    pending_amount=self._safe_round(pending_amount),
                    final_paid_amount=self._safe_round(final_paid_amount),
                    payment_status=payroll.payment_status,
                    payment_date=payroll.payment_date,
                    generated_at=payroll.generated_at,
                )
            )

        pages = max(1, (total + limit - 1) // limit) if total > 0 else 1
        return SalaryHistoryResponse(
            items=items,
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )

    async def get_salary_slip(self, actor: User, payroll_id: str) -> Dict[str, object]:
        payroll = await Payroll.find_one(
            {
                "_id": PydanticObjectId(payroll_id),
                "tenant_id": self._resolve_tenant_id(actor),
                "employee_id": str(actor.id),
                "is_deleted": False,
            }
        )
        if not payroll:
            raise ValueError("Salary slip not found")

        tenant = None
        if payroll.tenant_id:
            try:
                tenant = await Tenant.get(PydanticObjectId(payroll.tenant_id))
            except Exception:
                tenant = None

        salon_name = tenant.name if tenant else None
        salon_phone = None
        salon_email = None
        salon_address = None
        salon = None
        if payroll.salon_id:
            try:
                salon = await Salon.find_one(
                    {"_id": PydanticObjectId(payroll.salon_id), "is_deleted": False}
                )
            except Exception:
                salon = None
        if salon is None and payroll.tenant_id:
            salon = await Salon.find_one(
                {"tenant_id": payroll.tenant_id, "is_deleted": False}
            )
        if salon:
            salon_name = salon.name or salon_name
            salon_phone = salon.phone or None
            salon_email = salon.email
            salon_address = salon.address or None

        if not salon_phone or not salon_email or not salon_address:
            owner = None
            if payroll.tenant_id:
                owner = await User.find_one(
                    {
                        "tenant_id": payroll.tenant_id,
                        "role": "salon_owner",
                        "is_deleted": False,
                    }
                )
            if owner:
                if not salon_phone:
                    salon_phone = owner.salon_phone_number or owner.phone
                if not salon_email:
                    salon_email = owner.email
                if not salon_address and owner.address:
                    salon_address = owner.address
                if not salon_name:
                    salon_name = owner.salon_name

        employee_phone = None
        employee_code = None
        if payroll.employee_id:
            try:
                employee = await User.get(PydanticObjectId(payroll.employee_id))
                if employee:
                    employee_phone = employee.phone
                    employee_code = employee.employee_code
            except Exception:
                employee_phone = None
                employee_code = None

        return {
            "id": str(payroll.id),
            "employee_id": payroll.employee_id,
            "employee_name": payroll.employee_name,
            "employee_role": payroll.employee_role,
            "employee_phone": employee_phone,
            "employee_code": employee_code,
            "month": payroll.month,
            "year": payroll.year,
            "salary_type": payroll.salary_type,
            "base_salary": payroll.base_salary,
            "service_incentive_percent": payroll.service_incentive_percent,
            "product_incentive_percent": payroll.product_incentive_percent,
            "service_sales_total": payroll.service_sales_total,
            "product_sales_total": payroll.product_sales_total,
            "service_incentive": payroll.service_incentive,
            "product_incentive": payroll.product_incentive,
            "bonus": payroll.bonus,
            "deduction": payroll.deduction,
            "final_salary": payroll.final_salary,
            "final_paid_amount": payroll.final_paid_amount,
            "payment_status": payroll.payment_status,
            "payment_date": payroll.payment_date.isoformat() if payroll.payment_date else None,
            "generated_at": payroll.generated_at.isoformat() if payroll.generated_at else None,
            "salon_id": payroll.salon_id,
            "salon_name": salon_name,
            "salon_phone": salon_phone,
            "salon_email": salon_email,
            "salon_address": salon_address,
        }

    async def get_incentive_breakdown(
        self,
        actor: User,
        month: Optional[int] = None,
        year: Optional[int] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> IncentiveBreakdown:
        tenant_id = self._resolve_tenant_id(actor)
        salon_tz = await resolve_salon_timezone(tenant_id)
        today = now_utc()
        start, end, active_month, active_year, range_label = self._resolve_range(
            today, month, year, period, start_date, end_date, tz=salon_tz
        )
        ledgers = await self._load_ledgers(actor, start, end, salon_tz=salon_tz)

        service_map: Dict[str, BreakdownMetric] = {}
        product_map: Dict[str, BreakdownMetric] = {}
        service_total = 0.0
        product_total = 0.0

        for entry in ledgers:
            bucket = service_map if entry.item_type == "SERVICE" else product_map
            metric = bucket.setdefault(entry.item_name, BreakdownMetric(name=entry.item_name))
            metric.earnings += entry.net_amount
            metric.incentive += entry.incentive_amount
            metric.count += entry.quantity if entry.item_type == "SERVICE" else 1
            if entry.item_type == "SERVICE":
                service_total += entry.incentive_amount
            else:
                product_total += entry.incentive_amount

        top_services = sorted(
            service_map.values(), key=lambda item: (item.incentive, item.earnings), reverse=True
        )[:5]
        top_products = sorted(
            product_map.values(), key=lambda item: (item.incentive, item.earnings), reverse=True
        )[:5]
        for metric in top_services + top_products:
            metric.earnings = self._safe_round(metric.earnings)
            metric.incentive = self._safe_round(metric.incentive)

        best_earning_days = []
        for row in self._group_daily(ledgers, salon_tz=salon_tz)[:]:
            best_earning_days.append(
                BestEarningDay(
                    date=row.date,
                    total_earnings=row.total_earnings,
                    total_incentives=row.total_incentives,
                    service_earnings=row.service_earnings,
                    product_earnings=row.product_earnings,
                )
            )
        best_earning_days.sort(key=lambda item: (item.total_incentives, item.total_earnings), reverse=True)
        best_earning_days = best_earning_days[:5]

        monthly_growth: List[EarningsTrendPoint] = []
        for offset in range(5, -1, -1):
            growth_month, growth_year = self._shift_month(active_month, active_year, -offset)
            month_start, month_end = self._month_range(growth_month, growth_year, salon_tz)
            month_ledgers = await self._load_ledgers(
                actor, month_start, month_end, salon_tz=salon_tz
            )
            service_incentive = sum(
                row.incentive_amount for row in month_ledgers if row.item_type == "SERVICE"
            )
            product_incentive = sum(
                row.incentive_amount for row in month_ledgers if row.item_type == "PRODUCT"
            )
            total_incentive = service_incentive + product_incentive
            # Trend "earnings" = incentives earned (salary is separate / not in ledger).
            monthly_growth.append(
                EarningsTrendPoint(
                    label=f"{calendar.month_abbr[growth_month]} {str(growth_year)[-2:]}",
                    earnings=self._safe_round(total_incentive),
                    incentives=self._safe_round(total_incentive),
                    service_incentive=self._safe_round(service_incentive),
                    product_incentive=self._safe_round(product_incentive),
                )
            )

        return IncentiveBreakdown(
            month=active_month,
            year=active_year,
            range_label=range_label,
            service_incentive_total=self._safe_round(service_total),
            product_incentive_total=self._safe_round(product_total),
            top_services=top_services,
            top_products=top_products,
            best_earning_days=best_earning_days,
            monthly_growth=monthly_growth,
        )

    async def get_team_performance_summary(
        self,
        tenant_id: str,
        staff_users: List[User],
        branch_id: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Aggregate today and current-month performance (services, service value, earnings)
        across authorized staff members using the canonical IncentiveCalculationService.
        """
        from app.utils.user_name import user_display_name

        salon_tz = await resolve_salon_timezone(tenant_id)
        today = now or now_utc()
        today_local = today.astimezone(salon_tz)
        today_start, today_end = self._day_range(today, salon_tz)
        month_start, month_end = self._month_range(today_local.month, today_local.year, salon_tz)
        query_start = min(today_start, month_start)
        query_end = max(today_end, month_end)

        user_by_id: Dict[str, User] = {str(u.id): u for u in staff_users if getattr(u, "id", None)}
        lookup_to_user_id: Dict[str, str] = {uid: uid for uid in user_by_id}

        if user_by_id:
            try:
                linked_staff = await Staff.find(
                    {"user_id": {"$in": list(user_by_id.keys())}, "is_deleted": False}
                ).to_list()
                for s in linked_staff:
                    if getattr(s, "id", None) and getattr(s, "user_id", None) in user_by_id:
                        lookup_to_user_id[str(s.id)] = str(s.user_id)
            except Exception:
                pass

        locked_payroll_by_emp: Dict[str, Payroll] = {}
        if user_by_id:
            try:
                payrolls = await Payroll.find(
                    {
                        "tenant_id": tenant_id,
                        "employee_id": {"$in": list(user_by_id.keys())},
                        "month": today_local.month,
                        "year": today_local.year,
                        "is_deleted": False,
                        "is_locked": True,
                    }
                ).to_list()
                for pr in payrolls:
                    locked_payroll_by_emp[pr.employee_id] = pr
            except Exception:
                pass

        staff_configs: Dict[str, StaffIncentiveConfig] = {}
        effective_rates_by_user: Dict[str, Tuple[bool, float]] = {}
        for uid, u in user_by_id.items():
            pr = locked_payroll_by_emp.get(uid)
            if pr:
                svc_pct = float(pr.service_incentive_percent or 0.0)
                prod_pct = float(pr.product_incentive_percent or 0.0)
                cfg = StaffIncentiveConfig(
                    incentive_base=(svc_pct > 0 or prod_pct > 0),
                    service_incentive_percent=svc_pct,
                    product_incentive_percent=prod_pct,
                )
            else:
                cfg = StaffIncentiveConfig(
                    incentive_base=bool(u.incentive_base),
                    service_incentive_percent=float(u.service_incentive_percent or 0.0),
                    product_incentive_percent=float(u.product_incentive_percent or 0.0),
                )
            effective_rates_by_user[uid] = (cfg.incentive_base, cfg.service_incentive_percent)
            staff_configs[uid] = cfg

        for lookup_id, canonical_uid in lookup_to_user_id.items():
            if lookup_id not in staff_configs and canonical_uid in staff_configs:
                staff_configs[lookup_id] = staff_configs[canonical_uid]

        per_staff: Dict[str, Dict[str, Any]] = {
            uid: {
                "staff_id": uid,
                "staff_name": user_display_name(u),
                "role": u.role,
                "today_services_count": 0,
                "today_service_value": 0.0,
                "today_earnings": 0.0,
                "month_services_count": 0,
                "month_service_value": 0.0,
                "month_earnings": 0.0,
                "service_incentive_percent": self._safe_round(effective_rates_by_user[uid][1]),
                "incentive_base": effective_rates_by_user[uid][0],
            }
            for uid, u in user_by_id.items()
        }

        if lookup_to_user_id:
            inv_query: Dict[str, Any] = {
                "tenant_id": tenant_id,
                "is_deleted": False,
                "status": {"$nin": ["VOIDED", "DRAFT"]},
                "items.staff_id": {"$in": list(lookup_to_user_id.keys())},
                "$or": [
                    {"finalized_at": {"$gte": query_start, "$lt": query_end}},
                    {"finalized_at": None, "created_at": {"$gte": query_start, "$lt": query_end}},
                ],
            }
            if branch_id:
                if branch_id != tenant_id:
                    inv_query["salon_id"] = branch_id
                else:
                    inv_query["salon_id"] = {"$in": list({branch_id, tenant_id})}
            invoices = await Invoice.find(inv_query).to_list()
        else:
            invoices = []

        if invoices:
            payment_map = await self._payment_map([str(inv.id) for inv in invoices])
            appointment_map = await self._appointment_map(
                [inv.appointment_id for inv in invoices if inv.appointment_id]
            )
            for inv in invoices:
                raw_date = inv.finalized_at or inv.created_at
                ledger_date = _ensure_utc(raw_date)
                if not ledger_date or not (query_start <= ledger_date < query_end):
                    continue
                appt = appointment_map.get(inv.appointment_id or "")
                appt_status = (
                    "CANCELLED"
                    if appt and getattr(appt, "is_deleted", False)
                    else (appt.status if appt else None)
                )
                summary = IncentiveCalculationService.calculate_invoice_incentives(
                    invoice=inv,
                    staff_configs=staff_configs,
                    appointment_status=appt_status,
                    payments=payment_map.get(str(inv.id), []),
                )
                if not summary.is_eligible or summary.net_collection_ratio <= 0:
                    continue

                is_today = today_start <= ledger_date < today_end
                is_month = month_start <= ledger_date < month_end
                for line in summary.lines:
                    canonical_uid = lookup_to_user_id.get(line.staff_id or "")
                    if not canonical_uid or canonical_uid not in per_staff:
                        continue
                    bucket = per_staff[canonical_uid]
                    if is_month:
                        if line.item_type == "SERVICE":
                            bucket["month_services_count"] += line.quantity
                            bucket["month_service_value"] += line.net_collected_sales
                        bucket["month_earnings"] += line.incentive_amount
                    if is_today:
                        if line.item_type == "SERVICE":
                            bucket["today_services_count"] += line.quantity
                            bucket["today_service_value"] += line.net_collected_sales
                        bucket["today_earnings"] += line.incentive_amount

        breakdown = []
        today_services_total = 0
        today_value_total = 0.0
        today_earnings_total = 0.0
        month_services_total = 0
        month_value_total = 0.0
        month_earnings_total = 0.0

        for item in per_staff.values():
            item["today_service_value"] = self._safe_round(item["today_service_value"])
            item["today_earnings"] = self._safe_round(item["today_earnings"])
            item["month_service_value"] = self._safe_round(item["month_service_value"])
            item["month_earnings"] = self._safe_round(item["month_earnings"])

            today_services_total += item["today_services_count"]
            today_value_total += item["today_service_value"]
            today_earnings_total += item["today_earnings"]
            month_services_total += item["month_services_count"]
            month_value_total += item["month_service_value"]
            month_earnings_total += item["month_earnings"]
            breakdown.append(item)

        breakdown.sort(
            key=lambda r: (r["month_service_value"], r["today_service_value"], r["staff_name"].lower()),
            reverse=True,
        )

        return {
            "today_services_count": today_services_total,
            "today_service_value": self._safe_round(today_value_total),
            "today_staff_earnings": self._safe_round(today_earnings_total),
            "month_services_count": month_services_total,
            "month_service_value": self._safe_round(month_value_total),
            "month_staff_earnings": self._safe_round(month_earnings_total),
            "timezone": getattr(salon_tz, "key", "Asia/Kolkata"),
            "staff_breakdown": breakdown,
        }
