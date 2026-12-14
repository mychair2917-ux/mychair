"""
Regression tests for December 13 Dashboard Today's Revenue and cross-report
financial reconciliation across:
- DashboardService (Today's Revenue, Monthly Revenue, Historical Date Revenue)
- compute_salon_payment_summary (Cash/UPI/Card/Other collections)
- Billing History (/api/v1/billing/bills totals)
- SalonEarningsService (/api/v1/my-earnings/salon/report)
- IncentiveCalculationService & PayrollService
"""

from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from beanie import init_beanie
from bson import ObjectId
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

try:
    import redis.asyncio  # noqa: F401
except ImportError:
    redis_mod = types.ModuleType("redis")
    redis_async_mod = types.ModuleType("redis.asyncio")

    class _DummyRedis:
        pass

    redis_async_mod.Redis = _DummyRedis  # type: ignore[attr-defined]
    redis_async_mod.from_url = lambda *a, **kw: _DummyRedis()  # type: ignore[attr-defined]
    redis_mod.asyncio = redis_async_mod  # type: ignore[attr-defined]
    sys.modules["redis"] = redis_mod
    sys.modules["redis.asyncio"] = redis_async_mod

try:
    import app.services.plan_service  # noqa: F401
except Exception:
    stub_mod = types.ModuleType("app.services.plan_service")

    class _MockPlanService:
        is_feature_enabled_for_tenant = AsyncMock(return_value=True)

    stub_mod.PlanService = _MockPlanService  # type: ignore[attr-defined]
    sys.modules["app.services.plan_service"] = stub_mod
    import app.services as _app_services_pkg

    _app_services_pkg.plan_service = stub_mod  # type: ignore[attr-defined]

try:
    from app.api.dependencies.feature_lock import require_any_feature_unlocked, require_feature_unlocked  # noqa: F401
except TypeError:
    fl_mod = types.ModuleType("app.api.dependencies.feature_lock")

    def require_feature_unlocked(*_args, **_kwargs):
        async def _noop():
            return None

        return _noop

    def require_any_feature_unlocked(*_args, **_kwargs):
        async def _noop():
            return None

        return _noop

    fl_mod.require_feature_unlocked = require_feature_unlocked  # type: ignore[attr-defined]
    fl_mod.require_any_feature_unlocked = require_any_feature_unlocked  # type: ignore[attr-defined]
    sys.modules["app.api.dependencies.feature_lock"] = fl_mod

try:
    import app.services.subscription_service  # noqa: F401
except TypeError:
    sub_mod = types.ModuleType("app.services.subscription_service")

    class _MockSubscriptionService:
        async def get_dashboard_stats(self):
            return {"upcoming_expirations": 0, "total_expired": 0, "total_suspended": 0}

    sub_mod.SubscriptionService = _MockSubscriptionService  # type: ignore[attr-defined]
    sys.modules["app.services.subscription_service"] = sub_mod
    import app.services as _app_services_pkg2

    _app_services_pkg2.subscription_service = sub_mod  # type: ignore[attr-defined]

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rbac import get_merged_permissions
from app.api.v1.endpoints import appointments, billing, dashboard, my_earnings
from app.auth.module_permission_registry import default_permissions_for_role
from app.auth.rbac_config import (
    ROLE_EMPLOYEE,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
)
from app.core import tenant_context
from app.core.exceptions import SalonERPException
from app.db.connection import BEANIE_MODELS
from app.middleware.tenant import TenantMiddleware
from app.models.appointment import Appointment
from app.models.bill import Bill
from app.models.billing import Invoice, InvoiceItem, Payment
from app.models.customer import Customer
from app.models.payroll import Payroll
from app.models.salon import Salon
from app.models.salon_service import SalonService
from app.models.service import Service
from app.models.tenant import Tenant
from app.models.user import User
from app.services.billing import BillingService
from app.services.incentive import IncentiveCalculationService
from app.services.payment_summary import compute_salon_payment_summary
from app.services.payroll import PayrollService

IST = ZoneInfo("Asia/Kolkata")
DEC_13_NOON_UTC = datetime(2026, 12, 13, 12, 0, tzinfo=IST).astimezone(timezone.utc)
DEC_14_NOON_UTC = datetime(2026, 12, 14, 12, 0, tzinfo=IST).astimezone(timezone.utc)


def _build_app() -> FastAPI:
    test_app = FastAPI()
    test_app.add_middleware(TenantMiddleware)

    @test_app.exception_handler(SalonERPException)
    async def _handler(request: Request, exc: SalonERPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "success": False,
                "message": exc.detail if isinstance(exc.detail, str) else str(exc.detail),
                "data": None,
                "errors": None,
            },
        )

    test_app.include_router(appointments.router, prefix="/api/v1/appointments")
    test_app.include_router(billing.router, prefix="/api/v1/billing")
    test_app.include_router(dashboard.router, prefix="/api/v1/dashboard")
    test_app.include_router(my_earnings.router, prefix="/api/v1/my-earnings")
    return test_app


app = _build_app()


def _parse_inr(val: str) -> float:
    return float(str(val).replace(",", "").strip())


@pytest.fixture
async def reg_env():
    client = AsyncMongoMockClient()
    db = client["mychair_test_dec13_regression"]
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    tenant_a_oid = ObjectId("707f1f77bcf86cd799439101")
    tenant_b_oid = ObjectId("707f1f77bcf86cd799439102")
    tid_a = str(tenant_a_oid)
    tid_b = str(tenant_b_oid)
    branch_a1 = str(ObjectId("707f1f77bcf86cd799439111"))
    branch_a2 = str(ObjectId("707f1f77bcf86cd799439112"))

    await Tenant(
        id=tenant_a_oid,
        name="Tenant A Salon",
        slug="tenant-a",
        owner_email="owner.a@test.com",
        timezone="Asia/Kolkata",
        currency="INR",
    ).insert()
    await Salon(
        id=ObjectId(branch_a1),
        tenant_id=tid_a,
        name="Branch A1",
        phone="9111111111",
        timezone="Asia/Kolkata",
    ).insert()
    await Salon(
        id=ObjectId(branch_a2),
        tenant_id=tid_a,
        name="Branch A2",
        phone="9111111112",
        timezone="Asia/Kolkata",
    ).insert()

    await Tenant(
        id=tenant_b_oid,
        name="Tenant B Salon",
        slug="tenant-b",
        owner_email="owner.b@test.com",
        timezone="Asia/Kolkata",
        currency="INR",
    ).insert()
    await Salon(
        id=tenant_b_oid,
        tenant_id=tid_b,
        name="Tenant B Main",
        phone="9222222222",
        timezone="Asia/Kolkata",
    ).insert()

    super_admin = User(
        email="super@test.com",
        hashed_password="x",
        role=ROLE_SUPER_ADMIN,
        tenant_id=None,
        first_name="Super",
        last_name="Admin",
    )
    owner_a = User(
        email="owner.a@test.com",
        hashed_password="x",
        role=ROLE_SALON_OWNER,
        tenant_id=tid_a,
        first_name="Owner",
        last_name="Alpha",
    )
    owner_b = User(
        email="owner.b@test.com",
        hashed_password="x",
        role=ROLE_SALON_OWNER,
        tenant_id=tid_b,
        first_name="Owner",
        last_name="Beta",
    )
    mgr_a1 = User(
        email="mgr.a1@test.com",
        hashed_password="x",
        role=ROLE_SALON_MANAGER,
        tenant_id=tid_a,
        branch_id=branch_a1,
        first_name="Manager",
        last_name="A1",
    )
    staff_a = User(
        email="staff.a@test.com",
        hashed_password="x",
        role=ROLE_EMPLOYEE,
        tenant_id=tid_a,
        branch_id=branch_a1,
        first_name="Anita",
        last_name="Stylist",
        incentive_base=True,
        service_incentive_percent=10.0,
        salary=10000.0,
    )
    for u in (super_admin, owner_a, owner_b, mgr_a1, staff_a):
        await u.insert()

    cust_a = Customer(tenant_id=tid_a, first_name="Meera", last_name="Kapoor", phone="9876543210")
    cust_b = Customer(tenant_id=tid_b, first_name="Riya", last_name="Sharma", phone="9876543211")
    await cust_a.insert()
    await cust_b.insert()

    svc_cut = Service(tenant_id=tid_a, name="Haircut", category="Hair", price=2000.0, duration_minutes=45, tax_rate=0.0)
    await svc_cut.insert()
    salon_svc_a1 = SalonService(tenant_id=tid_a, salon_id=branch_a1, service_id=str(svc_cut.id), price=2000.0)
    salon_svc_a2 = SalonService(tenant_id=tid_a, salon_id=branch_a2, service_id=str(svc_cut.id), price=2000.0)
    salon_svc_root = SalonService(tenant_id=tid_a, salon_id=tid_a, service_id=str(svc_cut.id), price=2000.0)
    await salon_svc_a1.insert()
    await salon_svc_a2.insert()
    await salon_svc_root.insert()

    active_actor = {"user": owner_a, "perms": default_permissions_for_role(ROLE_SALON_OWNER)}
    app.dependency_overrides[get_current_user] = lambda: active_actor["user"]
    app.dependency_overrides[get_merged_permissions] = lambda: active_actor["perms"]

    def set_actor(u: User, perms=None):
        active_actor["user"] = u
        active_actor["perms"] = perms if perms is not None else default_permissions_for_role(u.role)

    with (
        patch("app.services.plan_service.PlanService.is_feature_enabled_for_tenant", new=AsyncMock(return_value=True)),
        patch("app.api.v1.endpoints.billing.whatsapp_service.latest_statuses_for_invoices", new=AsyncMock(return_value={})),
        patch("app.api.v1.endpoints.billing.whatsapp_service.latest_status_for_invoice", new=AsyncMock(return_value="pending")),
    ):
        yield {
            "tid_a": tid_a,
            "tid_b": tid_b,
            "branch_a1": branch_a1,
            "branch_a2": branch_a2,
            "super_admin": super_admin,
            "owner_a": owner_a,
            "owner_b": owner_b,
            "mgr_a1": mgr_a1,
            "staff_a": staff_a,
            "cust_a": cust_a,
            "cust_b": cust_b,
            "svc_cut": svc_cut,
            "salon_svc_a1": salon_svc_a1,
            "salon_svc_a2": salon_svc_a2,
            "salon_svc_root": salon_svc_root,
            "set_actor": set_actor,
        }

    app.dependency_overrides.clear()
    tenant_context.clear_context()


@pytest.mark.asyncio
async def test_dec13_edited_invoice_with_and_without_prior_partial_refund_and_paid_payroll(reg_env):
    """
    Covers:
    - 1) Dec 13 historical invoices
    - 2) Edited invoice: ₹2,000 -> ₹1,500 (standard edit AND edit after ₹500 partial refund)
    - 8) Historical invoice edited after creation keeps Dec 13 business & collection date
    - Paid payroll immutability preserved
    """
    env = reg_env
    tid = env["tid_a"]
    owner = env["owner_a"]
    staff_a = env["staff_a"]
    cust = env["cust_a"]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        with (
            patch("app.services.dashboard_service.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.services.salon_earnings.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.services.payment_summary.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.services.billing.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.services.appointment.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.models.base.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.models.billing.now_utc", return_value=DEC_13_NOON_UTC),
        ):
            # Bill 1: ₹2,000 PAID CASH on Dec 13, later edited to ₹1,500
            r1 = await ac.post(
                "/api/v1/appointments/frontdesk",
                json={
                    "salon_id": tid,
                    "customer_id": str(cust.id),
                    "start_datetime": DEC_13_NOON_UTC.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(staff_a.id), "price": 2000.0}],
                    "products": [],
                    "payment_type": "CASH",
                    "payment_status": "PAID",
                    "total_amount": 2000.0,
                    "booking_source": "WALK_IN",
                    "idempotency_key": "dec13-edit-1",
                },
            )
            assert r1.status_code == 201, r1.text
            appt1_id = r1.json()["data"]["id"]

            # Bill 2: ₹2,000 PAID UPI on Dec 13, refunded ₹500 (net ₹1,500), then edited down to ₹1,500 PAID
            r2 = await ac.post(
                "/api/v1/appointments/frontdesk",
                json={
                    "salon_id": tid,
                    "customer_id": str(cust.id),
                    "start_datetime": DEC_13_NOON_UTC.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(staff_a.id), "price": 2000.0}],
                    "products": [],
                    "payment_type": "UPI",
                    "payment_status": "PAID",
                    "total_amount": 2000.0,
                    "booking_source": "WALK_IN",
                    "idempotency_key": "dec13-refund-edit-2",
                },
            )
            assert r2.status_code == 201, r2.text
            appt2_id = r2.json()["data"]["id"]
            inv2 = await Invoice.find_one({"appointment_id": appt2_id, "is_deleted": False})
            pmt2 = await Payment.find_one({"invoice_id": str(inv2.id), "is_deleted": False})
            assert inv2 is not None and pmt2 is not None

            ref_res = await ac.post(
                f"/api/v1/billing/payments/{pmt2.id}/refund",
                json={"amount": 500.0, "reason": "Partial adjustment", "idempotency_key": "dec13-ref-500"},
            )
            assert ref_res.status_code == 200, ref_res.text

            # Snapshot PAID payroll for Nov 2026 to verify historical PAID payroll is untouched
            paid_nov_payroll = Payroll(
                tenant_id=tid,
                salon_id=tid,
                employee_id=str(staff_a.id),
                employee_name="Anita Stylist",
                month=11,
                year=2026,
                base_salary=10000.0,
                service_incentive=500.0,
                final_salary=10500.0,
                payment_status="PAID",
                is_locked=True,
                service_incentive_percent=10.0,
            )
            await paid_nov_payroll.insert()

        # On Dec 14, edit BOTH Dec 13 historical bills to ₹1,500
        with (
            patch("app.services.dashboard_service.now_utc", return_value=DEC_14_NOON_UTC),
            patch("app.services.salon_earnings.now_utc", return_value=DEC_14_NOON_UTC),
            patch("app.services.payment_summary.now_utc", return_value=DEC_14_NOON_UTC),
            patch("app.services.billing.now_utc", return_value=DEC_14_NOON_UTC),
            patch("app.services.appointment.now_utc", return_value=DEC_14_NOON_UTC),
        ):
            e1 = await ac.put(
                f"/api/v1/appointments/{appt1_id}",
                json={
                    "salon_id": tid,
                    "customer_id": str(cust.id),
                    "start_datetime": DEC_13_NOON_UTC.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(staff_a.id), "price": 1500.0}],
                    "products": [],
                    "payment_type": "CASH",
                    "payment_status": "PAID",
                    "total_amount": 1500.0,
                    "idempotency_key": "dec14-hist-edit-1",
                },
            )
            assert e1.status_code == 200, e1.text

            e2 = await ac.put(
                f"/api/v1/appointments/{appt2_id}",
                json={
                    "salon_id": tid,
                    "customer_id": str(cust.id),
                    "start_datetime": DEC_13_NOON_UTC.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(staff_a.id), "price": 1500.0}],
                    "products": [],
                    "payment_type": "UPI",
                    "payment_status": "PAID",
                    "total_amount": 1500.0,
                    "idempotency_key": "dec14-hist-edit-2",
                },
            )
            assert e2.status_code == 200, e2.text

            # Dec 14 Today's Revenue MUST be ₹0.00; Dec 13 Revenue MUST be ₹3,000.00 (1500 + 1500)
            dash_14 = (await ac.get("/api/v1/dashboard")).json()["data"]
            kpis_14 = {k["key"]: _parse_inr(k["value"]) for k in dash_14["kpis"] if k["key"] in {"today_revenue", "monthly_revenue"}}
            assert kpis_14["today_revenue"] == pytest.approx(0.0)
            assert kpis_14["monthly_revenue"] == pytest.approx(3000.0)

            rev_13 = (await ac.get("/api/v1/dashboard/revenue?date=2026-12-13")).json()["data"]
            assert rev_13["revenue"] == pytest.approx(3000.0)

            # Billing History, Salon Earnings, and Payment Summary all reconcile to ₹3,000.00
            bills_dec = (await ac.get(f"/api/v1/billing/bills?salon_id={tid}&month=12&year=2026")).json()["data"]
            assert bills_dec["totals"]["total_amount"] == pytest.approx(3000.0)
            assert bills_dec["totals"]["total_paid"] == pytest.approx(3000.0)

            salon_rep = (await ac.get("/api/v1/my-earnings/salon/report?month=12&year=2026&period=monthly")).json()["data"]
            assert salon_rep["summary"]["total_revenue"] == pytest.approx(3000.0)
            assert salon_rep["summary"]["payment_collections"]["total"] == pytest.approx(3000.0)

            pay_sum_14 = await compute_salon_payment_summary(tid, now=DEC_14_NOON_UTC)
            assert pay_sum_14.today.total == pytest.approx(0.0)
            assert pay_sum_14.monthly.total == pytest.approx(3000.0)

            # Paid Nov payroll unchanged
            await paid_nov_payroll.sync()
            assert paid_nov_payroll.final_salary == pytest.approx(10500.0)
            assert paid_nov_payroll.service_incentive == pytest.approx(500.0)


@pytest.mark.asyncio
async def test_legacy_paid_invoice_edited_later_preserves_payment_date(reg_env):
    """
    Covers:
    - 8) Historical paid invoice without Payment rows edited on a later day
         must preserve its historical business date for the backfilled Payment record.
    """
    env = reg_env
    tid = env["tid_a"]
    cust = env["cust_a"]

    appt = Appointment(
        tenant_id=tid,
        salon_id=tid,
        customer_id=str(cust.id),
        staff_id=str(env["staff_a"].id),
        appointment_date="2026-12-13",
        appointment_time="15:00",
        start_datetime=DEC_13_NOON_UTC,
        end_datetime=DEC_13_NOON_UTC + timedelta(minutes=30),
        services=[],
        total_price=2000.0,
        status="COMPLETED",
        payment_type="CASH",
        payment_status="PAID",
        paid_amount=2000.0,
        created_at=DEC_13_NOON_UTC,
    )
    await appt.insert()
    inv = Invoice(
        tenant_id=tid,
        salon_id=tid,
        customer_id=str(cust.id),
        appointment_id=str(appt.id),
        invoice_number="INV-LEG-DEC13",
        status="FINALIZED",
        payment_status="PAID",
        payment_method="CASH",
        items=[
            InvoiceItem(
                item_type="SERVICE",
                item_id=str(env["svc_cut"].id),
                name="Haircut",
                quantity=1,
                unit_price=2000.0,
                staff_id=str(env["staff_a"].id),
                staff_name="Anita Stylist",
            )
        ],
        subtotal=2000.0,
        total_amount=2000.0,
        paid_amount=2000.0,
        remaining_amount=0.0,
        created_at=DEC_13_NOON_UTC,
        finalized_at=DEC_13_NOON_UTC,
    )
    await inv.insert()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        with (
            patch("app.services.dashboard_service.now_utc", return_value=DEC_14_NOON_UTC),
            patch("app.services.payment_summary.now_utc", return_value=DEC_14_NOON_UTC),
            patch("app.services.billing.now_utc", return_value=DEC_14_NOON_UTC),
        ):
            r_edit = await ac.put(
                f"/api/v1/appointments/{appt.id}",
                json={
                    "salon_id": tid,
                    "customer_id": str(cust.id),
                    "start_datetime": DEC_13_NOON_UTC.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(env["staff_a"].id), "price": 1500.0}],
                    "products": [],
                    "payment_type": "CASH",
                    "payment_status": "PAID",
                    "total_amount": 1500.0,
                },
            )
            assert r_edit.status_code == 200, r_edit.text

            pay_sum_14 = await compute_salon_payment_summary(tid, now=DEC_14_NOON_UTC)
            assert pay_sum_14.today.total == pytest.approx(0.0)
            assert pay_sum_14.monthly.total == pytest.approx(1500.0)

            pay_sum_13 = await compute_salon_payment_summary(tid, now=DEC_13_NOON_UTC)
            assert pay_sum_13.today.total == pytest.approx(1500.0)

            rev_13 = (await ac.get("/api/v1/dashboard/revenue?date=2026-12-13")).json()["data"]
            assert rev_13["revenue"] == pytest.approx(1500.0)


@pytest.mark.asyncio
async def test_dec13_partial_split_refunds_cancelled_midnight_and_duplicate_prevention(reg_env):
    """
    Covers:
    - 3) Partial payment
    - 4) Split payment
    - 5) Partial and full refunds (including status='REFUNDED' with refunded_amount=0)
    - 6) Cancelled appointment (both VOIDED and orphan non-VOIDED excluded from totals)
    - 7) Invoices finalized near midnight IST (00:05 IST and 23:55 IST)
    - 9) Duplicate payment prevention
    """
    env = reg_env
    tid = env["tid_a"]
    cust = env["cust_a"]
    staff_a = env["staff_a"]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        with (
            patch("app.services.dashboard_service.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.services.salon_earnings.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.services.payment_summary.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.services.billing.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.services.appointment.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.models.base.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.models.billing.now_utc", return_value=DEC_13_NOON_UTC),
        ):
            # A) Partial payment: ₹1,000 invoice, ₹400 CASH paid -> counts ₹400
            r_part = await ac.post(
                "/api/v1/appointments/frontdesk",
                json={
                    "salon_id": tid,
                    "customer_id": str(cust.id),
                    "start_datetime": DEC_13_NOON_UTC.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(staff_a.id), "price": 1000.0}],
                    "products": [],
                    "payment_type": "CASH",
                    "payment_status": "PARTIALLY_PAID",
                    "paid_amount": 400.0,
                    "total_amount": 1000.0,
                    "booking_source": "WALK_IN",
                    "idempotency_key": "dec13-partial",
                },
            )
            assert r_part.status_code == 201

            # B) Split payment: ₹1,200 (₹700 CASH + ₹500 UPI) + idempotent retry -> counts ₹1,200 once!
            split_payload = {
                "salon_id": tid,
                "customer_id": str(cust.id),
                "start_datetime": DEC_13_NOON_UTC.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(staff_a.id), "price": 1200.0}],
                "products": [],
                "payment_type": "SPLIT",
                "payment_status": "PAID",
                "payments": [{"method": "CASH", "amount": 700.0}, {"method": "UPI", "amount": 500.0}],
                "total_amount": 1200.0,
                "booking_source": "WALK_IN",
                "idempotency_key": "dec13-split-dup",
            }
            r_sp1 = await ac.post("/api/v1/appointments/frontdesk", json=split_payload)
            r_sp2 = await ac.post("/api/v1/appointments/frontdesk", json=split_payload)
            assert r_sp1.status_code == 201
            assert r_sp2.status_code == 201
            assert r_sp1.json()["data"]["id"] == r_sp2.json()["data"]["id"]

            # C) Partial refund ₹300 on ₹1,000 -> net ₹700
            r_pr = await ac.post(
                "/api/v1/appointments/frontdesk",
                json={
                    "salon_id": tid,
                    "customer_id": str(cust.id),
                    "start_datetime": DEC_13_NOON_UTC.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(staff_a.id), "price": 1000.0}],
                    "products": [],
                    "payment_type": "CARD",
                    "payment_status": "PAID",
                    "total_amount": 1000.0,
                    "booking_source": "WALK_IN",
                    "idempotency_key": "dec13-partref",
                },
            )
            assert r_pr.status_code == 201
            pr_inv = await Invoice.find_one({"appointment_id": r_pr.json()["data"]["id"], "is_deleted": False})
            pr_pmt = await Payment.find_one({"invoice_id": str(pr_inv.id), "is_deleted": False})
            await ac.post(
                f"/api/v1/billing/payments/{pr_pmt.id}/refund",
                json={"amount": 300.0, "reason": "Partial", "idempotency_key": "ref-300"},
            )

            # D) Full refund (₹800) via API -> net ₹0
            r_fr = await ac.post(
                "/api/v1/appointments/frontdesk",
                json={
                    "salon_id": tid,
                    "customer_id": str(cust.id),
                    "start_datetime": DEC_13_NOON_UTC.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(staff_a.id), "price": 800.0}],
                    "products": [],
                    "payment_type": "UPI",
                    "payment_status": "PAID",
                    "total_amount": 800.0,
                    "booking_source": "WALK_IN",
                    "idempotency_key": "dec13-fullref",
                },
            )
            assert r_fr.status_code == 201
            fr_inv = await Invoice.find_one({"appointment_id": r_fr.json()["data"]["id"], "is_deleted": False})
            fr_pmt = await Payment.find_one({"invoice_id": str(fr_inv.id), "is_deleted": False})
            await ac.post(
                f"/api/v1/billing/payments/{fr_pmt.id}/refund",
                json={"amount": 800.0, "reason": "Full", "idempotency_key": "ref-800"},
            )

            # E) Legacy REFUNDED payment with refunded_amount=0.0 -> must count ₹0!
            leg_ref_inv = Invoice(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(cust.id),
                invoice_number="INV-LEG-REF0",
                status="FINALIZED",
                payment_status="PARTIALLY_PAID",
                payment_method="CASH",
                items=[InvoiceItem(item_type="SERVICE", item_id=str(env["svc_cut"].id), name="Haircut", quantity=1, unit_price=500.0, staff_id=str(staff_a.id))],
                subtotal=500.0,
                total_amount=500.0,
                paid_amount=0.0,
                remaining_amount=500.0,
                created_at=DEC_13_NOON_UTC,
                finalized_at=DEC_13_NOON_UTC,
            )
            await leg_ref_inv.insert()
            await Payment(
                tenant_id=tid,
                salon_id=tid,
                invoice_id=str(leg_ref_inv.id),
                amount=500.0,
                payment_method="CASH",
                status="REFUNDED",
                refunded_amount=0.0,
                payment_date=DEC_13_NOON_UTC,
            ).insert()

            # F) Cancelled appointment (normal cancellation + orphan non-VOIDED invoice with CANCELLED appt) -> ₹0
            r_canc = await ac.post(
                "/api/v1/appointments/frontdesk",
                json={
                    "salon_id": tid,
                    "customer_id": str(cust.id),
                    "start_datetime": DEC_13_NOON_UTC.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_root"].id), "staff_id": str(staff_a.id), "price": 900.0}],
                    "products": [],
                    "payment_type": "CASH",
                    "payment_status": "PAID",
                    "total_amount": 900.0,
                    "booking_source": "WALK_IN",
                    "idempotency_key": "dec13-cancel",
                },
            )
            assert r_canc.status_code == 201
            await ac.put(
                f"/api/v1/appointments/{r_canc.json()['data']['id']}/status",
                json={"status": "CANCELLED", "reason": "No show"},
            )

            orphan_appt = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(cust.id),
                staff_id=str(staff_a.id),
                appointment_date="2026-12-13",
                appointment_time="18:00",
                start_datetime=DEC_13_NOON_UTC,
                end_datetime=DEC_13_NOON_UTC + timedelta(minutes=30),
                services=[],
                total_price=600.0,
                status="CANCELLED",
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=600.0,
            )
            await orphan_appt.insert()
            orphan_inv = Invoice(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(cust.id),
                appointment_id=str(orphan_appt.id),
                invoice_number="INV-ORPHAN-CANC",
                status="FINALIZED",
                payment_status="PAID",
                payment_method="CASH",
                items=[InvoiceItem(item_type="SERVICE", item_id=str(env["svc_cut"].id), name="Haircut", quantity=1, unit_price=600.0)],
                subtotal=600.0,
                total_amount=600.0,
                paid_amount=600.0,
                remaining_amount=0.0,
                created_at=DEC_13_NOON_UTC,
                finalized_at=DEC_13_NOON_UTC,
            )
            await orphan_inv.insert()

            # G) Midnight IST boundary invoices:
            #    2026-12-13 00:05 IST (= 2026-12-12 18:35 UTC) -> ₹300 MUST count on Dec 13
            #    2026-12-13 23:55 IST (= 2026-12-13 18:25 UTC) -> ₹200 MUST count on Dec 13
            #    2026-12-14 00:05 IST (= 2026-12-13 18:35 UTC) -> ₹999 MUST NOT count on Dec 13
            for inv_num, dt_ist, amt in [
                ("INV-MID-EARLY", datetime(2026, 12, 13, 0, 5, tzinfo=IST), 300.0),
                ("INV-MID-LATE", datetime(2026, 12, 13, 23, 55, tzinfo=IST), 200.0),
                ("INV-NEXT-DAY", datetime(2026, 12, 14, 0, 5, tzinfo=IST), 999.0),
            ]:
                dt_utc = dt_ist.astimezone(timezone.utc)
                m_inv = Invoice(
                    tenant_id=tid,
                    salon_id=tid,
                    customer_id=str(cust.id),
                    invoice_number=inv_num,
                    status="FINALIZED",
                    payment_status="PAID",
                    payment_method="UPI",
                    items=[InvoiceItem(item_type="SERVICE", item_id=str(env["svc_cut"].id), name="Haircut", quantity=1, unit_price=amt)],
                    subtotal=amt,
                    total_amount=amt,
                    paid_amount=amt,
                    remaining_amount=0.0,
                    created_at=dt_utc,
                    finalized_at=dt_utc,
                )
                await m_inv.insert()
                await Payment(
                    tenant_id=tid,
                    salon_id=tid,
                    invoice_id=str(m_inv.id),
                    amount=amt,
                    payment_method="UPI",
                    status="SUCCESSFUL",
                    payment_date=dt_utc,
                ).insert()

            # H) Duplicate Payment rows on one invoice + refund of duplicate -> net ₹500
            dup_inv = Invoice(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(cust.id),
                invoice_number="INV-DUP-REF",
                status="FINALIZED",
                payment_status="PAID",
                payment_method="CASH",
                items=[InvoiceItem(item_type="SERVICE", item_id=str(env["svc_cut"].id), name="Haircut", quantity=1, unit_price=500.0)],
                subtotal=500.0,
                total_amount=500.0,
                paid_amount=500.0,
                remaining_amount=0.0,
                created_at=DEC_13_NOON_UTC,
                finalized_at=DEC_13_NOON_UTC,
            )
            await dup_inv.insert()
            await Payment(
                tenant_id=tid, salon_id=tid, invoice_id=str(dup_inv.id),
                amount=500.0, payment_method="CASH", status="SUCCESSFUL",
                refunded_amount=0.0, payment_date=DEC_13_NOON_UTC,
            ).insert()
            await Payment(
                tenant_id=tid, salon_id=tid, invoice_id=str(dup_inv.id),
                amount=500.0, payment_method="CASH", status="SUCCESSFUL",
                refunded_amount=500.0, payment_date=DEC_13_NOON_UTC,
            ).insert()

            # Expected Dec 13 total:
            # 400 (partial) + 1200 (split) + 700 (partial refund) + 0 (full refund)
            # + 0 (legacy REFUNDED) + 0 (cancelled) + 0 (orphan cancelled)
            # + 300 (00:05 IST) + 200 (23:55 IST) + 500 (dup+refund) = ₹3,300.00
            expected_dec13 = 3300.0

            dash_13 = (await ac.get("/api/v1/dashboard")).json()["data"]
            kpis_13 = {k["key"]: _parse_inr(k["value"]) for k in dash_13["kpis"] if k["key"] in {"today_revenue", "monthly_revenue"}}
            assert kpis_13["today_revenue"] == pytest.approx(expected_dec13)
            assert kpis_13["monthly_revenue"] == pytest.approx(expected_dec13 + 999.0)

            pay_sum_13 = await compute_salon_payment_summary(tid, now=DEC_13_NOON_UTC)
            assert pay_sum_13.today.total == pytest.approx(expected_dec13)

            salon_rep_13 = (await ac.get("/api/v1/my-earnings/salon/report?period=daily")).json()["data"]
            assert salon_rep_13["summary"]["total_revenue"] == pytest.approx(expected_dec13)

            bills_dec = (await ac.get(f"/api/v1/billing/bills?salon_id={tid}&month=12&year=2026")).json()["data"]
            assert bills_dec["totals"]["total_paid"] == pytest.approx(expected_dec13 + 999.0)


@pytest.mark.asyncio
async def test_multi_branch_and_multi_tenant_isolation(reg_env):
    """
    Covers:
    - 10) Multiple branches and tenants:
      - Tenant A (Branch A1 + Branch A2) vs Tenant B
      - Branch Manager A1 sees only Branch A1
      - Owner A sees consolidated A1 + A2, or filtered to A1/A2
      - Super Admin can scope to Tenant A, Branch A2, or Tenant B
      - Cross-tenant access blocked (403)
    """
    env = reg_env
    tid_a, tid_b = env["tid_a"], env["tid_b"]
    b1, b2 = env["branch_a1"], env["branch_a2"]

    for salon_scope, tenant_scope, cust_id, inv_no, amt in [
        (b1, tid_a, str(env["cust_a"].id), "INV-A1", 1100.0),
        (b2, tid_a, str(env["cust_a"].id), "INV-A2", 2200.0),
        (tid_b, tid_b, str(env["cust_b"].id), "INV-B1", 4400.0),
    ]:
        inv = Invoice(
            tenant_id=tenant_scope,
            salon_id=salon_scope,
            customer_id=cust_id,
            invoice_number=inv_no,
            status="FINALIZED",
            payment_status="PAID",
            payment_method="CASH",
            items=[InvoiceItem(item_type="SERVICE", item_id=str(env["svc_cut"].id), name="Haircut", quantity=1, unit_price=amt)],
            subtotal=amt,
            total_amount=amt,
            paid_amount=amt,
            remaining_amount=0.0,
            created_at=DEC_13_NOON_UTC,
            finalized_at=DEC_13_NOON_UTC,
        )
        await inv.insert()
        await Payment(
            tenant_id=tenant_scope,
            salon_id=salon_scope,
            invoice_id=str(inv.id),
            amount=amt,
            payment_method="CASH",
            status="SUCCESSFUL",
            payment_date=DEC_13_NOON_UTC,
        ).insert()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        with (
            patch("app.services.dashboard_service.now_utc", return_value=DEC_13_NOON_UTC),
            patch("app.services.payment_summary.now_utc", return_value=DEC_13_NOON_UTC),
        ):
            # Owner A consolidated = 1100 + 2200 = 3300; scoped to B2 = 2200; cross-tenant B = 403
            env["set_actor"](env["owner_a"])
            d_owner_all = (await ac.get("/api/v1/dashboard")).json()["data"]
            assert _parse_inr(next(k["value"] for k in d_owner_all["kpis"] if k["key"] == "today_revenue")) == pytest.approx(3300.0)
            d_owner_b2 = (await ac.get(f"/api/v1/dashboard?salonId={b2}")).json()["data"]
            assert _parse_inr(next(k["value"] for k in d_owner_b2["kpis"] if k["key"] == "today_revenue")) == pytest.approx(2200.0)
            assert (await ac.get(f"/api/v1/dashboard/revenue?date=2026-12-13&salonId={tid_b}")).status_code == 403

            # Manager A1 locked to Branch A1 = 1100 even if requesting B2
            env["set_actor"](env["mgr_a1"])
            d_mgr = (await ac.get(f"/api/v1/dashboard?salonId={b2}")).json()["data"]
            assert _parse_inr(next(k["value"] for k in d_mgr["kpis"] if k["key"] == "today_revenue")) == pytest.approx(1100.0)

            # Super Admin: all = 7700, Tenant A = 3300, Branch A2 = 2200, Tenant B = 4400
            env["set_actor"](env["super_admin"])
            assert (await ac.get("/api/v1/dashboard/revenue?date=2026-12-13")).json()["data"]["revenue"] == pytest.approx(7700.0)
            assert (await ac.get(f"/api/v1/dashboard/revenue?date=2026-12-13&salonId={tid_a}")).json()["data"]["revenue"] == pytest.approx(3300.0)
            assert (await ac.get(f"/api/v1/dashboard/revenue?date=2026-12-13&salonId={b2}")).json()["data"]["revenue"] == pytest.approx(2200.0)
            assert (await ac.get(f"/api/v1/dashboard/revenue?date=2026-12-13&salonId={tid_b}")).json()["data"]["revenue"] == pytest.approx(4400.0)


@pytest.mark.asyncio
async def test_incentive_ratio_unit_consistency():
    """Direct unit verification of IncentiveCalculationService.calculate_ratios."""
    # Paid 2000, refunded 500, edited down to 1500 -> net ratio must be 1.0 (not 0.666667)
    _, _, net_ratio = IncentiveCalculationService.calculate_ratios(
        total_amount=1500.0,
        paid_amount=1500.0,
        payment_status="PAID",
        total_refunded=500.0,
        gross_paid=2000.0,
    )
    assert net_ratio == pytest.approx(1.0)
