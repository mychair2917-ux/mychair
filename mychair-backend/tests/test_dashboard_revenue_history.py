"""
Tests for Date-Wise Today's Revenue History on Dashboard.

Covers:
1. Today's revenue matches existing dashboard calculation.
2. Previous day's revenue is accurate.
3. Custom historical date selection (including prior months).
4. Date with no bills returns 0.0 / "0.00".
5. Super Admin aggregates revenue across all salons (and supports optional salonId filter).
6. Salon Owner sees only their own salon's revenue.
7. Cross-salon data access and unauthorized roles (employee, manager, salon_admin) are prevented.
8. Split payments are counted accurately without double-counting.
9. Cancelled, voided, draft, partially refunded, and fully refunded bills follow existing rules.
10. Future and invalid dates are rejected.
11. Timezone boundaries (IST + configured non-IST salon timezone) are handled accurately.
12. Existing dashboard metrics remain unaffected when viewing historical revenue.
"""

from __future__ import annotations

import sys
import types
from datetime import datetime, timezone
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
from app.api.v1.endpoints import dashboard
from app.auth.module_permission_registry import default_permissions_for_role
from app.auth.rbac_config import (
    ROLE_EMPLOYEE,
    ROLE_SALON_ADMIN,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
)
from app.core import tenant_context
from app.core.exceptions import SalonERPException
from app.db.connection import BEANIE_MODELS
from app.middleware.tenant import TenantMiddleware
from app.models.appointment import Appointment
from app.models.billing import Invoice, InvoiceItem, Payment
from app.models.customer import Customer
from app.models.salon import Salon
from app.models.tenant import Tenant
from app.models.user import User

IST = ZoneInfo("Asia/Kolkata")
FIXED_NOW_IST = datetime(2026, 12, 14, 14, 0, 0, tzinfo=IST)
FIXED_NOW_UTC = FIXED_NOW_IST.astimezone(timezone.utc)


def _build_test_app() -> FastAPI:
    test_app = FastAPI()
    test_app.add_middleware(TenantMiddleware)

    @test_app.exception_handler(SalonERPException)
    async def salon_erp_exception_handler(request: Request, exc: SalonERPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "success": False,
                "message": exc.detail if isinstance(exc.detail, str) else str(exc.detail),
                "data": None,
                "errors": None,
            },
        )

    test_app.include_router(dashboard.router, prefix="/api/v1/dashboard")
    return test_app


app = _build_test_app()


def _parse_inr(value: str) -> float:
    return float(str(value).replace(",", "").strip())


async def _seed_invoice_with_payments(
    *,
    tenant_id: str,
    customer_id: str,
    invoice_number: str,
    finalized_utc: datetime,
    total_amount: float,
    payments: list[tuple[str, float, str, float]],
    invoice_status: str = "FINALIZED",
    payment_status: str = "PAID",
    appointment_status: str | None = "COMPLETED",
    appointment_deleted: bool = False,
    tip_amount: float = 0.0,
) -> Invoice:
    appt_id: str | None = None
    if appointment_status is not None:
        appt = Appointment(
            tenant_id=tenant_id,
            salon_id=tenant_id,
            customer_id=customer_id,
            staff_id=str(ObjectId()),
            appointment_date=finalized_utc.astimezone(IST).strftime("%Y-%m-%d"),
            appointment_time="11:00",
            start_datetime=finalized_utc,
            end_datetime=finalized_utc,
            services=[],
            total_price=total_amount,
            status=appointment_status,
            payment_type="CASH",
            payment_status=payment_status,
            paid_amount=max(total_amount - sum(p[3] for p in payments), 0.0),
            is_deleted=appointment_deleted,
        )
        await appt.insert()
        appt_id = str(appt.id)

    net_collected = round(
        sum(max(amt - ref, 0.0) for _, amt, st, ref in payments if st not in {"FAILED", "CANCELLED", "VOIDED", "REVERSED"}),
        2,
    )
    inv = Invoice(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        customer_id=customer_id,
        appointment_id=appt_id,
        invoice_number=invoice_number,
        status=invoice_status,
        payment_status=payment_status,
        payment_method="SPLIT" if len(payments) > 1 else (payments[0][0] if payments else "CASH"),
        items=[
            InvoiceItem(
                item_type="SERVICE",
                item_id=str(ObjectId()),
                name="Hair Styling",
                quantity=1,
                unit_price=round(total_amount - tip_amount, 2),
                discount=0.0,
                tax_rate=0.0,
                staff_id=str(ObjectId()),
                staff_name="Stylist",
            )
        ],
        subtotal=round(total_amount - tip_amount, 2),
        tax_amount=0.0,
        discount_amount=0.0,
        tip_amount=tip_amount,
        total_amount=total_amount,
        paid_amount=net_collected,
        remaining_amount=max(round(total_amount - net_collected, 2), 0.0),
        created_at=finalized_utc,
        finalized_at=finalized_utc if invoice_status != "DRAFT" else None,
    )
    await inv.insert()

    for idx, (method, amount, p_status, refunded_amt) in enumerate(payments, start=1):
        await Payment(
            tenant_id=tenant_id,
            salon_id=tenant_id,
            invoice_id=str(inv.id),
            amount=amount,
            payment_method=method,
            status=p_status,
            installment_number=idx,
            refunded_amount=refunded_amt,
            payment_date=finalized_utc,
            created_at=finalized_utc,
        ).insert()

    return inv


@pytest.fixture
async def rev_env():
    client = AsyncMongoMockClient()
    db = client["mychair_test_dashboard_revenue_history"]
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    salon_a_oid = ObjectId("607f1f77bcf86cd799439101")
    salon_b_oid = ObjectId("607f1f77bcf86cd799439102")
    tid_a = str(salon_a_oid)
    tid_b = str(salon_b_oid)

    await Tenant(
        id=salon_a_oid,
        name="Salon Alpha",
        slug="salon-alpha",
        owner_email="owner.a@test.com",
        timezone="Asia/Kolkata",
        currency="INR",
    ).insert()
    await Salon(
        id=salon_a_oid,
        tenant_id=tid_a,
        name="Salon Alpha",
        phone="9111111111",
        timezone="Asia/Kolkata",
    ).insert()

    await Tenant(
        id=salon_b_oid,
        name="Salon Beta",
        slug="salon-beta",
        owner_email="owner.b@test.com",
        timezone="Asia/Kolkata",
        currency="INR",
    ).insert()
    await Salon(
        id=salon_b_oid,
        tenant_id=tid_b,
        name="Salon Beta",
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
    await super_admin.insert()

    owner_a = User(
        email="owner.a@test.com",
        hashed_password="x",
        role=ROLE_SALON_OWNER,
        tenant_id=tid_a,
        first_name="Alice",
        last_name="Owner",
    )
    await owner_a.insert()

    owner_b = User(
        email="owner.b@test.com",
        hashed_password="x",
        role=ROLE_SALON_OWNER,
        tenant_id=tid_b,
        first_name="Bob",
        last_name="Owner",
    )
    await owner_b.insert()

    salon_admin_a = User(
        email="admin.a@test.com",
        hashed_password="x",
        role=ROLE_SALON_ADMIN,
        tenant_id=tid_a,
        first_name="Amy",
        last_name="Admin",
    )
    await salon_admin_a.insert()

    manager_a = User(
        email="mgr.a@test.com",
        hashed_password="x",
        role=ROLE_SALON_MANAGER,
        tenant_id=tid_a,
        first_name="Max",
        last_name="Manager",
    )
    await manager_a.insert()

    employee_a = User(
        email="emp.a@test.com",
        hashed_password="x",
        role=ROLE_EMPLOYEE,
        tenant_id=tid_a,
        first_name="Eve",
        last_name="Staff",
    )
    await employee_a.insert()

    cust_a = Customer(
        tenant_id=tid_a,
        first_name="Client",
        last_name="Alpha",
        phone="9800000001",
    )
    await cust_a.insert()

    cust_b = Customer(
        tenant_id=tid_b,
        first_name="Client",
        last_name="Beta",
        phone="9800000002",
    )
    await cust_b.insert()

    # Seed Today (2026-12-14 IST):
    # - Salon A: ₹2,500 CASH + ₹500 Cancelled (excluded) + ₹400 DRAFT (excluded)
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-DEC14-1",
        finalized_utc=datetime(2026, 12, 14, 11, 0, tzinfo=IST).astimezone(timezone.utc),
        total_amount=2500.0,
        payments=[("CASH", 2500.0, "SUCCESSFUL", 0.0)],
    )
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-DEC14-CANCELLED",
        finalized_utc=datetime(2026, 12, 14, 12, 0, tzinfo=IST).astimezone(timezone.utc),
        total_amount=500.0,
        payments=[("CASH", 500.0, "SUCCESSFUL", 0.0)],
        appointment_status="CANCELLED",
    )
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-DEC14-DRAFT",
        finalized_utc=datetime(2026, 12, 14, 12, 30, tzinfo=IST).astimezone(timezone.utc),
        total_amount=400.0,
        payments=[],
        invoice_status="DRAFT",
        payment_status="PENDING",
    )

    # - Salon B today (2026-12-14 IST): ₹1,000 UPI
    await _seed_invoice_with_payments(
        tenant_id=tid_b,
        customer_id=str(cust_b.id),
        invoice_number="INV-B-DEC14-1",
        finalized_utc=datetime(2026, 12, 14, 10, 30, tzinfo=IST).astimezone(timezone.utc),
        total_amount=1000.0,
        payments=[("UPI", 1000.0, "SUCCESSFUL", 0.0)],
    )

    # Seed Yesterday (2026-12-13 IST):
    # - Salon A: Split payment ₹1,200 (₹700 CASH + ₹500 UPI) -> must count ₹1,200 once
    # - Salon A: Partial refund ₹300 on ₹1,000 invoice -> net ₹700
    # - Salon A: Full refund ₹800 on ₹800 invoice -> net ₹0
    # - Salon A: VOIDED invoice ₹900 -> net ₹0
    # - Salon A: Boundary at 2026-12-13 00:15 IST (= 2026-12-12 18:45 UTC) -> ₹600 MUST count in Dec 13, NOT Dec 12!
    # - Salon A: Boundary at 2026-12-13 23:45 IST (= 2026-12-13 18:15 UTC) -> ₹400 MUST count in Dec 13, NOT Dec 14!
    #   Salon A Dec 13 total = 1200 + 700 + 0 + 0 + 600 + 400 = 2900.0
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-DEC13-SPLIT",
        finalized_utc=datetime(2026, 12, 13, 15, 0, tzinfo=IST).astimezone(timezone.utc),
        total_amount=1200.0,
        payments=[("CASH", 700.0, "SUCCESSFUL", 0.0), ("UPI", 500.0, "SUCCESSFUL", 0.0)],
    )
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-DEC13-PARTREF",
        finalized_utc=datetime(2026, 12, 13, 16, 0, tzinfo=IST).astimezone(timezone.utc),
        total_amount=1000.0,
        payments=[("UPI", 1000.0, "SUCCESSFUL", 300.0)],
        payment_status="PARTIALLY_PAID",
    )
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-DEC13-FULLREF",
        finalized_utc=datetime(2026, 12, 13, 17, 0, tzinfo=IST).astimezone(timezone.utc),
        total_amount=800.0,
        payments=[("CARD", 800.0, "REFUNDED", 800.0)],
        payment_status="PENDING",
    )
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-DEC13-VOID",
        finalized_utc=datetime(2026, 12, 13, 17, 30, tzinfo=IST).astimezone(timezone.utc),
        total_amount=900.0,
        payments=[("CASH", 900.0, "VOIDED", 0.0)],
        invoice_status="VOIDED",
    )
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-DEC13-EARLY",
        finalized_utc=datetime(2026, 12, 13, 0, 15, tzinfo=IST).astimezone(timezone.utc),
        total_amount=600.0,
        payments=[("CASH", 600.0, "SUCCESSFUL", 0.0)],
    )
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-DEC13-LATE",
        finalized_utc=datetime(2026, 12, 13, 23, 45, tzinfo=IST).astimezone(timezone.utc),
        total_amount=400.0,
        payments=[("UPI", 400.0, "SUCCESSFUL", 0.0)],
    )

    # - Salon B yesterday (2026-12-13 IST): ₹1,500
    await _seed_invoice_with_payments(
        tenant_id=tid_b,
        customer_id=str(cust_b.id),
        invoice_number="INV-B-DEC13-1",
        finalized_utc=datetime(2026, 12, 13, 13, 0, tzinfo=IST).astimezone(timezone.utc),
        total_amount=1500.0,
        payments=[("CARD", 1500.0, "SUCCESSFUL", 0.0)],
    )

    # Seed custom prior-month historical date (2026-11-15 IST):
    # - Salon A: ₹3,100
    # - Salon B: ₹900
    await _seed_invoice_with_payments(
        tenant_id=tid_a,
        customer_id=str(cust_a.id),
        invoice_number="INV-A-NOV15-1",
        finalized_utc=datetime(2026, 11, 15, 14, 0, tzinfo=IST).astimezone(timezone.utc),
        total_amount=3100.0,
        payments=[("CASH", 3100.0, "SUCCESSFUL", 0.0)],
    )
    await _seed_invoice_with_payments(
        tenant_id=tid_b,
        customer_id=str(cust_b.id),
        invoice_number="INV-B-NOV15-1",
        finalized_utc=datetime(2026, 11, 15, 18, 0, tzinfo=IST).astimezone(timezone.utc),
        total_amount=900.0,
        payments=[("UPI", 900.0, "SUCCESSFUL", 0.0)],
    )

    active_actor = {"user": super_admin, "perms": default_permissions_for_role(ROLE_SUPER_ADMIN)}

    app.dependency_overrides[get_current_user] = lambda: active_actor["user"]
    app.dependency_overrides[get_merged_permissions] = lambda: active_actor["perms"]

    def set_actor(u: User, perms=None):
        active_actor["user"] = u
        active_actor["perms"] = perms if perms is not None else default_permissions_for_role(u.role)

    with (
        patch("app.services.dashboard_service.now_utc", return_value=FIXED_NOW_UTC),
        patch("app.services.payment_summary.now_utc", return_value=FIXED_NOW_UTC),
        patch(
            "app.services.plan_service.PlanService.is_feature_enabled_for_tenant",
            new=AsyncMock(return_value=True),
        ),
    ):
        yield {
            "tid_a": tid_a,
            "tid_b": tid_b,
            "super_admin": super_admin,
            "owner_a": owner_a,
            "owner_b": owner_b,
            "salon_admin_a": salon_admin_a,
            "manager_a": manager_a,
            "employee_a": employee_a,
            "cust_a": cust_a,
            "set_actor": set_actor,
        }

    app.dependency_overrides.clear()
    tenant_context.clear_context()


@pytest.mark.asyncio
async def test_super_admin_today_yesterday_historical_empty_and_scoped_salon(rev_env):
    env = rev_env
    env["set_actor"](env["super_admin"])

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # 1) Default Today (2026-12-14): Salon A (2500) + Salon B (1000) = 3500
        dash_today = (await ac.get("/api/v1/dashboard")).json()["data"]
        assert dash_today["can_select_revenue_date"] is True
        assert dash_today["revenue_date"] == "2026-12-14"
        assert dash_today["revenue_today_date"] == "2026-12-14"
        kpis_today = {k["key"]: k for k in dash_today["kpis"]}
        assert kpis_today["today_revenue"]["label"] == "Today's Revenue (All Salons)"
        assert _parse_inr(kpis_today["today_revenue"]["value"]) == pytest.approx(3500.0)

        rev_today = (await ac.get("/api/v1/dashboard/revenue?date=2026-12-14")).json()["data"]
        assert rev_today["revenue"] == pytest.approx(3500.0)
        assert rev_today["formatted_revenue"] == "3,500.00"
        assert rev_today["is_today"] is True
        assert rev_today["scope"] == "all_salons"

        # 2) Previous day (2026-12-13): Salon A (2900 with split/refund/boundary) + Salon B (1500) = 4400
        rev_yest = (await ac.get("/api/v1/dashboard/revenue?date=2026-12-13")).json()["data"]
        assert rev_yest["revenue"] == pytest.approx(4400.0)
        assert rev_yest["is_today"] is False
        assert rev_yest["label"] == "Revenue (All Salons)"

        # Extending /api/v1/dashboard with revenueDate=2026-12-13 updates ONLY today_revenue, preserving monthly_revenue
        dash_yest = (await ac.get("/api/v1/dashboard?revenueDate=2026-12-13")).json()["data"]
        kpis_yest = {k["key"]: k for k in dash_yest["kpis"]}
        assert _parse_inr(kpis_yest["today_revenue"]["value"]) == pytest.approx(4400.0)
        assert kpis_yest["today_revenue"]["label"] == "Revenue (All Salons)"
        assert _parse_inr(kpis_yest["monthly_revenue"]["value"]) == _parse_inr(
            kpis_today["monthly_revenue"]["value"]
        )
        assert kpis_yest["active_appointments"]["value"] == kpis_today["active_appointments"]["value"]

        # 3) Custom historical date from prior month (2026-11-15): Salon A (3100) + Salon B (900) = 4000
        rev_nov = (await ac.get("/api/v1/dashboard/revenue?date=2026-11-15")).json()["data"]
        assert rev_nov["revenue"] == pytest.approx(4000.0)
        dash_nov = (await ac.get("/api/v1/dashboard?revenueDate=2026-11-15")).json()["data"]
        kpis_nov = {k["key"]: k for k in dash_nov["kpis"]}
        assert _parse_inr(kpis_nov["today_revenue"]["value"]) == pytest.approx(4000.0)

        # 4) Empty date (2026-12-12, noting Dec 13 00:15 IST did NOT bleed into Dec 12) -> ₹0
        rev_empty = (await ac.get("/api/v1/dashboard/revenue?date=2026-12-12")).json()["data"]
        assert rev_empty["revenue"] == pytest.approx(0.0)
        assert rev_empty["formatted_revenue"] == "0.00"

        # 5) Super Admin scoped to Salon B only on 2026-12-13 -> 1500
        rev_b = (
            await ac.get(f"/api/v1/dashboard/revenue?date=2026-12-13&salonId={env['tid_b']}")
        ).json()["data"]
        assert rev_b["revenue"] == pytest.approx(1500.0)
        assert rev_b["scope"] == "salon"


@pytest.mark.asyncio
async def test_salon_owner_tenant_isolation_and_cross_salon_blocked(rev_env):
    env = rev_env
    env["set_actor"](env["owner_a"])

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # Owner A sees ONLY Salon A today (2500, not 3500)
        dash_a = (await ac.get("/api/v1/dashboard")).json()["data"]
        assert dash_a["can_select_revenue_date"] is True
        kpis_a = {k["key"]: k for k in dash_a["kpis"]}
        assert kpis_a["today_revenue"]["label"] == "Today's Revenue"
        assert _parse_inr(kpis_a["today_revenue"]["value"]) == pytest.approx(2500.0)

        # Owner A yesterday (2026-12-13) sees ONLY Salon A (2900, not 4400)
        rev_a_yest = (await ac.get("/api/v1/dashboard/revenue?date=2026-12-13")).json()["data"]
        assert rev_a_yest["revenue"] == pytest.approx(2900.0)
        assert rev_a_yest["label"] == "Revenue"

        # Owner A prior month (2026-11-15) sees ONLY Salon A (3100, not 4000)
        rev_a_nov = (await ac.get("/api/v1/dashboard/revenue?date=2026-11-15")).json()["data"]
        assert rev_a_nov["revenue"] == pytest.approx(3100.0)

        # Cross-salon access attempt via salonId query param MUST return 403
        cross_resp = await ac.get(
            f"/api/v1/dashboard/revenue?date=2026-12-13&salonId={env['tid_b']}"
        )
        assert cross_resp.status_code == 403

        cross_dash = await ac.get(
            f"/api/v1/dashboard?revenueDate=2026-12-13&salonId={env['tid_b']}"
        )
        assert cross_dash.status_code == 403

        # Cross-salon access attempt via X-Tenant-ID header MUST NOT switch tenant (still Owner A's 2900)
        hdr_resp = await ac.get(
            "/api/v1/dashboard/revenue?date=2026-12-13",
            headers={"X-Tenant-ID": env["tid_b"]},
        )
        assert hdr_resp.status_code == 200
        assert hdr_resp.json()["data"]["revenue"] == pytest.approx(2900.0)


@pytest.mark.asyncio
async def test_unauthorized_roles_cannot_access_historical_revenue_and_existing_dashboards_intact(rev_env):
    env = rev_env

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        for actor in (env["employee_a"], env["manager_a"], env["salon_admin_a"]):
            env["set_actor"](actor)

            # Normal dashboard continues working untouched with can_select_revenue_date=False
            dash_res = await ac.get("/api/v1/dashboard")
            assert dash_res.status_code == 200
            assert dash_res.json()["data"]["can_select_revenue_date"] is False

            # Direct historical revenue endpoints are rejected with 403
            rev_res = await ac.get("/api/v1/dashboard/revenue?date=2026-12-13")
            assert rev_res.status_code == 403

            dash_hist = await ac.get("/api/v1/dashboard?revenueDate=2026-12-13")
            assert dash_hist.status_code == 403


@pytest.mark.asyncio
async def test_future_and_invalid_dates_rejected(rev_env):
    env = rev_env
    env["set_actor"](env["owner_a"])

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        for bad_url in (
            "/api/v1/dashboard/revenue?date=2026-12-15",
            "/api/v1/dashboard?revenueDate=2026-12-15",
            "/api/v1/dashboard/revenue?date=2027-01-01",
            "/api/v1/dashboard/revenue?date=invalid-date",
            "/api/v1/dashboard/revenue?date=2026-02-30",
        ):
            res = await ac.get(bad_url)
            assert res.status_code == 400


@pytest.mark.asyncio
async def test_configured_salon_timezone_boundaries(rev_env):
    """
    A salon configured with America/New_York (-05:00 in Dec) resolves "today" and
    calendar day boundaries in America/New_York rather than UTC or IST.
    At 2026-12-14 03:30 UTC:
      - In America/New_York: 2026-12-13 22:30 EST (still Dec 13!)
      - In Asia/Kolkata:     2026-12-14 09:00 IST (already Dec 14!)
    """
    env = rev_env
    ny_oid = ObjectId("607f1f77bcf86cd799439199")
    ny_tid = str(ny_oid)
    await Tenant(
        id=ny_oid,
        name="NY Salon",
        slug="ny-salon",
        owner_email="ny@test.com",
        timezone="America/New_York",
        currency="USD",
    ).insert()
    await Salon(
        id=ny_oid,
        tenant_id=ny_tid,
        name="NY Salon",
        phone="9333333333",
        timezone="America/New_York",
    ).insert()
    ny_owner = User(
        email="ny@test.com",
        hashed_password="x",
        role=ROLE_SALON_OWNER,
        tenant_id=ny_tid,
        first_name="NY",
        last_name="Owner",
    )
    await ny_owner.insert()
    ny_cust = Customer(
        tenant_id=ny_tid,
        first_name="NY",
        last_name="Client",
        phone="9800000099",
    )
    await ny_cust.insert()

    # Invoice at 2026-12-14 03:30 UTC (= 2026-12-13 22:30 EST)
    await _seed_invoice_with_payments(
        tenant_id=ny_tid,
        customer_id=str(ny_cust.id),
        invoice_number="INV-NY-DEC13",
        finalized_utc=datetime(2026, 12, 14, 3, 30, tzinfo=timezone.utc),
        total_amount=750.0,
        payments=[("CARD", 750.0, "SUCCESSFUL", 0.0)],
    )

    ny_now_utc = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)  # 2026-12-13 23:00 EST
    env["set_actor"](ny_owner)

    with patch("app.services.dashboard_service.now_utc", return_value=ny_now_utc):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            dash = (await ac.get("/api/v1/dashboard")).json()["data"]
            assert dash["revenue_today_date"] == "2026-12-13"
            assert dash["revenue_timezone"] == "America/New_York"
            kpis = {k["key"]: k for k in dash["kpis"]}
            assert _parse_inr(kpis["today_revenue"]["value"]) == pytest.approx(750.0)

            # 2026-12-14 in NY EST is still a future date at 2026-12-14 04:00 UTC -> rejected!
            future_ny = await ac.get("/api/v1/dashboard/revenue?date=2026-12-14")
            assert future_ny.status_code == 400
