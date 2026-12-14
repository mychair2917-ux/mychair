from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from beanie import PydanticObjectId
from beanie.exceptions import CollectionWasNotInitialized
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from app.auth.module_permission_registry import (
    BILLING_BILLS,
    can_access_permission,
)
from app.auth.permissions import has_permission
from app.auth.rbac_config import (
    ROLE_EMPLOYEE,
    ROLE_SALON_ADMIN,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
    Module,
    employee_list_roles_visible,
    normalize_role,
)
from app.constants.leave_options import LEAVE_STATUS_PENDING
from app.core import tenant_context
from app.core.exceptions import PermissionDeniedException, ResourceNotFoundException, SalonERPException
from app.models.appointment import Appointment
from app.models.billing import Invoice, Payment
from app.models.customer import Customer
from app.models.inventory import ProductInventory
from app.models.leave_request import LeaveRequest
from app.models.notification import Notification
from app.models.notification_communication import BusinessAlert, SubscriptionNotification
from app.models.salon import Salon
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.dashboard import (
    AttendanceSnapshot,
    DashboardAlert,
    DashboardAppointmentItem,
    DashboardDateRevenueResponse,
    DashboardKpi,
    DashboardOperation,
    DashboardPaymentSummary,
    DashboardQuickAction,
    DashboardResponse,
    DashboardRoleView,
    DashboardServiceEarningItem,
    PerformanceItem,
    PersonalEarningsOverview,
    StaffAttendanceStatus,
    StaffPerformanceMetrics,
    StaffPerformanceSummaryItem,
    TeamPerformanceOverview,
    TrendPoint,
)
from app.services.attendance import AttendanceService
from app.services.incentive import IncentiveCalculationService, InvoiceIncentiveSummary
from app.services.inventory import InventoryService
from app.services.my_earnings import MyEarningsService
from app.services.payment_summary import (
    compute_salon_payment_summary,
    invoice_has_additive_tax,
    resolve_salon_timezone,
)
from app.services.subscription_service import SubscriptionService
from app.utils.timezone import KOLKATA_TZ, now_utc

PAID_STATUSES = {"PAID", "PARTIALLY_PAID"}
ACTIVE_APPOINTMENT_STATUSES = {
    "BOOKED",
    "CONFIRMED",
    "CHECKED_IN",
    "IN_PROGRESS",
}
COMPLETED_APPOINTMENT_STATUSES = {"COMPLETED"}
STAFF_ROLES = {ROLE_SALON_MANAGER, ROLE_EMPLOYEE}


class DashboardService:
    def __init__(self) -> None:
        self._attendance_service = AttendanceService()
        self._inventory_service = InventoryService()
        self._earnings_service = MyEarningsService()
        self._subscription_service = SubscriptionService()

    @staticmethod
    def _resolve_role_view(role: str) -> DashboardRoleView:
        normalized = normalize_role(role) or role
        if normalized == ROLE_SUPER_ADMIN:
            return "super_admin"
        if normalized in {ROLE_SALON_OWNER, ROLE_SALON_ADMIN}:
            return "admin"
        if normalized == ROLE_SALON_MANAGER:
            return "manager"
        return "staff"

    @staticmethod
    def _day_range(day: datetime, tz: ZoneInfo = timezone.utc) -> Tuple[datetime, datetime]:
        local = day.astimezone(tz)
        local_start = datetime(local.year, local.month, local.day, 0, 0, 0, tzinfo=tz)
        local_end = local_start + timedelta(days=1)
        return local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)

    @staticmethod
    def _month_range(month: int, year: int, tz: ZoneInfo = timezone.utc) -> Tuple[datetime, datetime]:
        local_start = datetime(year, month, 1, 0, 0, 0, tzinfo=tz)
        if month == 12:
            local_end = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=tz)
        else:
            local_end = datetime(year, month + 1, 1, 0, 0, 0, tzinfo=tz)
        return local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)

    @staticmethod
    def _format_currency(amount: float) -> str:
        return f"{round(amount, 2):,.2f}"

    @staticmethod
    def _invoice_net_revenue(inv: Invoice) -> float:
        additive_tax = (
            float(getattr(inv, "tax_amount", 0.0) or 0.0)
            if invoice_has_additive_tax(inv)
            else 0.0
        )
        return max(
            float(getattr(inv, "total_amount", 0.0) or 0.0)
            - float(getattr(inv, "tip_amount", 0.0) or 0.0)
            - additive_tax,
            0.0,
        )

    @staticmethod
    def _invoice_ledger_dt(inv: Invoice) -> Optional[datetime]:
        return getattr(inv, "finalized_at", None) or getattr(inv, "created_at", None)

    async def _build_invoice_revenue_context(
        self, invoices: List[Invoice]
    ) -> Tuple[List[Invoice], Dict[str, float], Dict[str, InvoiceIncentiveSummary]]:
        """
        Reconcile dashboard invoices against live Appointments and Payment/Refund ledgers
        so Dashboard totals, trends, and top breakdowns match SalonEarningsService.
        """
        if not invoices:
            return [], {}, {}

        inv_ids = [str(getattr(inv, "id", "")) for inv in invoices if getattr(inv, "id", None)]
        appt_oids: List[PydanticObjectId] = []
        seen_appt_ids = set()
        for inv in invoices:
            raw_aid = getattr(inv, "appointment_id", None)
            if not raw_aid or raw_aid in seen_appt_ids:
                continue
            try:
                appt_oids.append(PydanticObjectId(str(raw_aid)))
                seen_appt_ids.add(raw_aid)
            except Exception:
                continue

        appointment_map: Dict[str, Appointment] = {}
        if appt_oids:
            try:
                # Include soft-deleted appointments so orphan invoices can be excluded.
                appts = await Appointment.find({"_id": {"$in": appt_oids}}).to_list()
                appointment_map = {str(a.id): a for a in appts if getattr(a, "id", None)}
            except (CollectionWasNotInitialized, Exception):
                appointment_map = {}

        payment_map: Dict[str, List[Payment]] = {}
        if inv_ids:
            try:
                payments = await Payment.find(
                    {"invoice_id": {"$in": inv_ids}, "is_deleted": False}
                ).to_list()
                for pmt in payments:
                    pid = str(getattr(pmt, "invoice_id", "") or "")
                    if pid:
                        payment_map.setdefault(pid, []).append(pmt)
            except (CollectionWasNotInitialized, Exception):
                payment_map = {}

        active_invoices: List[Invoice] = []
        net_revenue_by_id: Dict[str, float] = {}
        summaries_by_id: Dict[str, InvoiceIncentiveSummary] = {}

        for inv in invoices:
            inv_status = (getattr(inv, "status", "") or "").upper()
            if inv_status in {"VOIDED", "DRAFT"}:
                continue
            appt_id = getattr(inv, "appointment_id", None)
            appt = appointment_map.get(str(appt_id)) if appt_id else None
            if appt is not None and (
                getattr(appt, "is_deleted", False)
                or (getattr(appt, "status", "") or "").upper() == "CANCELLED"
            ):
                continue

            active_invoices.append(inv)
            inv_key = str(getattr(inv, "id", None) or id(inv))
            inv_payments = payment_map.get(str(getattr(inv, "id", "")), [])
            summary = IncentiveCalculationService.calculate_invoice_incentives(
                invoice=inv,
                staff_configs={},
                appointment_status=appt.status if appt else None,
                payments=inv_payments,
            )
            summaries_by_id[inv_key] = summary
            if not summary.is_eligible or summary.net_collection_ratio <= 0:
                net_revenue_by_id[inv_key] = 0.0
            elif summary.lines:
                net_revenue_by_id[inv_key] = round(
                    sum(line.net_collected_sales for line in summary.lines), 2
                )
            else:
                net_revenue_by_id[inv_key] = round(
                    self._invoice_net_revenue(inv) * summary.net_collection_ratio, 2
                )

        return active_invoices, net_revenue_by_id, summaries_by_id

    @staticmethod
    def _format_time(dt: datetime) -> str:
        aware = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        return aware.astimezone(timezone.utc).strftime("%I:%M %p").lstrip("0")

    def _can_access_module(
        self, role: str, module: Module, merged_permissions: Dict[str, bool]
    ) -> bool:
        return can_access_permission(role, module.value, merged_permissions)

    def _can_view_billing(
        self, role: str, merged_permissions: Dict[str, bool]
    ) -> bool:
        normalized = normalize_role(role) or role
        if self._can_access_module(normalized, Module.BILLING_FINANCE, merged_permissions):
            return True
        return has_permission(normalized, "billing.view")

    def _can_view_payment_summary(
        self, role: str, merged_permissions: Dict[str, bool]
    ) -> bool:
        """
        Payment collection summaries are exposed only to authorized Manager,
        Salon Owner, and Salon Admin roles — never to employees.
        """
        normalized = normalize_role(role) or role
        if normalized not in {ROLE_SALON_OWNER, ROLE_SALON_ADMIN, ROLE_SALON_MANAGER}:
            return False
        if not self._can_view_billing(normalized, merged_permissions):
            return False
        if normalized == ROLE_SALON_MANAGER and merged_permissions:
            billing_keys = (
                Module.APPOINTMENTS.value,
                Module.BILLING_FINANCE.value,
                BILLING_BILLS,
            )
            present = [k for k in billing_keys if k in merged_permissions]
            if present and not any(bool(merged_permissions.get(k)) for k in present):
                return False
        return True

    async def _compute_payment_summary(
        self, tenant_id: str, salon_id: Optional[str] = None
    ) -> DashboardPaymentSummary:
        return await compute_salon_payment_summary(tenant_id, salon_id=salon_id)

    def _can_view_inventory(
        self, role: str, merged_permissions: Dict[str, bool]
    ) -> bool:
        normalized = normalize_role(role) or role
        if self._can_access_module(normalized, Module.PRODUCTS_INVENTORY, merged_permissions):
            return True
        return has_permission(normalized, "inventory.view")

    def _can_view_attendance(
        self, role: str, merged_permissions: Dict[str, bool]
    ) -> bool:
        normalized = normalize_role(role) or role
        if self._can_access_module(normalized, Module.ATTENDANCE, merged_permissions):
            return True
        return has_permission(normalized, "attendance.view")

    def _can_view_analytics(
        self, role: str, merged_permissions: Dict[str, bool]
    ) -> bool:
        normalized = normalize_role(role) or role
        if self._can_access_module(normalized, Module.CUSTOMER_ANALYTICS, merged_permissions):
            return True
        return has_permission(normalized, "analytics.view")

    def _can_approve_leave(
        self, role: str, merged_permissions: Dict[str, bool]
    ) -> bool:
        normalized = normalize_role(role) or role
        if normalized not in {ROLE_SUPER_ADMIN, ROLE_SALON_OWNER}:
            return False
        return has_permission(normalized, "leave.approve") or self._can_access_module(
            normalized, Module.LEAVE, merged_permissions
        )

    def _can_view_personal_earnings(
        self, role: str, merged_permissions: Dict[str, bool]
    ) -> bool:
        normalized = normalize_role(role) or role
        if merged_permissions and Module.MY_EARNINGS.value in merged_permissions:
            return bool(merged_permissions[Module.MY_EARNINGS.value])
        return can_access_permission(normalized, Module.MY_EARNINGS.value, None)

    def _can_view_team_performance(
        self, role: str, merged_permissions: Dict[str, bool]
    ) -> bool:
        normalized = normalize_role(role) or role
        if normalized == ROLE_EMPLOYEE:
            return False
        if normalized in {ROLE_SUPER_ADMIN, ROLE_SALON_OWNER, ROLE_SALON_ADMIN}:
            return True
        if normalized == ROLE_SALON_MANAGER:
            if merged_permissions and Module.EMPLOYEES.value in merged_permissions:
                return bool(merged_permissions[Module.EMPLOYEES.value])
            return can_access_permission(normalized, Module.EMPLOYEES.value, None) or has_permission(
                normalized, "staff.manage"
            )
        return False

    def _can_view_historical_revenue(
        self, role: str, merged_permissions: Optional[Dict[str, bool]] = None
    ) -> bool:
        """
        Date-wise historical revenue selection is restricted to Super Admin and Salon Owner
        (respecting explicit billing_finance permission overrides if present).
        """
        normalized = normalize_role(role) or role
        if normalized == ROLE_SUPER_ADMIN:
            return True
        if normalized == ROLE_SALON_OWNER:
            if merged_permissions and Module.BILLING_FINANCE.value in merged_permissions:
                return bool(merged_permissions[Module.BILLING_FINANCE.value])
            return True
        return False

    def _resolve_target_revenue_date(
        self, date_str: Optional[str], tz: ZoneInfo
    ) -> Tuple[date, date, datetime, datetime]:
        """
        Parse and validate an optional YYYY-MM-DD date in the configured timezone.
        Rejects malformed or future dates and returns UTC day boundaries [start, end).
        """
        today_local_date = now_utc().astimezone(tz).date()
        cleaned = (date_str or "").strip() if isinstance(date_str, str) else ""
        if not cleaned:
            target_date = today_local_date
        else:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
                raise SalonERPException(
                    status_code=400,
                    detail="Invalid date format. Expected YYYY-MM-DD.",
                )
            try:
                target_date = date.fromisoformat(cleaned)
            except ValueError as exc:
                raise SalonERPException(
                    status_code=400,
                    detail="Invalid calendar date.",
                ) from exc
            if target_date > today_local_date:
                raise SalonERPException(
                    status_code=400,
                    detail="Future dates are not allowed.",
                )

        local_start = datetime(
            target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=tz
        )
        local_end = local_start + timedelta(days=1)
        return (
            target_date,
            today_local_date,
            local_start.astimezone(timezone.utc),
            local_end.astimezone(timezone.utc),
        )

    async def _assert_same_tenant_or_raise(
        self, tenant_id: str, salon_id: Optional[str]
    ) -> None:
        """Prevent non-super-admin users from targeting another salon/tenant via salonId."""
        requested = (salon_id or "").strip() if isinstance(salon_id, str) else ""
        if not requested or requested == tenant_id:
            return
        try:
            oid = PydanticObjectId(requested)
        except Exception:
            return
        salon_doc = await Salon.find_one({"_id": oid, "is_deleted": False})
        if salon_doc is not None:
            doc_tenant = str(getattr(salon_doc, "tenant_id", "") or "").strip()
            if doc_tenant and doc_tenant != tenant_id:
                raise PermissionDeniedException(detail="Cross-salon access is not allowed")
            return
        tenant_doc = await Tenant.find_one({"_id": oid, "is_deleted": False})
        if tenant_doc is not None and str(tenant_doc.id) != tenant_id:
            raise PermissionDeniedException(detail="Cross-salon access is not allowed")

    def _sum_net_revenue_in_window(
        self,
        invoices: List[Invoice],
        net_rev_map: Dict[str, float],
        window_start_utc: datetime,
        window_end_utc: datetime,
    ) -> float:
        return round(
            sum(
                net_rev_map.get(str(getattr(inv, "id", None) or id(inv)), 0.0)
                for inv in invoices
                if self._invoice_ledger_dt(inv)
                and window_start_utc <= self._ensure_utc(self._invoice_ledger_dt(inv)) < window_end_utc
            ),
            2,
        )

    async def _calculate_revenue_for_day(
        self,
        day_start_utc: datetime,
        day_end_utc: datetime,
        *,
        tenant_id: Optional[str] = None,
        branch_scope: Optional[str] = None,
        scoped_salon: Optional[str] = None,
        preloaded_invoices: Optional[List[Invoice]] = None,
        preloaded_net_rev_map: Optional[Dict[str, float]] = None,
    ) -> float:
        """
        Calculate collected net revenue for a single UTC day window using the canonical
        invoice + payment + cancellation/refund reconciliation pipeline.
        """
        if preloaded_invoices is not None and preloaded_net_rev_map is not None:
            return self._sum_net_revenue_in_window(
                preloaded_invoices, preloaded_net_rev_map, day_start_utc, day_end_utc
            )

        date_or = {
            "$or": [
                {"finalized_at": {"$gte": day_start_utc, "$lt": day_end_utc}},
                {"finalized_at": None, "created_at": {"$gte": day_start_utc, "$lt": day_end_utc}},
            ]
        }
        invoice_query: Dict[str, Any] = {
            "is_deleted": False,
            "status": {"$nin": ["VOIDED", "DRAFT"]},
        }
        if scoped_salon:
            invoice_query["$and"] = [
                date_or,
                {"$or": [{"tenant_id": scoped_salon}, {"salon_id": scoped_salon}]},
            ]
        else:
            invoice_query.update(date_or)
        if tenant_id:
            invoice_query["tenant_id"] = tenant_id
        if branch_scope:
            invoice_query["salon_id"] = branch_scope

        raw_invoices = await Invoice.find(invoice_query).to_list()
        active_invoices, net_rev_map, _ = await self._build_invoice_revenue_context(raw_invoices)
        return self._sum_net_revenue_in_window(
            active_invoices, net_rev_map, day_start_utc, day_end_utc
        )

    async def _build_personal_earnings_overview(
        self, user: User
    ) -> Tuple[Any, PersonalEarningsOverview]:
        earnings = await self._earnings_service.get_summary(user)
        recent_items = await self._earnings_service.list_recent_activity(user, limit=10)
        overview = PersonalEarningsOverview(
            today_services_count=earnings.today_services_count,
            today_service_value=earnings.today_service_value,
            today_product_value=earnings.today_product_value,
            today_earnings=earnings.today_earnings,
            today_service_earnings=earnings.today_service_earnings,
            today_product_earnings=earnings.product_incentive_today,
            month_services_count=earnings.month_services_count,
            month_service_value=earnings.month_service_value,
            month_product_value=earnings.month_product_value,
            month_earnings=earnings.month_earnings_to_date,
            month_service_earnings=earnings.month_service_earnings,
            month_product_earnings=earnings.total_product_incentive,
            service_incentive_percent=earnings.service_incentive_percent,
            product_incentive_percent=earnings.product_incentive_percent,
            incentive_base=earnings.incentive_base,
            timezone=earnings.timezone,
            recent_services=[
                DashboardServiceEarningItem(
                    id=item.id,
                    date=item.date.isoformat(),
                    service_name=item.item_name,
                    item_type=item.item_type,
                    client_name=item.client_name,
                    appointment_id=item.appointment_id,
                    invoice_id=item.invoice_id,
                    invoice_number=item.reference_label,
                    service_value=item.net_amount,
                    commission_rate_pct=item.commission_rate_pct,
                    commission_earned=item.incentive_amount,
                    earning_status=item.earning_status,
                )
                for item in recent_items
            ],
        )
        return earnings, overview

    async def _build_team_performance_overview(
        self,
        user: User,
        tenant_id: str,
        merged_permissions: Dict[str, bool],
        branch_scope: Optional[str] = None,
    ) -> Optional[TeamPerformanceOverview]:
        if not self._can_view_team_performance(user.role, merged_permissions):
            return None
        visible_roles = employee_list_roles_visible(user.role)
        if not visible_roles:
            return None

        effective_branch = branch_scope or (str(getattr(user, "branch_id", "") or "").strip() or None)
        staff_query: Dict[str, Any] = {
            "tenant_id": tenant_id,
            "is_deleted": False,
            "is_active": True,
            "role": {"$in": list(visible_roles)},
        }
        if effective_branch and effective_branch != tenant_id:
            staff_query["branch_id"] = effective_branch
        elif effective_branch:
            staff_query["$or"] = [
                {"branch_id": effective_branch},
                {"branch_id": None},
                {"branch_id": ""},
            ]
        staff_users = await User.find(staff_query).to_list()
        summary = await self._earnings_service.get_team_performance_summary(
            tenant_id=tenant_id,
            staff_users=staff_users,
            branch_id=effective_branch,
        )
        can_inspect = self._can_view_personal_earnings(user.role, merged_permissions)
        return TeamPerformanceOverview(
            today_services_count=summary["today_services_count"],
            today_service_value=summary["today_service_value"],
            today_staff_earnings=summary["today_staff_earnings"],
            month_services_count=summary["month_services_count"],
            month_service_value=summary["month_service_value"],
            month_staff_earnings=summary["month_staff_earnings"],
            can_inspect_staff=can_inspect,
            timezone=summary["timezone"],
            staff_breakdown=[
                StaffPerformanceSummaryItem(**row) for row in summary["staff_breakdown"]
            ],
        )

    async def _count_pending_leave_requests(
        self,
        tenant_id: Optional[str] = None,
        salon_id: Optional[str] = None,
    ) -> int:
        query: Dict[str, Any] = {
            "is_deleted": False,
            "status": LEAVE_STATUS_PENDING,
        }
        if tenant_id:
            query["tenant_id"] = tenant_id
        if salon_id and salon_id != tenant_id:
            query["salon_id"] = salon_id
        return await LeaveRequest.find(query).count()

    def _resolve_tenant_scope(
        self, user: User, salon_id: Optional[str]
    ) -> Optional[str]:
        normalized = normalize_role(user.role) or user.role
        if normalized == ROLE_SUPER_ADMIN:
            return (salon_id or tenant_context.get_tenant_id() or "").strip() or None
        return str(user.tenant_id or "").strip() or None

    def _require_tenant_scope(self, user: User, salon_id: Optional[str]) -> str:
        tenant_id = self._resolve_tenant_scope(user, salon_id)
        if not tenant_id or tenant_id == "system":
            raise ResourceNotFoundException(
                "Salon context is required. Select a salon to load dashboard data."
            )
        return tenant_id

    def _resolve_branch_scope(
        self, user: User, tenant_id: str, salon_id: Optional[str] = None
    ) -> Optional[str]:
        """
        Resolve strict branch-level scope (distinct from org tenant_id).
        Users assigned a branch_id are locked to their branch; org owners/admins
        without a branch_id may optionally filter by a specific branch salon_id.
        """
        user_branch = str(getattr(user, "branch_id", "") or "").strip()
        if user_branch:
            return user_branch if user_branch != tenant_id else None
        requested = str(salon_id or "").strip()
        if requested and requested != tenant_id:
            return requested
        return None

    async def get_dashboard(
        self,
        user: User,
        salon_id: Optional[str],
        merged_permissions: Dict[str, bool],
        revenue_date: Optional[str] = None,
    ) -> DashboardResponse:
        cleaned_rev_date = (
            revenue_date.strip() if isinstance(revenue_date, str) and revenue_date.strip() else None
        )
        if cleaned_rev_date and not self._can_view_historical_revenue(user.role, merged_permissions):
            raise PermissionDeniedException(
                detail="You do not have permission to view historical revenue"
            )
        role_view = self._resolve_role_view(user.role)
        if role_view == "super_admin":
            dashboard = await self._build_super_admin_dashboard(
                user, merged_permissions, salon_id=salon_id, revenue_date=cleaned_rev_date
            )
            dashboard.kpis.extend(await self._notification_kpis(user, salon_id, role_view))
            return dashboard
        if role_view == "admin":
            tenant_id = self._require_tenant_scope(user, salon_id)
            if cleaned_rev_date:
                await self._assert_same_tenant_or_raise(tenant_id, salon_id)
            dashboard = await self._build_admin_dashboard(
                user, tenant_id, merged_permissions, salon_id=salon_id, revenue_date=cleaned_rev_date
            )
            dashboard.kpis.extend(await self._notification_kpis(user, tenant_id, role_view))
            return dashboard
        if role_view == "manager":
            tenant_id = self._require_tenant_scope(user, salon_id)
            dashboard = await self._build_manager_dashboard(
                user, tenant_id, merged_permissions, salon_id=salon_id
            )
            dashboard.kpis.extend(await self._notification_kpis(user, tenant_id, role_view))
            return dashboard
        tenant_id = self._require_tenant_scope(user, salon_id)
        dashboard = await self._build_staff_dashboard(user, tenant_id, merged_permissions)
        dashboard.kpis.extend(await self._notification_kpis(user, tenant_id, role_view))
        return dashboard

    async def get_date_revenue(
        self,
        user: User,
        date_str: Optional[str] = None,
        salon_id: Optional[str] = None,
        merged_permissions: Optional[Dict[str, bool]] = None,
    ) -> DashboardDateRevenueResponse:
        if not self._can_view_historical_revenue(user.role, merged_permissions):
            raise PermissionDeniedException(
                detail="You do not have permission to view historical revenue"
            )

        normalized = normalize_role(user.role) or user.role
        if normalized == ROLE_SUPER_ADMIN:
            scoped_salon = (
                salon_id.strip()
                if isinstance(salon_id, str) and salon_id.strip() and salon_id.strip() != "system"
                else None
            )
            tz = await resolve_salon_timezone(scoped_salon) if scoped_salon else KOLKATA_TZ
            target_date, today_local_date, day_start_utc, day_end_utc = (
                self._resolve_target_revenue_date(date_str, tz)
            )
            revenue = await self._calculate_revenue_for_day(
                day_start_utc,
                day_end_utc,
                scoped_salon=scoped_salon,
            )
            is_today = target_date == today_local_date
            label = "Today's Revenue (All Salons)" if is_today else "Revenue (All Salons)"
            scope = "salon" if scoped_salon else "all_salons"
        else:
            tenant_id = self._require_tenant_scope(user, salon_id)
            await self._assert_same_tenant_or_raise(tenant_id, salon_id)
            branch_scope = self._resolve_branch_scope(user, tenant_id, salon_id)
            tz = await resolve_salon_timezone(branch_scope or tenant_id)
            target_date, today_local_date, day_start_utc, day_end_utc = (
                self._resolve_target_revenue_date(date_str, tz)
            )
            revenue = await self._calculate_revenue_for_day(
                day_start_utc,
                day_end_utc,
                tenant_id=tenant_id,
                branch_scope=branch_scope,
            )
            is_today = target_date == today_local_date
            label = "Today's Revenue" if is_today else "Revenue"
            scope = "salon"

        return DashboardDateRevenueResponse(
            date=target_date.isoformat(),
            today_date=today_local_date.isoformat(),
            is_today=is_today,
            revenue=revenue,
            formatted_revenue=self._format_currency(revenue),
            label=label,
            currency="INR",
            timezone=getattr(tz, "key", "Asia/Kolkata"),
            scope=scope,
        )

    async def _notification_kpis(
        self,
        user: User,
        tenant_id: Optional[str],
        role_view: DashboardRoleView,
    ) -> List[DashboardKpi]:
        query: Dict[str, Any] = {"is_deleted": False, "is_read": False}
        if role_view == "staff":
            query["recipient_id"] = str(user.id)
        elif tenant_id and tenant_id != "system":
            query["tenant_id"] = tenant_id
        unread = await Notification.find(query).count()
        kpis = [
            DashboardKpi(
                key="unread_notifications",
                label="Unread Notifications" if role_view != "staff" else "Personal Notifications",
                value=str(unread),
                tone="amber",
            )
        ]
        if role_view in ("super_admin", "admin", "manager"):
            alert_query: Dict[str, Any] = {"is_deleted": False, "status": "OPEN"}
            if tenant_id and tenant_id != "system":
                alert_query["tenant_id"] = tenant_id
            kpis.append(
                DashboardKpi(
                    key="business_alerts",
                    label="Business Alerts",
                    value=str(await BusinessAlert.find(alert_query).count()),
                    tone="purple",
                )
            )
        if role_view in ("super_admin", "admin"):
            subscription_query: Dict[str, Any] = {"is_deleted": False, "status": "OPEN"}
            if tenant_id and tenant_id != "system":
                subscription_query["tenant_id"] = tenant_id
            kpis.append(
                DashboardKpi(
                    key="subscription_alerts",
                    label="Subscription Alerts",
                    value=str(await SubscriptionNotification.find(subscription_query).count()),
                    tone="gold",
                )
            )
        return kpis

    async def _build_super_admin_dashboard(
        self,
        user: User,
        merged_permissions: Dict[str, bool],
        salon_id: Optional[str] = None,
        revenue_date: Optional[str] = None,
    ) -> DashboardResponse:
        today = now_utc()
        scoped_salon = (
            salon_id.strip()
            if isinstance(salon_id, str) and salon_id.strip() and salon_id.strip() != "system"
            else None
        )
        platform_tz = await resolve_salon_timezone(scoped_salon) if scoped_salon else KOLKATA_TZ
        today_local = today.astimezone(platform_tz)
        today_local_date = today_local.date()
        today_start, today_end = self._day_range(today, platform_tz)
        month_start, month_end = self._month_range(today_local.month, today_local.year, platform_tz)
        if revenue_date:
            target_rev_date, today_local_date, rev_start, rev_end = (
                self._resolve_target_revenue_date(revenue_date, platform_tz)
            )
        else:
            target_rev_date = today_local_date
            rev_start, rev_end = today_start, today_end
        is_today_revenue = target_rev_date == today_local_date

        tenant_query: Dict[str, Any] = {"is_deleted": False}
        user_query: Dict[str, Any] = {"is_deleted": False}
        if scoped_salon:
            try:
                tenant_query["_id"] = PydanticObjectId(scoped_salon)
            except Exception:
                tenant_query["_id"] = scoped_salon
            user_query["tenant_id"] = scoped_salon

        tenants = await Tenant.find(tenant_query).to_list()
        total_salons = len(tenants)
        active_salons = sum(1 for tenant in tenants if tenant.is_active)

        users = await User.find(user_query).to_list()
        total_users = len(users)
        total_staff = sum(
            1 for entry in users if normalize_role(entry.role) in STAFF_ROLES
        )

        min_invoice_date = min(month_start, today_start - timedelta(days=6))
        max_invoice_date = max(month_end, today_end)
        date_or = {
            "$or": [
                {"finalized_at": {"$gte": min_invoice_date, "$lt": max_invoice_date}},
                {"finalized_at": None, "created_at": {"$gte": min_invoice_date, "$lt": max_invoice_date}},
            ]
        }
        invoice_query: Dict[str, Any] = {
            "is_deleted": False,
            "status": {"$nin": ["VOIDED", "DRAFT"]},
        }
        if scoped_salon:
            invoice_query["$and"] = [
                date_or,
                {"$or": [{"tenant_id": scoped_salon}, {"salon_id": scoped_salon}]},
            ]
        else:
            invoice_query.update(date_or)
        raw_invoices = await Invoice.find(invoice_query).to_list()
        all_invoices, net_rev_map, summaries_map = await self._build_invoice_revenue_context(raw_invoices)

        if rev_start >= min_invoice_date and rev_end <= max_invoice_date:
            today_revenue = await self._calculate_revenue_for_day(
                rev_start,
                rev_end,
                preloaded_invoices=all_invoices,
                preloaded_net_rev_map=net_rev_map,
            )
        else:
            today_revenue = await self._calculate_revenue_for_day(
                rev_start,
                rev_end,
                scoped_salon=scoped_salon,
            )
        monthly_revenue = round(
            sum(
                net_rev_map.get(str(getattr(inv, "id", None) or id(inv)), 0.0)
                for inv in all_invoices
                if self._invoice_ledger_dt(inv)
                and month_start <= self._ensure_utc(self._invoice_ledger_dt(inv)) < month_end
            ),
            2,
        )

        appt_query: Dict[str, Any] = {
            "is_deleted": False,
            "start_datetime": {"$gte": today_start, "$lt": today_end},
        }
        if scoped_salon:
            appt_query["tenant_id"] = scoped_salon
        appointments_today = await Appointment.find(appt_query).to_list()
        active_appointments = sum(
            1
            for apt in appointments_today
            if apt.status in ACTIVE_APPOINTMENT_STATUSES
        )

        inventory_alerts = await self._count_low_stock_items(tenant_id=scoped_salon)

        pending_leave_count = 0
        if self._can_approve_leave(user.role, merged_permissions):
            scope_tenant = (
                salon_id
                or tenant_context.get_tenant_id()
                or None
            )
            pending_leave_count = await self._count_pending_leave_requests(
                scope_tenant if scope_tenant and scope_tenant != "system" else None
            )

        sub_stats = await self._subscription_service.get_dashboard_stats()
        pending_renewals = sub_stats.get("upcoming_expirations", 0)
        expiring_plans = sub_stats.get("total_expired", 0)
        failed_payments = sub_stats.get("total_suspended", 0)

        kpis = [
            DashboardKpi(
                key="total_salons",
                label="Total Salons",
                value=str(total_salons),
                tone="blue",
            ),
            DashboardKpi(
                key="active_salons",
                label="Active Salons",
                value=str(active_salons),
                tone="emerald",
            ),
            DashboardKpi(
                key="total_users",
                label="Total Users",
                value=str(total_users),
                tone="purple",
            ),
            DashboardKpi(
                key="total_staff",
                label="Total Staff",
                value=str(total_staff),
                tone="gold",
            ),
            DashboardKpi(
                key="today_revenue",
                label="Today's Revenue (All Salons)" if is_today_revenue else "Revenue (All Salons)",
                value=self._format_currency(today_revenue),
                tone="emerald",
            ),
            DashboardKpi(
                key="monthly_revenue",
                label="Monthly Revenue",
                value=self._format_currency(monthly_revenue),
                tone="emerald",
            ),
            DashboardKpi(
                key="active_appointments",
                label="Active Appointments",
                value=str(active_appointments),
                sub=f"{len(appointments_today)} today",
                tone="blue",
            ),
            DashboardKpi(
                key="inventory_alerts",
                label="Inventory Alerts",
                value=str(inventory_alerts),
                tone="amber",
            ),
        ]

        if self._can_approve_leave(user.role, merged_permissions):
            kpis.append(
                DashboardKpi(
                    key="pending_leave_requests",
                    label="Pending Leave Requests",
                    value=str(pending_leave_count),
                    tone="amber",
                )
            )

        revenue_trend = await self._revenue_trend(
            all_invoices, today, days=7, tz=platform_tz, net_rev_map=net_rev_map
        )
        appointment_trend = await self._appointment_trend_global(today, days=7, tz=platform_tz, tenant_id=scoped_salon)
        top_salons = await self._top_salons(
            all_invoices, tenants, month_start, month_end, net_rev_map=net_rev_map
        )
        top_services = await self._top_services(
            all_invoices, month_start, month_end, summaries_map=summaries_map
        )
        top_staff = await self._top_staff(
            all_invoices, today_start, today_end, summaries_map=summaries_map
        )

        operations = [
            DashboardOperation(
                key="pending_renewals",
                label="Pending Subscription Renewals",
                value=str(pending_renewals),
            ),
            DashboardOperation(
                key="expiring_plans",
                label="Expiring Plans",
                value=str(expiring_plans),
            ),
            DashboardOperation(
                key="low_stock",
                label="Low Stock Alerts",
                value=str(inventory_alerts),
            ),
            DashboardOperation(
                key="failed_payments",
                label="Failed Payments",
                value=str(failed_payments),
            ),
        ]

        if self._can_approve_leave(user.role, merged_permissions):
            operations.append(
                DashboardOperation(
                    key="pending_leave_requests",
                    label="Pending Leave Requests",
                    value=str(pending_leave_count),
                )
            )

        alerts: List[DashboardAlert] = []
        if pending_renewals:
            alerts.append(
                DashboardAlert(
                    key="renewals",
                    title="Subscription Renewals Due",
                    message=f"{pending_renewals} salon(s) have subscriptions expiring within 7 days.",
                    severity="warning",
                )
            )
        if inventory_alerts:
            alerts.append(
                DashboardAlert(
                    key="inventory",
                    title="Platform Inventory Alerts",
                    message=f"{inventory_alerts} product(s) are low or critical across salons.",
                    severity="error",
                )
            )

        quick_actions = self._quick_actions_for_role(
            user.role, merged_permissions, role_view="super_admin"
        )

        return DashboardResponse(
            role_view="super_admin",
            subtitle="Platform overview across all salons.",
            kpis=kpis,
            quick_actions=quick_actions,
            revenue_trend=revenue_trend,
            appointment_trend=appointment_trend,
            top_salons=top_salons,
            top_services=top_services,
            top_staff=top_staff,
            operations=operations,
            alerts=alerts,
            revenue_date=target_rev_date.isoformat(),
            revenue_today_date=today_local_date.isoformat(),
            revenue_timezone=getattr(platform_tz, "key", "Asia/Kolkata"),
            can_select_revenue_date=self._can_view_historical_revenue(user.role, merged_permissions),
        )

    async def _build_admin_dashboard(
        self,
        user: User,
        tenant_id: str,
        merged_permissions: Dict[str, bool],
        salon_id: Optional[str] = None,
        revenue_date: Optional[str] = None,
    ) -> DashboardResponse:
        branch_scope = self._resolve_branch_scope(user, tenant_id, salon_id)
        effective_salon = branch_scope or tenant_id
        salon_tz = await resolve_salon_timezone(effective_salon)
        today = now_utc()
        today_local = today.astimezone(salon_tz)
        today_local_date = today_local.date()
        today_start, today_end = self._day_range(today, salon_tz)
        month_start, month_end = self._month_range(today_local.month, today_local.year, salon_tz)
        if revenue_date:
            target_rev_date, today_local_date, rev_start, rev_end = (
                self._resolve_target_revenue_date(revenue_date, salon_tz)
            )
        else:
            target_rev_date = today_local_date
            rev_start, rev_end = today_start, today_end
        is_today_revenue = target_rev_date == today_local_date
        base_query = {"tenant_id": tenant_id, "is_deleted": False}

        min_invoice_date = min(month_start, today_start - timedelta(days=6))
        max_invoice_date = max(month_end, today_end)
        active_cutoff = today - timedelta(days=90)

        scoped_base_query: Dict[str, Any] = dict(base_query)
        if branch_scope:
            scoped_base_query["salon_id"] = branch_scope

        invoices_coro = Invoice.find(
            {
                **scoped_base_query,
                "status": {"$nin": ["VOIDED", "DRAFT"]},
                "$or": [
                    {"finalized_at": {"$gte": min_invoice_date, "$lt": max_invoice_date}},
                    {"finalized_at": None, "created_at": {"$gte": min_invoice_date, "$lt": max_invoice_date}},
                ],
            }
        ).to_list()

        appointments_coro = Appointment.find(
            {
                **scoped_base_query,
                "start_datetime": {"$gte": today_start, "$lt": today_end},
            }
        ).to_list()

        active_clients_coro = self._count_active_clients(
            tenant_id=tenant_id,
            active_cutoff=active_cutoff,
            branch_scope=branch_scope,
        )

        appointment_trend_coro = self._appointment_trend_tenant(
            tenant_id, today, days=7, tz=salon_tz, salon_id=branch_scope
        )

        attendance_coro = (
            self._attendance_service.get_attendance_summary(
                user,
                date_from=today_local.strftime("%Y-%m-%d"),
                date_to=today_local.strftime("%Y-%m-%d"),
                branch_id=branch_scope,
                salon_id=effective_salon,
            )
            if self._can_view_attendance(user.role, merged_permissions)
            else None
        )

        inventory_coro = (
            self._get_inventory_overview_and_count(
                effective_salon, tenant_id=tenant_id, branch_scope=branch_scope
            )
            if self._can_view_inventory(user.role, merged_permissions)
            else None
        )

        leave_coro = (
            self._count_pending_leave_requests(tenant_id, salon_id=branch_scope)
            if self._can_approve_leave(user.role, merged_permissions)
            else None
        )

        payment_summary_coro = (
            self._compute_payment_summary(tenant_id, salon_id=branch_scope)
            if self._can_view_payment_summary(user.role, merged_permissions)
            else None
        )

        (
            raw_invoices,
            appointments,
            active_clients,
            appointment_trend,
            attendance_raw,
            inventory_raw,
            pending_leave_count,
            payment_summary_raw,
        ) = await asyncio.gather(
            invoices_coro,
            appointments_coro,
            active_clients_coro,
            appointment_trend_coro,
            attendance_coro if attendance_coro else asyncio.sleep(0),
            inventory_coro if inventory_coro else asyncio.sleep(0),
            leave_coro if leave_coro else asyncio.sleep(0),
            payment_summary_coro if payment_summary_coro else asyncio.sleep(0),
        )
        payment_summary = (
            payment_summary_raw
            if isinstance(payment_summary_raw, DashboardPaymentSummary)
            else None
        )

        invoices, net_rev_map, summaries_map = await self._build_invoice_revenue_context(raw_invoices)

        if rev_start >= min_invoice_date and rev_end <= max_invoice_date:
            today_revenue = await self._calculate_revenue_for_day(
                rev_start,
                rev_end,
                preloaded_invoices=invoices,
                preloaded_net_rev_map=net_rev_map,
            )
        else:
            today_revenue = await self._calculate_revenue_for_day(
                rev_start,
                rev_end,
                tenant_id=tenant_id,
                branch_scope=branch_scope,
            )
        monthly_revenue = round(
            sum(
                net_rev_map.get(str(getattr(inv, "id", None) or id(inv)), 0.0)
                for inv in invoices
                if self._invoice_ledger_dt(inv)
                and month_start <= self._ensure_utc(self._invoice_ledger_dt(inv)) < month_end
            ),
            2,
        )

        appointments_today = len(appointments)
        completed_today = sum(
            1 for apt in appointments if apt.status in COMPLETED_APPOINTMENT_STATUSES
        )
        walk_ins = sum(1 for apt in appointments if apt.booking_source == "WALK_IN")

        attendance_summary = None
        staff_present = 0
        if self._can_view_attendance(user.role, merged_permissions) and attendance_raw:
            summary = attendance_raw
            staff_present = summary.present_count + summary.late_count
            attendance_summary = AttendanceSnapshot(
                present_count=summary.present_count,
                late_count=summary.late_count,
                absent_count=summary.absent_count,
                leave_count=summary.leave_count,
                total_staff=summary.total_records,
            )

        low_stock = 0
        inventory_overview = None
        if self._can_view_inventory(user.role, merged_permissions) and isinstance(inventory_raw, tuple):
            inventory_overview, low_stock = inventory_raw

        pending_payments = sum(
            1
            for inv in invoices
            if inv.payment_status == "PENDING"
            and self._invoice_ledger_dt(inv)
            and month_start <= self._ensure_utc(self._invoice_ledger_dt(inv)) < month_end
        )

        if not self._can_approve_leave(user.role, merged_permissions):
            pending_leave_count = 0

        kpis = [
            DashboardKpi(
                key="today_revenue",
                label="Today's Revenue" if is_today_revenue else "Revenue",
                value=self._format_currency(today_revenue),
                tone="emerald",
            ),
            DashboardKpi(
                key="monthly_revenue",
                label="Monthly Revenue",
                value=self._format_currency(monthly_revenue),
                tone="emerald",
            ),
            DashboardKpi(
                key="appointments_today",
                label="Appointments Today",
                value=str(appointments_today),
                tone="blue",
            ),
            DashboardKpi(
                key="completed_appointments",
                label="Completed Appointments",
                value=str(completed_today),
                tone="blue",
            ),
            DashboardKpi(
                key="walk_ins",
                label="Walk-ins",
                value=str(walk_ins),
                tone="purple",
            ),
            DashboardKpi(
                key="active_clients",
                label="Active Clients",
                value=str(active_clients),
                tone="purple",
            ),
            DashboardKpi(
                key="staff_present",
                label="Staff Present",
                value=str(staff_present),
                tone="gold",
            ),
            DashboardKpi(
                key="low_stock",
                label="Low Stock Items",
                value=str(low_stock),
                tone="amber",
            ),
        ]

        if self._can_approve_leave(user.role, merged_permissions):
            kpis.append(
                DashboardKpi(
                    key="pending_leave_requests",
                    label="Pending Leave Requests",
                    value=str(pending_leave_count),
                    tone="amber",
                )
            )

        upcoming, revenue_trend, top_staff, top_services = await asyncio.gather(
            self._upcoming_appointments(appointments),
            self._revenue_trend(invoices, today, days=7, tz=salon_tz, net_rev_map=net_rev_map),
            self._top_staff(invoices, today_start, today_end, summaries_map=summaries_map),
            self._top_services(invoices, month_start, month_end, summaries_map=summaries_map),
        )

        operations: List[DashboardOperation] = [
            DashboardOperation(
                key="pending_payments",
                label="Pending Payments",
                value=str(pending_payments),
            ),
        ]
        if self._can_view_inventory(user.role, merged_permissions):
            operations.append(
                DashboardOperation(
                    key="inventory_alerts",
                    label="Inventory Alerts",
                    value=str(low_stock),
                )
            )
        if attendance_summary:
            operations.append(
                DashboardOperation(
                    key="attendance_summary",
                    label="Attendance Summary",
                    value=f"{attendance_summary.present_count} present",
                    sub=f"{attendance_summary.absent_count} absent",
                )
            )
        if self._can_approve_leave(user.role, merged_permissions):
            operations.append(
                DashboardOperation(
                    key="pending_leave_requests",
                    label="Pending Leave Requests",
                    value=str(pending_leave_count),
                )
            )

        alerts = await self._inventory_alerts_for_tenant(effective_salon, low_stock, overview=inventory_overview)

        return DashboardResponse(
            role_view="admin",
            subtitle="Complete salon overview for today.",
            kpis=kpis,
            quick_actions=self._quick_actions_for_role(
                user.role, merged_permissions, role_view="admin"
            ),
            revenue_trend=revenue_trend,
            appointment_trend=appointment_trend,
            upcoming_appointments=upcoming,
            top_staff=top_staff,
            top_services=top_services,
            operations=operations,
            alerts=alerts,
            attendance_summary=attendance_summary,
            payment_summary=payment_summary,
            revenue_date=target_rev_date.isoformat(),
            revenue_today_date=today_local_date.isoformat(),
            revenue_timezone=getattr(salon_tz, "key", "Asia/Kolkata"),
            can_select_revenue_date=self._can_view_historical_revenue(user.role, merged_permissions),
        )

    async def _build_manager_dashboard(
        self,
        user: User,
        tenant_id: str,
        merged_permissions: Dict[str, bool],
        salon_id: Optional[str] = None,
    ) -> DashboardResponse:
        branch_scope = self._resolve_branch_scope(user, tenant_id, salon_id)
        effective_salon = branch_scope or tenant_id
        salon_tz = await resolve_salon_timezone(effective_salon)
        today = now_utc()
        today_local = today.astimezone(salon_tz)
        today_start, today_end = self._day_range(today, salon_tz)
        scoped_base_query: Dict[str, Any] = {"tenant_id": tenant_id, "is_deleted": False}
        if branch_scope:
            scoped_base_query["salon_id"] = branch_scope

        appointments = await Appointment.find(
            {
                **scoped_base_query,
                "start_datetime": {"$gte": today_start, "$lt": today_end},
            }
        ).to_list()
        appointments_today = len(appointments)
        completed_today = sum(
            1 for apt in appointments if apt.status in COMPLETED_APPOINTMENT_STATUSES
        )
        pending_services = sum(
            1
            for apt in appointments
            if apt.status in {"CHECKED_IN", "IN_PROGRESS", "CONFIRMED"}
        )

        kpis: List[DashboardKpi] = [
            DashboardKpi(
                key="appointments_today",
                label="Today's Appointments",
                value=str(appointments_today),
                tone="blue",
            ),
            DashboardKpi(
                key="completed_appointments",
                label="Completed Appointments",
                value=str(completed_today),
                tone="blue",
            ),
        ]

        personal_earnings: Optional[PersonalEarningsOverview] = None
        if self._can_view_personal_earnings(user.role, merged_permissions):
            mgr_summary, personal_earnings = await self._build_personal_earnings_overview(user)
            kpis.extend(
                [
                    DashboardKpi(
                        key="my_service_value",
                        label="My Service Value (Today)",
                        value=self._format_currency(mgr_summary.today_service_value),
                        sub=f"{mgr_summary.today_services_count} service{'s' if mgr_summary.today_services_count != 1 else ''}",
                        tone="blue",
                    ),
                    DashboardKpi(
                        key="my_earnings",
                        label="My Earnings (Today)",
                        value=self._format_currency(mgr_summary.today_earnings),
                        sub=f"Month: ₹{self._format_currency(mgr_summary.month_earnings_to_date)}",
                        tone="emerald",
                    ),
                ]
            )

        team_performance = await self._build_team_performance_overview(
            user, tenant_id, merged_permissions, branch_scope=branch_scope
        )
        if team_performance is not None:
            kpis.extend(
                [
                    DashboardKpi(
                        key="team_service_value",
                        label="Staff Service Value (Today)",
                        value=self._format_currency(team_performance.today_service_value),
                        sub=f"{team_performance.today_services_count} services",
                        tone="purple",
                    ),
                    DashboardKpi(
                        key="team_staff_earnings",
                        label="Staff Earnings (Today)",
                        value=self._format_currency(team_performance.today_staff_earnings),
                        sub=f"Month: ₹{self._format_currency(team_performance.month_staff_earnings)}",
                        tone="emerald",
                    ),
                ]
            )

        month_start, month_end = self._month_range(today_local.month, today_local.year, salon_tz)
        min_invoice_date = min(month_start, today_start - timedelta(days=6))
        max_invoice_date = max(month_end, today_end)

        invoices: List[Invoice] = []
        net_rev_map: Dict[str, float] = {}
        summaries_map: Dict[str, InvoiceIncentiveSummary] = {}
        if self._can_view_billing(user.role, merged_permissions):
            raw_mgr_invoices = await Invoice.find(
                {
                    **scoped_base_query,
                    "status": {"$nin": ["VOIDED", "DRAFT"]},
                    "$or": [
                        {"finalized_at": {"$gte": min_invoice_date, "$lt": max_invoice_date}},
                        {"finalized_at": None, "created_at": {"$gte": min_invoice_date, "$lt": max_invoice_date}},
                    ],
                }
            ).to_list()
            invoices, net_rev_map, summaries_map = await self._build_invoice_revenue_context(raw_mgr_invoices)
            today_revenue = await self._calculate_revenue_for_day(
                today_start,
                today_end,
                preloaded_invoices=invoices,
                preloaded_net_rev_map=net_rev_map,
            )
            kpis.append(
                DashboardKpi(
                    key="today_revenue",
                    label="Revenue",
                    value=self._format_currency(today_revenue),
                    tone="emerald",
                )
            )

        attendance_summary = None
        if self._can_view_attendance(user.role, merged_permissions):
            summary = await self._attendance_service.get_attendance_summary(
                user,
                date_from=today_local.strftime("%Y-%m-%d"),
                date_to=today_local.strftime("%Y-%m-%d"),
                branch_id=branch_scope,
                salon_id=effective_salon,
            )
            attendance_summary = AttendanceSnapshot(
                present_count=summary.present_count,
                late_count=summary.late_count,
                absent_count=summary.absent_count,
                leave_count=summary.leave_count,
                total_staff=summary.total_records,
            )
            kpis.append(
                DashboardKpi(
                    key="staff_attendance",
                    label="Staff Attendance",
                    value=str(summary.present_count + summary.late_count),
                    sub=f"{summary.absent_count} absent",
                    tone="gold",
                )
            )

        kpis.append(
            DashboardKpi(
                key="pending_services",
                label="Pending Services",
                value=str(pending_services),
                tone="amber",
            )
        )

        upcoming = await self._upcoming_appointments(appointments)

        revenue_trend: List[TrendPoint] = []
        top_services: List[PerformanceItem] = []
        top_staff: List[PerformanceItem] = []
        if invoices:
            revenue_trend = await self._revenue_trend(
                invoices, today, days=7, tz=salon_tz, net_rev_map=net_rev_map
            )
            top_services = await self._top_services(
                invoices, month_start, month_end, summaries_map=summaries_map
            )
            top_staff = await self._top_staff(
                invoices, today_start, today_end, summaries_map=summaries_map
            )

        operations: List[DashboardOperation] = []
        alerts: List[DashboardAlert] = []
        if self._can_view_inventory(user.role, merged_permissions):
            inventory_overview, low_stock = await self._get_inventory_overview_and_count(
                effective_salon, tenant_id=tenant_id, branch_scope=branch_scope
            )
            operations.append(
                DashboardOperation(
                    key="low_stock",
                    label="Low Stock Alerts",
                    value=str(low_stock),
                )
            )
            alerts = await self._inventory_alerts_for_tenant(effective_salon, low_stock, overview=inventory_overview)

        payment_summary: Optional[DashboardPaymentSummary] = None
        if self._can_view_payment_summary(user.role, merged_permissions):
            payment_summary = await self._compute_payment_summary(tenant_id, salon_id=branch_scope)

        return DashboardResponse(
            role_view="manager",
            subtitle="Salon operations, personal earnings, and team performance overview.",
            kpis=kpis,
            quick_actions=self._quick_actions_for_role(
                user.role, merged_permissions, role_view="manager"
            ),
            revenue_trend=revenue_trend,
            appointment_trend=await self._appointment_trend_tenant(
                tenant_id, today, days=7, tz=salon_tz, salon_id=branch_scope
            ),
            upcoming_appointments=upcoming,
            top_staff=top_staff,
            top_services=top_services,
            operations=operations,
            alerts=alerts,
            attendance_summary=attendance_summary,
            payment_summary=payment_summary,
            personal_earnings=personal_earnings,
            team_performance=team_performance,
        )

    async def _build_staff_dashboard(
        self,
        user: User,
        tenant_id: str,
        merged_permissions: Dict[str, bool],
    ) -> DashboardResponse:
        salon_tz = await resolve_salon_timezone(tenant_id)
        today = now_utc()
        today_start, today_end = self._day_range(today, salon_tz)
        staff_id = str(user.id)

        appointments = await Appointment.find(
            {
                "tenant_id": tenant_id,
                "is_deleted": False,
                "start_datetime": {"$gte": today_start, "$lt": today_end},
                "$or": [
                    {"staff_id": staff_id},
                    {"services.staff_id": staff_id},
                ],
            }
        ).to_list()
        appointments_today = len(appointments)

        can_view_earnings = self._can_view_personal_earnings(user.role, merged_permissions)
        earnings = None
        personal_earnings: Optional[PersonalEarningsOverview] = None
        if can_view_earnings:
            earnings, personal_earnings = await self._build_personal_earnings_overview(user)

        attendance_status = await self._attendance_service.get_today_status(user)
        staff_attendance = StaffAttendanceStatus(
            status=attendance_status.status,
            is_checked_in=attendance_status.is_checked_in,
            is_checked_out=attendance_status.is_checked_out,
            total_hours=attendance_status.total_hours,
        )

        kpis = [
            DashboardKpi(
                key="appointments_today",
                label="Today's Appointments",
                value=str(appointments_today),
                tone="blue",
            ),
        ]
        if earnings is not None:
            kpis.extend(
                [
                    DashboardKpi(
                        key="completed_services",
                        label="Today's Completed Services",
                        value=str(earnings.today_services_count),
                        sub=f"{earnings.month_services_count} this month",
                        tone="blue",
                    ),
                    DashboardKpi(
                        key="today_service_value",
                        label="Today's Service Value",
                        value=self._format_currency(earnings.today_service_value),
                        sub=f"Month: ₹{self._format_currency(earnings.month_service_value)}",
                        tone="purple",
                    ),
                    DashboardKpi(
                        key="today_earnings",
                        label="Today's My Earnings",
                        value=self._format_currency(earnings.today_earnings),
                        sub=f"Month: ₹{self._format_currency(earnings.month_earnings_to_date)}",
                        tone="emerald",
                    ),
                ]
            )
        kpis.append(
            DashboardKpi(
                key="attendance_status",
                label="Attendance Status",
                value=(attendance_status.status or "Not Marked").replace("_", " ").title(),
                sub=(
                    f"{attendance_status.total_hours:.1f}h logged"
                    if attendance_status.total_hours
                    else None
                ),
                tone="gold",
            )
        )

        upcoming = await self._upcoming_appointments(
            appointments, staff_name=self._staff_name(user)
        )
        performance = StaffPerformanceMetrics(
            monthly_services=earnings.month_services_count if earnings else 0,
            target_progress_percent=earnings.target_progress_percent if earnings else 0.0,
        )

        return DashboardResponse(
            role_view="staff",
            subtitle="Your personal work performance, service value, and earnings.",
            kpis=kpis,
            quick_actions=self._quick_actions_for_role(
                user.role, merged_permissions, role_view="staff"
            ),
            upcoming_appointments=upcoming,
            staff_attendance=staff_attendance,
            performance=performance,
            personal_earnings=personal_earnings,
            team_performance=None,
        )

    def _quick_actions_for_role(
        self,
        role: str,
        merged_permissions: Dict[str, bool],
        role_view: DashboardRoleView,
    ) -> List[DashboardQuickAction]:
        catalog: Dict[str, tuple[str, Module]] = {
            "create_salon": ("Create Salon", Module.SALON_MANAGEMENT),
            "create_admin": ("Create Admin", Module.USER_MANAGEMENT),
            "manage_subscription": ("Manage Subscription", Module.SUBSCRIPTION_MANAGEMENT),
            "view_analytics": ("View Analytics", Module.CUSTOMER_ANALYTICS),
            "manage_plans": ("Manage Plans", Module.SUBSCRIPTION_MANAGEMENT),
            "create_appointment": ("Create Appointment", Module.APPOINTMENTS),
            "create_bill": ("Create Bill", Module.BILLING_FINANCE),
            "add_customer": ("Add Customer", Module.CUSTOMER_ANALYTICS),
            "add_product": ("Add Product", Module.PRODUCTS_INVENTORY),
            "add_staff": ("Add Staff", Module.EMPLOYEES),
            "view_reports": ("View Reports", Module.BILLING_FINANCE),
            "check_in_customer": ("Check-in Customer", Module.APPOINTMENTS),
            "attendance": ("Attendance", Module.ATTENDANCE),
            "inventory_request": ("Inventory Request", Module.PRODUCTS_INVENTORY),
            "check_in": ("Check In", Module.ATTENDANCE),
            "check_out": ("Check Out", Module.ATTENDANCE),
            "view_schedule": ("View Schedule", Module.APPOINTMENTS),
            "my_customers": ("My Customers", Module.APPOINTMENTS),
            "my_performance": ("My Performance", Module.MY_EARNINGS),
        }

        keys_by_view: Dict[DashboardRoleView, List[str]] = {
            "super_admin": [
                "create_salon",
                "create_admin",
                "manage_subscription",
                "view_analytics",
                "manage_plans",
            ],
            "admin": [
                "create_appointment",
                "create_bill",
                "add_customer",
                "add_product",
                "add_staff",
                "view_reports",
            ],
            "manager": [
                "create_appointment",
                "check_in_customer",
                "create_bill",
                "attendance",
                "inventory_request",
            ],
            "staff": [
                "check_in",
                "check_out",
                "view_schedule",
                "my_customers",
                "my_performance",
            ],
        }

        actions: List[DashboardQuickAction] = []
        for key in keys_by_view.get(role_view, []):
            label, module = catalog[key]
            if key in {"create_bill", "view_reports"}:
                if not (
                    self._can_view_billing(role, merged_permissions)
                    or can_access_permission(role, BILLING_BILLS, merged_permissions)
                ):
                    continue
            elif not self._can_access_module(role, module, merged_permissions):
                continue
            actions.append(
                DashboardQuickAction(key=key, label=label, module=module.value)
            )
        return actions

    @staticmethod
    def _ensure_utc(dt: datetime) -> datetime:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    @staticmethod
    def _staff_name(user: User) -> str:
        from app.utils.user_name import user_display_name

        return user_display_name(user)

    async def _upcoming_appointments(
        self,
        appointments: List[Appointment],
        staff_name: Optional[str] = None,
        limit: int = 8,
    ) -> List[DashboardAppointmentItem]:
        sorted_apts = sorted(appointments, key=lambda apt: apt.start_datetime)
        customer_ids = list(
            dict.fromkeys(apt.customer_id for apt in sorted_apts if apt.customer_id)
        )
        customer_names: Dict[str, str] = {}
        if customer_ids:
            object_ids = []
            for customer_id in customer_ids:
                try:
                    object_ids.append(PydanticObjectId(customer_id))
                except Exception:
                    continue
            if object_ids:
                customers = await Customer.find(
                    {"_id": {"$in": object_ids}, "is_deleted": False}
                ).to_list()
                for customer in customers:
                    customer_names[str(customer.id)] = customer.full_name.strip()

        items: List[DashboardAppointmentItem] = []
        for apt in sorted_apts[:limit]:
            if apt.status in {"CANCELLED", "NO_SHOW"}:
                continue
            service_names = [service.name for service in apt.services]
            service_summary = ", ".join(service_names) if service_names else "Service"
            stylist = staff_name
            if not stylist and apt.services:
                stylist = apt.services[0].staff_name or "Staff"
            if not stylist:
                stylist = "Staff"
            items.append(
                DashboardAppointmentItem(
                    id=str(apt.id),
                    time=self._format_time(apt.start_datetime),
                    client_name=customer_names.get(apt.customer_id, "Client"),
                    service_summary=service_summary,
                    staff_name=stylist,
                    status=apt.status.replace("_", " ").title(),
                )
            )
        return items

    async def _revenue_trend(
        self,
        invoices: List[Invoice],
        today: datetime,
        days: int = 7,
        tz: ZoneInfo = timezone.utc,
        net_rev_map: Optional[Dict[str, float]] = None,
    ) -> List[TrendPoint]:
        points: List[TrendPoint] = []
        today_local = today.astimezone(tz)
        for offset in range(days - 1, -1, -1):
            day = today - timedelta(days=offset)
            day_local = today_local - timedelta(days=offset)
            start, end = self._day_range(day, tz)
            total = sum(
                (
                    net_rev_map.get(str(getattr(inv, "id", None) or id(inv)), 0.0)
                    if net_rev_map is not None
                    else self._invoice_net_revenue(inv)
                )
                for inv in invoices
                if self._invoice_ledger_dt(inv)
                and start <= self._ensure_utc(self._invoice_ledger_dt(inv)) < end
            )
            points.append(
                TrendPoint(label=day_local.strftime("%d/%m"), value=round(total, 2))
            )
        return points

    async def _appointment_trend_tenant(
        self,
        tenant_id: str,
        today: datetime,
        days: int = 7,
        tz: ZoneInfo = timezone.utc,
        salon_id: Optional[str] = None,
    ) -> List[TrendPoint]:
        earliest_day = today - timedelta(days=days - 1)
        overall_start, _ = self._day_range(earliest_day, tz)
        _, overall_end = self._day_range(today, tz)

        appt_query: Dict[str, Any] = {
            "tenant_id": tenant_id,
            "is_deleted": False,
            "start_datetime": {"$gte": overall_start, "$lt": overall_end},
        }
        if salon_id and salon_id != tenant_id:
            appt_query["salon_id"] = salon_id
        appointments = await Appointment.find(appt_query).to_list()

        points: List[TrendPoint] = []
        today_local = today.astimezone(tz)
        for offset in range(days - 1, -1, -1):
            day = today - timedelta(days=offset)
            day_local = today_local - timedelta(days=offset)
            start, end = self._day_range(day, tz)
            count = sum(
                1
                for apt in appointments
                if apt.start_datetime and start <= self._ensure_utc(apt.start_datetime) < end
            )
            points.append(TrendPoint(label=day_local.strftime("%d/%m"), value=float(count)))
        return points

    async def _appointment_trend_global(
        self,
        today: datetime,
        days: int = 7,
        tz: ZoneInfo = timezone.utc,
        tenant_id: Optional[str] = None,
    ) -> List[TrendPoint]:
        earliest_day = today - timedelta(days=days - 1)
        overall_start, _ = self._day_range(earliest_day, tz)
        _, overall_end = self._day_range(today, tz)

        query: Dict[str, Any] = {
            "is_deleted": False,
            "start_datetime": {"$gte": overall_start, "$lt": overall_end},
        }
        if tenant_id:
            query["tenant_id"] = tenant_id
        appointments = await Appointment.find(query).to_list()

        points: List[TrendPoint] = []
        today_local = today.astimezone(tz)
        for offset in range(days - 1, -1, -1):
            day = today - timedelta(days=offset)
            day_local = today_local - timedelta(days=offset)
            start, end = self._day_range(day, tz)
            count = sum(
                1
                for apt in appointments
                if apt.start_datetime and start <= self._ensure_utc(apt.start_datetime) < end
            )
            points.append(TrendPoint(label=day_local.strftime("%d/%m"), value=float(count)))
        return points

    async def _top_staff(
        self,
        invoices: List[Invoice],
        start: datetime,
        end: datetime,
        limit: int = 5,
        summaries_map: Optional[Dict[str, InvoiceIncentiveSummary]] = None,
    ) -> List[PerformanceItem]:
        totals: Dict[str, Dict[str, Any]] = defaultdict(
            lambda: {"name": "Staff", "amount": 0.0}
        )
        for invoice in invoices:
            raw_dt = self._invoice_ledger_dt(invoice)
            if not raw_dt:
                continue
            created = self._ensure_utc(raw_dt)
            if not (start <= created < end):
                continue
            inv_key = str(getattr(invoice, "id", None) or id(invoice))
            summary = summaries_map.get(inv_key) if summaries_map is not None else None
            if summary is not None:
                if not summary.is_eligible or summary.net_collection_ratio <= 0:
                    continue
                for line in summary.lines:
                    staff_key = line.staff_id or line.staff_name or "unknown"
                    name = line.staff_name or "Staff"
                    totals[staff_key]["name"] = name
                    totals[staff_key]["amount"] += line.net_collected_sales
            else:
                for item in invoice.items:
                    staff_key = item.staff_id or item.staff_name or "unknown"
                    name = item.staff_name or "Staff"
                    totals[staff_key]["name"] = name
                    totals[staff_key]["amount"] += item.total
        ranked = sorted(totals.values(), key=lambda row: row["amount"], reverse=True)
        return [
            PerformanceItem(
                id=str(index),
                name=row["name"],
                subtitle="Today",
                value=self._format_currency(row["amount"]),
            )
            for index, row in enumerate(ranked[:limit])
        ]

    async def _top_services(
        self,
        invoices: List[Invoice],
        start: datetime,
        end: datetime,
        limit: int = 5,
        summaries_map: Optional[Dict[str, InvoiceIncentiveSummary]] = None,
    ) -> List[PerformanceItem]:
        totals: Dict[str, float] = defaultdict(float)
        for invoice in invoices:
            raw_dt = self._invoice_ledger_dt(invoice)
            if not raw_dt:
                continue
            created = self._ensure_utc(raw_dt)
            if not (start <= created < end):
                continue
            inv_key = str(getattr(invoice, "id", None) or id(invoice))
            summary = summaries_map.get(inv_key) if summaries_map is not None else None
            if summary is not None:
                if not summary.is_eligible or summary.net_collection_ratio <= 0:
                    continue
                for line in summary.lines:
                    if line.item_type != "SERVICE":
                        continue
                    totals[line.item_name] += line.net_collected_sales
            else:
                for item in invoice.items:
                    if item.item_type != "SERVICE":
                        continue
                    totals[item.name] += item.total
        ranked = sorted(totals.items(), key=lambda pair: pair[1], reverse=True)
        return [
            PerformanceItem(
                id=str(index),
                name=name,
                subtitle="This month",
                value=self._format_currency(amount),
            )
            for index, (name, amount) in enumerate(ranked[:limit])
        ]

    async def _top_salons(
        self,
        invoices: List[Invoice],
        tenants: List[Tenant],
        start: datetime,
        end: datetime,
        limit: int = 5,
        net_rev_map: Optional[Dict[str, float]] = None,
    ) -> List[PerformanceItem]:
        tenant_names = {str(tenant.id): tenant.name for tenant in tenants}
        totals: Dict[str, float] = defaultdict(float)
        for invoice in invoices:
            raw_dt = self._invoice_ledger_dt(invoice)
            if not raw_dt or not invoice.tenant_id:
                continue
            created = self._ensure_utc(raw_dt)
            if not (start <= created < end):
                continue
            inv_key = str(getattr(invoice, "id", None) or id(invoice))
            amount = (
                net_rev_map.get(inv_key, 0.0)
                if net_rev_map is not None
                else self._invoice_net_revenue(invoice)
            )
            if amount > 0:
                totals[invoice.tenant_id] += amount
        ranked = sorted(totals.items(), key=lambda pair: pair[1], reverse=True)
        return [
            PerformanceItem(
                id=tenant_id,
                name=tenant_names.get(tenant_id, "Salon"),
                subtitle="This month",
                value=self._format_currency(amount),
            )
            for tenant_id, amount in ranked[:limit]
        ]

    async def _count_active_clients(
        self,
        tenant_id: str,
        active_cutoff: datetime,
        branch_scope: Optional[str] = None,
    ) -> int:
        if not branch_scope or branch_scope == tenant_id:
            return await Customer.find(
                {
                    "tenant_id": tenant_id,
                    "is_deleted": False,
                    "last_visit_at": {"$gte": active_cutoff},
                }
            ).count()

        branch_appts = await Appointment.find(
            {
                "tenant_id": tenant_id,
                "salon_id": branch_scope,
                "is_deleted": False,
                "status": {"$ne": "CANCELLED"},
                "$or": [
                    {"start_datetime": {"$gte": active_cutoff}},
                    {"created_at": {"$gte": active_cutoff}},
                ],
            }
        ).to_list()
        branch_invs = await Invoice.find(
            {
                "tenant_id": tenant_id,
                "salon_id": branch_scope,
                "is_deleted": False,
                "status": {"$nin": ["VOIDED", "DRAFT"]},
                "$or": [
                    {"finalized_at": {"$gte": active_cutoff}},
                    {"finalized_at": None, "created_at": {"$gte": active_cutoff}},
                ],
            }
        ).to_list()
        customer_ids = {
            str(doc.customer_id)
            for doc in (*branch_appts, *branch_invs)
            if getattr(doc, "customer_id", None)
        }
        oids: List[PydanticObjectId] = []
        for cid in customer_ids:
            try:
                oids.append(PydanticObjectId(cid))
            except Exception:
                continue
        if not oids:
            return 0
        return await Customer.find(
            {"_id": {"$in": oids}, "tenant_id": tenant_id, "is_deleted": False}
        ).count()

    async def _count_low_stock_items(
        self,
        tenant_id: Optional[str] = None,
        salon_id: Optional[str] = None,
    ) -> int:
        query: Dict[str, Any] = {"is_deleted": False}
        if tenant_id and tenant_id != "system":
            query["tenant_id"] = tenant_id
        if salon_id:
            query["salon_id"] = salon_id
        stocks = await ProductInventory.find(query).to_list()
        return sum(
            1
            for item in stocks
            if item.min_threshold
            and item.stock_quantity <= item.min_threshold
        )

    async def _get_inventory_overview_and_count(
        self,
        inventory_scope_id: str,
        tenant_id: Optional[str] = None,
        branch_scope: Optional[str] = None,
    ) -> Tuple[Optional[Any], int]:
        try:
            overview = await self._inventory_service.overview(inventory_scope_id)
            if overview and getattr(overview, "total_products", 0) > 0:
                return overview, len(overview.warnings)
            fallback_count = await self._count_low_stock_items(
                tenant_id=tenant_id or inventory_scope_id,
                salon_id=branch_scope,
            )
            return overview, fallback_count
        except Exception:
            fallback_count = await self._count_low_stock_items(
                tenant_id=tenant_id or inventory_scope_id,
                salon_id=branch_scope,
            )
            return None, fallback_count

    async def _count_low_stock_for_tenant(self, tenant_id: str) -> int:
        _, count = await self._get_inventory_overview_and_count(tenant_id)
        return count

    async def _inventory_alerts_for_tenant(
        self, tenant_id: str, low_stock: int, overview: Optional[Any] = None
    ) -> List[DashboardAlert]:
        if low_stock <= 0:
            return []
        try:
            if overview is None:
                overview = await self._inventory_service.overview(tenant_id)
            names = ", ".join(
                warning.get("product_name", "Product") for warning in overview.warnings[:3]
            )
            suffix = "..." if len(overview.warnings) > 3 else ""
            return [
                DashboardAlert(
                    key="low_stock",
                    title="Low Stock Alert",
                    message=f"{names}{suffix}",
                    severity="error",
                )
            ]
        except Exception:
            return [
                DashboardAlert(
                    key="low_stock",
                    title="Low Stock Alert",
                    message=f"{low_stock} product(s) need attention.",
                    severity="warning",
                )
            ]
