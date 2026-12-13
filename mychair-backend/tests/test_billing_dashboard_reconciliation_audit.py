"""
Comprehensive Production Audit & Reconciliation Suite for MyChair Billing, Dashboard,
Staff Earnings, Incentives, Split Payments, Refunds, Cancellations, and Payroll.

Verifies all 10 required real-world billing edit scenarios and strict mathematical
reconciliation across:
- GET /api/v1/billing/bills (history & totals)
- GET /api/v1/dashboard (Super Admin, Owner/Admin, Manager, Staff)
- GET /api/v1/my-earnings/summary, /salon/report, /salon/transactions
- PayrollService (preview, generate, unpaid live reconciliation, paid immutability)
- compute_salon_payment_summary
- Customer.total_spent & reward points
"""

from __future__ import annotations

import sys
import types
from contextlib import asynccontextmanager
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
else:
    import app.services as _app_services_pkg

    if not hasattr(_app_services_pkg, "plan_service") and "app.services.plan_service" in sys.modules:
        _app_services_pkg.plan_service = sys.modules["app.services.plan_service"]  # type: ignore[attr-defined]

try:
    from app.api.dependencies.feature_lock import require_any_feature_unlocked, require_feature_unlocked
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
from app.auth.rbac_config import ROLE_EMPLOYEE, ROLE_SALON_OWNER, ROLE_SUPER_ADMIN
from app.core import tenant_context
from app.core.exceptions import SalonERPException
from app.db.connection import BEANIE_MODELS
from app.middleware.tenant import TenantMiddleware
from app.models.appointment import Appointment
from app.models.bill import Bill
from app.models.billing import Invoice, InvoiceItem, Payment
from app.models.customer import Customer
from app.models.inventory import InventoryTransaction, ProductInventory
from app.models.payroll import Payroll
from app.models.product import Product
from app.models.reward_settings import RewardSegment, RewardSettings
from app.models.salon import Salon
from app.models.salon_product import SalonProduct
from app.models.salon_service import SalonService
from app.models.service import Service
from app.models.tenant import Tenant
from app.models.user import User
from app.services.billing import BillingService
from app.services.dashboard_service import DashboardService
from app.services.payment_summary import compute_salon_payment_summary
from app.services.payroll import PayrollService
from app.services.salon_earnings import SalonEarningsService

IST = ZoneInfo("Asia/Kolkata")


def _build_audit_app() -> FastAPI:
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

    test_app.include_router(appointments.router, prefix="/api/v1/appointments")
    test_app.include_router(billing.router, prefix="/api/v1/billing")
    test_app.include_router(dashboard.router, prefix="/api/v1/dashboard")
    test_app.include_router(my_earnings.router, prefix="/api/v1/my-earnings")
    return test_app


app = _build_audit_app()


def _parse_inr(value: str) -> float:
    return float(str(value).replace(",", "").strip())


@pytest.fixture
async def audit_env():
    client = AsyncMongoMockClient()
    db = client["mychair_test_reconciliation_audit"]
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    salon_oid = ObjectId("707f1f77bcf86cd799439021")
    tenant_id = str(salon_oid)

    tenant = Tenant(
        id=salon_oid,
        name="Reconcile Salon",
        slug="reconcile-salon",
        owner_email="owner@reconcile.com",
        timezone="Asia/Kolkata",
        currency="INR",
    )
    await tenant.insert()

    salon = Salon(
        id=salon_oid,
        tenant_id=tenant_id,
        name="Reconcile Salon",
        phone="9999999999",
        timezone="Asia/Kolkata",
    )
    await salon.insert()

    owner = User(
        email="owner@reconcile.com",
        hashed_password="x",
        role=ROLE_SALON_OWNER,
        tenant_id=tenant_id,
        first_name="Vikram",
        last_name="Owner",
    )
    await owner.insert()

    staff_a = User(
        email="anita@reconcile.com",
        hashed_password="x",
        role=ROLE_EMPLOYEE,
        tenant_id=tenant_id,
        first_name="Anita",
        last_name="Stylist",
        incentive_base=True,
        service_incentive_percent=10.0,
        product_incentive_percent=5.0,
        salary=10000.0,
    )
    await staff_a.insert()

    staff_b = User(
        email="rohit@reconcile.com",
        hashed_password="x",
        role=ROLE_EMPLOYEE,
        tenant_id=tenant_id,
        first_name="Rohit",
        last_name="Colorist",
        incentive_base=True,
        service_incentive_percent=20.0,
        product_incentive_percent=10.0,
        salary=12000.0,
    )
    await staff_b.insert()

    customer = Customer(
        tenant_id=tenant_id,
        first_name="Meera",
        last_name="Kapoor",
        phone="9876543210",
    )
    await customer.insert()

    await RewardSettings(tenant_id=tenant_id, is_enabled=True, default_points=10).insert()
    await RewardSegment(tenant_id=tenant_id, min_bill_amount=1800.0, reward_points=100).insert()
    await RewardSegment(tenant_id=tenant_id, min_bill_amount=1000.0, reward_points=50).insert()

    svc_cut = Service(
        tenant_id=tenant_id,
        name="Signature Cut",
        category="Hair",
        price=2000.0,
        duration_minutes=45,
        tax_rate=0.0,
    )
    await svc_cut.insert()

    svc_spa = Service(
        tenant_id=tenant_id,
        name="Keratin Spa",
        category="Hair",
        price=900.0,
        duration_minutes=60,
        tax_rate=0.0,
    )
    await svc_spa.insert()

    svc_facial = Service(
        tenant_id=tenant_id,
        name="Gold Facial",
        category="Skin",
        price=500.0,
        duration_minutes=30,
        tax_rate=0.0,
    )
    await svc_facial.insert()

    salon_svc_cut = SalonService(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        service_id=str(svc_cut.id),
        price=2000.0,
    )
    await salon_svc_cut.insert()

    salon_svc_spa = SalonService(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        service_id=str(svc_spa.id),
        price=900.0,
    )
    await salon_svc_spa.insert()

    salon_svc_facial = SalonService(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        service_id=str(svc_facial.id),
        price=500.0,
    )
    await salon_svc_facial.insert()

    prod_serum = Product(
        tenant_id=tenant_id,
        name="Argan Serum",
        category="Haircare",
        price=500.0,
        tax_rate=0.0,
    )
    await prod_serum.insert()

    salon_prod_serum = SalonProduct(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        product_id=str(prod_serum.id),
        price=500.0,
        product_type="SELLING",
        status="ACTIVE",
    )
    await salon_prod_serum.insert()

    await ProductInventory(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        product_id=str(prod_serum.id),
        product_name_snapshot="Argan Serum",
        category="Haircare",
        product_type="SELLING",
        stock_quantity=20,
        min_threshold=2,
        buying_price=200.0,
        selling_price=500.0,
        total_value=4000.0,
    ).insert()
    await InventoryTransaction(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        product_id=str(prod_serum.id),
        type="PURCHASE",
        transaction_type="PURCHASE",
        quantity=20,
        quantity_change=20,
        price=200.0,
        selling_price=500.0,
        unit_cost=200.0,
        stock_before=0,
        stock_after=20,
    ).insert()

    active_actor = {"user": owner, "perms": default_permissions_for_role(ROLE_SALON_OWNER)}

    def _override_user():
        return active_actor["user"]

    def _override_perms():
        return active_actor["perms"]

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_merged_permissions] = _override_perms

    def set_actor(u: User, perms=None):
        active_actor["user"] = u
        active_actor["perms"] = perms if perms is not None else default_permissions_for_role(u.role)

    with (
        patch("app.services.plan_service.PlanService.is_feature_enabled_for_tenant", new=AsyncMock(return_value=True)),
        patch("app.api.v1.endpoints.billing.whatsapp_service.latest_statuses_for_invoices", new=AsyncMock(return_value={})),
        patch("app.api.v1.endpoints.billing.whatsapp_service.latest_status_for_invoice", new=AsyncMock(return_value="pending")),
    ):
        yield {
            "tenant_id": tenant_id,
            "owner": owner,
            "staff_a": staff_a,
            "staff_b": staff_b,
            "customer": customer,
            "svc_cut": svc_cut,
            "svc_spa": svc_spa,
            "svc_facial": svc_facial,
            "salon_svc_cut": salon_svc_cut,
            "salon_svc_spa": salon_svc_spa,
            "salon_svc_facial": salon_svc_facial,
            "prod_serum": prod_serum,
            "salon_prod_serum": salon_prod_serum,
            "set_actor": set_actor,
        }

    app.dependency_overrides.clear()
    tenant_context.clear_context()


async def _assert_full_reconciliation(
    ac: AsyncClient,
    env: dict,
    *,
    month: int,
    year: int,
    expected_today_revenue: float,
    expected_month_revenue: float,
    expected_staff_a_month: float,
    expected_staff_a_inc: float,
    expected_staff_b_month: float,
    expected_staff_b_inc: float,
    expected_month_services_count: int,
) -> None:
    tid = env["tenant_id"]
    owner = env["owner"]
    staff_a = env["staff_a"]
    staff_b = env["staff_b"]

    env["set_actor"](owner)
    dash_res = (await ac.get("/api/v1/dashboard")).json()["data"]
    kpis = {k["key"]: _parse_inr(k["value"]) for k in dash_res["kpis"] if k["key"] in {"today_revenue", "monthly_revenue"}}
    assert kpis["today_revenue"] == pytest.approx(expected_today_revenue)
    assert kpis["monthly_revenue"] == pytest.approx(expected_month_revenue)

    # Trend last point must equal today's revenue
    assert dash_res["revenue_trend"][-1]["value"] == pytest.approx(expected_today_revenue)

    # Billing History totals must match eligible month revenue
    bills_res = (await ac.get(f"/api/v1/billing/bills?salon_id={tid}&month={month}&year={year}")).json()["data"]
    assert bills_res["totals"]["total_paid"] == pytest.approx(expected_month_revenue)

    # Salon Earnings Report must reconcile with Dashboard and Billing History
    salon_rep = (await ac.get(f"/api/v1/my-earnings/salon/report?month={month}&year={year}&period=monthly")).json()["data"]
    assert salon_rep["summary"]["total_revenue"] == pytest.approx(expected_month_revenue)
    assert salon_rep["summary"]["staff_incentives"] == pytest.approx(round(expected_staff_a_inc + expected_staff_b_inc, 2))
    assert salon_rep["summary"]["payment_collections"]["total"] == pytest.approx(expected_month_revenue)

    # Service count across service breakdown = actual eligible services
    total_svcs_performed = sum(row["times_performed"] for row in salon_rep["services"])
    assert total_svcs_performed == expected_month_services_count

    # Payroll preview must reconcile
    preview = await PayrollService().preview_payroll(owner, month=month, year=year)
    by_emp = {item.employee_id: item for item in preview.items}
    assert by_emp[str(staff_a.id)].calculation_log["service_sales_total"] + by_emp[str(staff_a.id)].calculation_log["product_sales_total"] == pytest.approx(expected_staff_a_month)
    assert by_emp[str(staff_a.id)].service_incentive + by_emp[str(staff_a.id)].product_incentive == pytest.approx(expected_staff_a_inc)
    assert by_emp[str(staff_b.id)].calculation_log["service_sales_total"] + by_emp[str(staff_b.id)].calculation_log["product_sales_total"] == pytest.approx(expected_staff_b_month)
    assert by_emp[str(staff_b.id)].service_incentive + by_emp[str(staff_b.id)].product_incentive == pytest.approx(expected_staff_b_inc)

    # Staff A personal view
    env["set_actor"](staff_a)
    me_a = (await ac.get(f"/api/v1/my-earnings/summary?month={month}&year={year}&period=monthly")).json()["data"]
    assert me_a["month_service_value"] + me_a["month_product_value"] == pytest.approx(expected_staff_a_month)
    assert me_a["month_incentives_to_date"] == pytest.approx(expected_staff_a_inc)

    # Staff B personal view
    env["set_actor"](staff_b)
    me_b = (await ac.get(f"/api/v1/my-earnings/summary?month={month}&year={year}&period=monthly")).json()["data"]
    assert me_b["month_service_value"] + me_b["month_product_value"] == pytest.approx(expected_staff_b_month)
    assert me_b["month_incentives_to_date"] == pytest.approx(expected_staff_b_inc)

    env["set_actor"](owner)


@pytest.mark.asyncio
async def test_audit_scenarios_1_to_6_and_10_create_multiple_edits_staff_reassign_discounts_and_payroll(audit_env):
    """
    Tests Scenarios 1, 2, 3, 4, 5, 6, 10:
    - 1) Create ₹2,000 bill -> verify all totals & generate unpaid Payroll
    - 2) Edit to ₹1,500 -> verify unpaid Payroll & all dashboards/earnings/rewards drop to ₹1,500
    - 3) Edit again to ₹1,200 -> verify no ₹2,000 or ₹1,500 remains anywhere
    - 4) Edit services (1 service -> 2 different services Haircut ₹500 + Keratin Spa ₹900 = ₹1,400)
    - 5) Change staff assignment (Staff A -> Staff B @ 20%)
    - 10) Repeated idempotent edits do NOT duplicate payments/incentives/revenue
    - 6) Discount & tax isolation on bill calculation
    """
    env = audit_env
    tid = env["tenant_id"]
    owner = env["owner"]
    staff_a = env["staff_a"]
    staff_b = env["staff_b"]
    customer = env["customer"]

    now_utc_dt = datetime.now(timezone.utc)
    now_ist = now_utc_dt.astimezone(IST)
    m, y = now_ist.month, now_ist.year

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # Scenario 1: Create ₹2,000 bill (Staff A @ 10% -> ₹200 incentive, Reward 100 pts >= ₹1800)
        r1 = await ac.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": tid,
                "customer_id": str(customer.id),
                "start_datetime": now_utc_dt.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 2000.0}],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 2000.0,
                "booking_source": "WALK_IN",
                "idempotency_key": "audit-create-1",
            },
        )
        assert r1.status_code == 201, r1.text
        appt_id = r1.json()["data"]["id"]

        await _assert_full_reconciliation(
            ac, env, month=m, year=y,
            expected_today_revenue=2000.0, expected_month_revenue=2000.0,
            expected_staff_a_month=2000.0, expected_staff_a_inc=200.0,
            expected_staff_b_month=0.0, expected_staff_b_inc=0.0,
            expected_month_services_count=1,
        )
        await customer.sync()
        assert customer.total_spent == pytest.approx(2000.0)
        assert customer.reward_points == 100

        # Generate UNPAID Payroll while bill is ₹2,000
        tenant_context.set_tenant_id(tid)
        await PayrollService().generate_payroll(owner, month=m, year=y)
        p_a_before = await Payroll.find_one({"tenant_id": tid, "employee_id": str(staff_a.id), "month": m, "year": y, "is_deleted": False})
        assert p_a_before is not None and p_a_before.service_incentive == pytest.approx(200.0)

        # Scenario 2: Edit ₹2,000 -> ₹1,500 (Staff A @ 10% -> ₹150; Rewards tier drops to 50 pts!)
        r2 = await ac.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": tid,
                "customer_id": str(customer.id),
                "start_datetime": now_utc_dt.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 1500.0}],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 1500.0,
                "idempotency_key": "audit-edit-2",
            },
        )
        assert r2.status_code == 200, r2.text

        await _assert_full_reconciliation(
            ac, env, month=m, year=y,
            expected_today_revenue=1500.0, expected_month_revenue=1500.0,
            expected_staff_a_month=1500.0, expected_staff_a_inc=150.0,
            expected_staff_b_month=0.0, expected_staff_b_inc=0.0,
            expected_month_services_count=1,
        )
        await p_a_before.sync()
        assert p_a_before.service_incentive == pytest.approx(150.0)
        assert p_a_before.final_salary == pytest.approx(10150.0)
        await customer.sync()
        assert customer.total_spent == pytest.approx(1500.0)
        assert customer.reward_points == 50

        # Scenario 3: Edit ₹1,500 -> ₹1,200 (UPI)
        r3 = await ac.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": tid,
                "customer_id": str(customer.id),
                "start_datetime": now_utc_dt.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 1200.0}],
                "products": [],
                "payment_type": "UPI",
                "payment_status": "PAID",
                "total_amount": 1200.0,
                "idempotency_key": "audit-edit-3",
            },
        )
        assert r3.status_code == 200, r3.text

        await _assert_full_reconciliation(
            ac, env, month=m, year=y,
            expected_today_revenue=1200.0, expected_month_revenue=1200.0,
            expected_staff_a_month=1200.0, expected_staff_a_inc=120.0,
            expected_staff_b_month=0.0, expected_staff_b_inc=0.0,
            expected_month_services_count=1,
        )
        pay_sum_3 = await compute_salon_payment_summary(tid)
        assert pay_sum_3.today.cash == pytest.approx(0.0)
        assert pay_sum_3.today.upi == pytest.approx(1200.0)
        assert await Payment.find({"salon_id": tid, "is_deleted": False}).count() == 1

        # Scenario 4 & 5: Change services within bill + reassign staff (Gold Facial ₹500 to Staff A + Keratin Spa ₹900 to Staff B)
        r4 = await ac.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": tid,
                "customer_id": str(customer.id),
                "start_datetime": now_utc_dt.isoformat(),
                "services": [
                    {"salon_service_id": str(env["salon_svc_facial"].id), "staff_id": str(staff_a.id), "price": 500.0},
                    {"salon_service_id": str(env["salon_svc_spa"].id), "staff_id": str(staff_b.id), "price": 900.0},
                ],
                "products": [],
                "payment_type": "UPI",
                "payment_status": "PAID",
                "total_amount": 1400.0,
                "idempotency_key": "audit-edit-4",
            },
        )
        assert r4.status_code == 200, r4.text

        # Staff A: ₹500 @ 10% = ₹50; Staff B: ₹900 @ 20% = ₹180; Total = ₹1,400, 2 services
        await _assert_full_reconciliation(
            ac, env, month=m, year=y,
            expected_today_revenue=1400.0, expected_month_revenue=1400.0,
            expected_staff_a_month=500.0, expected_staff_a_inc=50.0,
            expected_staff_b_month=900.0, expected_staff_b_inc=180.0,
            expected_month_services_count=2,
        )

        # Scenario 10: Replay same edit idempotency key + repeat edit with same values -> zero duplication!
        r4_replay = await ac.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": tid,
                "customer_id": str(customer.id),
                "start_datetime": now_utc_dt.isoformat(),
                "services": [
                    {"salon_service_id": str(env["salon_svc_facial"].id), "staff_id": str(staff_a.id), "price": 500.0},
                    {"salon_service_id": str(env["salon_svc_spa"].id), "staff_id": str(staff_b.id), "price": 900.0},
                ],
                "products": [],
                "payment_type": "UPI",
                "payment_status": "PAID",
                "total_amount": 1400.0,
                "idempotency_key": "audit-edit-4",
            },
        )
        assert r4_replay.status_code == 200
        assert await Invoice.find({"appointment_id": appt_id, "is_deleted": False}).count() == 1
        assert await Bill.find({"appointment_id": appt_id, "is_deleted": False}).count() == 1
        assert await Payment.find({"salon_id": tid, "is_deleted": False}).count() == 1

        await _assert_full_reconciliation(
            ac, env, month=m, year=y,
            expected_today_revenue=1400.0, expected_month_revenue=1400.0,
            expected_staff_a_month=500.0, expected_staff_a_inc=50.0,
            expected_staff_b_month=900.0, expected_staff_b_inc=180.0,
            expected_month_services_count=2,
        )

        # Scenario 6: Edit with Member discount (Customer is_member=True, normal ₹500 -> member ₹400, plus 18% tax_rate on service)
        customer.is_member = True
        await customer.save()
        env["svc_facial"].tax_rate = 18.0
        await env["svc_facial"].save()
        env["salon_svc_facial"].member_price = 400.0
        await env["salon_svc_facial"].save()

        r6 = await ac.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": tid,
                "customer_id": str(customer.id),
                "start_datetime": now_utc_dt.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_facial"].id), "staff_id": str(staff_a.id), "price": 400.0}],
                "products": [],
                "payment_type": "CARD",
                "payment_status": "PAID",
                "idempotency_key": "audit-edit-6",
            },
        )
        assert r6.status_code == 200, r6.text
        inv_6 = await Invoice.find_one({"appointment_id": appt_id, "is_deleted": False})
        assert inv_6 is not None
        assert inv_6.subtotal == pytest.approx(500.0)
        assert inv_6.discount_amount == pytest.approx(100.0)
        assert inv_6.total_amount == pytest.approx(400.0)

        await _assert_full_reconciliation(
            ac, env, month=m, year=y,
            expected_today_revenue=400.0, expected_month_revenue=400.0,
            expected_staff_a_month=400.0, expected_staff_a_inc=40.0,
            expected_staff_b_month=0.0, expected_staff_b_inc=0.0,
            expected_month_services_count=1,
        )


@pytest.mark.asyncio
async def test_audit_scenarios_7_8_9_split_partial_refund_draft_cancelled_and_historical_month_edit(audit_env):
    """
    Tests Scenarios 7, 8, 9:
    - 7) Split payment + partial payment + partial refund + full refund reconciles across Dashboard, Billing History, Earnings, Payroll
    - 8) DRAFT, VOIDED (cancel_invoice / change_status CANCELLED), and deleted bills excluded everywhere + stock restored
    - 9) Editing a bill from a previous month updates THAT historical month + preserves Today's zero revenue + IST date boundaries
    """
    env = audit_env
    tid = env["tenant_id"]
    owner = env["owner"]
    staff_a = env["staff_a"]
    staff_b = env["staff_b"]
    customer = env["customer"]

    fixed_now_ist = datetime(2026, 12, 13, 15, 0, 0, tzinfo=IST)
    fixed_now_utc = fixed_now_ist.astimezone(timezone.utc)
    nov_bill_ist = datetime(2026, 11, 15, 14, 0, 0, tzinfo=IST)
    nov_bill_utc = nov_bill_ist.astimezone(timezone.utc)

    with (
        patch("app.services.dashboard_service.now_utc", return_value=fixed_now_utc),
        patch("app.services.salon_earnings.now_utc", return_value=fixed_now_utc),
        patch("app.services.my_earnings.now_utc", return_value=fixed_now_utc),
        patch("app.services.payment_summary.now_utc", return_value=fixed_now_utc),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            # 1) Create DRAFT quote (₹5,000) -> MUST contribute ₹0 everywhere!
            draft_inv = await BillingService().create_draft_invoice(
                salon_id=tid,
                customer_id=str(customer.id),
                appointment_id=None,
                items_payload=[
                    {
                        "item_type": "SERVICE",
                        "item_id": str(env["svc_cut"].id),
                        "name": "Draft Bridal",
                        "quantity": 1,
                        "unit_price": 5000.0,
                        "staff_id": str(staff_a.id),
                        "staff_name": "Anita Stylist",
                    }
                ],
            )
            await draft_inv.set({"created_at": fixed_now_utc})

            await _assert_full_reconciliation(
                ac, env, month=12, year=2026,
                expected_today_revenue=0.0, expected_month_revenue=0.0,
                expected_staff_a_month=0.0, expected_staff_a_inc=0.0,
                expected_staff_b_month=0.0, expected_staff_b_inc=0.0,
                expected_month_services_count=0,
            )

            # 2) Scenario 9: Create historical Nov 15 bill @ ₹2,000 CASH -> verify Nov = ₹2,000, Dec = ₹0
            r_nov = await ac.post(
                "/api/v1/appointments/frontdesk",
                json={
                    "salon_id": tid,
                    "customer_id": str(customer.id),
                    "start_datetime": nov_bill_utc.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 2000.0}],
                    "products": [],
                    "payment_type": "CASH",
                    "payment_status": "PAID",
                    "booking_source": "WALK_IN",
                },
            )
            assert r_nov.status_code == 201, r_nov.text
            nov_appt_id = r_nov.json()["data"]["id"]
            nov_inv = await Invoice.find_one({"appointment_id": nov_appt_id, "is_deleted": False})
            nov_pmt = await Payment.find_one({"invoice_id": str(nov_inv.id), "is_deleted": False})
            assert nov_inv is not None and nov_pmt is not None
            await nov_inv.set({"created_at": nov_bill_utc, "finalized_at": nov_bill_utc})
            await nov_pmt.set({"payment_date": nov_bill_utc, "created_at": nov_bill_utc})

            # Edit historical Nov bill today (₹2,000 CASH -> ₹1,200 SPLIT ₹700 CASH + ₹500 UPI)
            r_nov_edit = await ac.put(
                f"/api/v1/appointments/{nov_appt_id}",
                json={
                    "salon_id": tid,
                    "customer_id": str(customer.id),
                    "start_datetime": nov_bill_utc.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 1200.0}],
                    "products": [],
                    "payment_type": "SPLIT",
                    "payment_status": "PAID",
                    "payments": [
                        {"method": "CASH", "amount": 700.0},
                        {"method": "UPI", "amount": 500.0},
                    ],
                },
            )
            assert r_nov_edit.status_code == 200, r_nov_edit.text

            # Dec Today & Dec Month stay ₹0; Nov Month = ₹1,200 (Staff A = ₹120)
            await _assert_full_reconciliation(
                ac, env, month=12, year=2026,
                expected_today_revenue=0.0, expected_month_revenue=0.0,
                expected_staff_a_month=0.0, expected_staff_a_inc=0.0,
                expected_staff_b_month=0.0, expected_staff_b_inc=0.0,
                expected_month_services_count=0,
            )
            nov_rep = (await ac.get("/api/v1/my-earnings/salon/report?month=11&year=2026&period=monthly")).json()["data"]
            assert nov_rep["summary"]["total_revenue"] == pytest.approx(1200.0)
            assert nov_rep["summary"]["staff_incentives"] == pytest.approx(120.0)
            assert nov_rep["summary"]["payment_collections"]["cash"] == pytest.approx(700.0)
            assert nov_rep["summary"]["payment_collections"]["upi"] == pytest.approx(500.0)

            # 3) Scenario 7: Dec bill ₹1,000 PARTIALLY_PAID (₹600 CASH -> ₹400 CASH remaining after ₹200 refund? First collect remaining ₹400 UPI, then refund ₹300)
            r_dec = await ac.post(
                "/api/v1/appointments/frontdesk",
                json={
                    "salon_id": tid,
                    "customer_id": str(customer.id),
                    "start_datetime": fixed_now_utc.isoformat(),
                    "services": [{"salon_service_id": str(env["salon_svc_facial"].id), "staff_id": str(staff_a.id), "price": 500.0}],
                    "products": [{"salon_product_id": str(env["salon_prod_serum"].id), "staff_id": str(staff_b.id), "price": 500.0, "quantity": 1}],
                    "payment_type": "CASH",
                    "payment_status": "PARTIALLY_PAID",
                    "paid_amount": 600.0,
                    "booking_source": "WALK_IN",
                },
            )
            assert r_dec.status_code == 201, r_dec.text
            dec_appt_id = r_dec.json()["data"]["id"]
            dec_inv = await Invoice.find_one({"appointment_id": dec_appt_id, "is_deleted": False})
            assert dec_inv is not None
            await dec_inv.set({"created_at": fixed_now_utc, "finalized_at": fixed_now_utc})
            for p in await Payment.find({"invoice_id": str(dec_inv.id), "is_deleted": False}).to_list():
                await p.set({"payment_date": fixed_now_utc, "created_at": fixed_now_utc})

            # At PARTIALLY_PAID 600/1000: 60% ratio -> Service=300 (A inc=30), Product=300 (B inc=30), Total=600!
            await _assert_full_reconciliation(
                ac, env, month=12, year=2026,
                expected_today_revenue=600.0, expected_month_revenue=600.0,
                expected_staff_a_month=300.0, expected_staff_a_inc=30.0,
                expected_staff_b_month=300.0, expected_staff_b_inc=30.0,
                expected_month_services_count=1,
            )

            # Pay remaining ₹400 via UPI
            r_pay2 = await ac.put(
                f"/api/v1/appointments/{dec_appt_id}/payment",
                json={"payment_status": "PAID", "payment_type": "UPI"},
            )
            assert r_pay2.status_code == 200, r_pay2.text
            for p in await Payment.find({"invoice_id": str(dec_inv.id), "is_deleted": False}).to_list():
                await p.set({"payment_date": fixed_now_utc, "created_at": fixed_now_utc})

            # Now 100% collected: Service=500 (A inc=50), Product=500 (B inc=50), Total=1000
            await _assert_full_reconciliation(
                ac, env, month=12, year=2026,
                expected_today_revenue=1000.0, expected_month_revenue=1000.0,
                expected_staff_a_month=500.0, expected_staff_a_inc=50.0,
                expected_staff_b_month=500.0, expected_staff_b_inc=50.0,
                expected_month_services_count=1,
            )

            # Partial refund ₹300 on UPI payment -> Dashboard, SalonEarnings, MyEarnings, Payroll all drop to ₹700!
            dec_pmts = await Payment.find({"invoice_id": str(dec_inv.id), "is_deleted": False}).to_list()
            upi_pmt = next(p for p in dec_pmts if p.payment_method == "UPI")
            await BillingService().record_refund(str(upi_pmt.id), 300.0, "Partial dissatisfaction")

            # 70% remaining: Service=350 (A inc=35), Product=350 (B inc=35), Total=700!
            await _assert_full_reconciliation(
                ac, env, month=12, year=2026,
                expected_today_revenue=700.0, expected_month_revenue=700.0,
                expected_staff_a_month=350.0, expected_staff_a_inc=35.0,
                expected_staff_b_month=350.0, expected_staff_b_inc=35.0,
                expected_month_services_count=1,
            )

            # 4) Scenario 8: Cancel December appointment -> ₹0 revenue, ₹0 incentives, stock restored from 19 -> 20!
            inv_prod_mid = await ProductInventory.find_one({"salon_id": tid, "product_id": str(env["prod_serum"].id), "is_deleted": False})
            assert inv_prod_mid is not None and inv_prod_mid.stock_quantity == 19

            r_cancel = await ac.put(
                f"/api/v1/appointments/{dec_appt_id}/status",
                json={"status": "CANCELLED", "reason": "Customer cancelled"},
            )
            assert r_cancel.status_code == 200, r_cancel.text

            inv_prod_after = await ProductInventory.find_one({"salon_id": tid, "product_id": str(env["prod_serum"].id), "is_deleted": False})
            assert inv_prod_after is not None and inv_prod_after.stock_quantity == 20

            await _assert_full_reconciliation(
                ac, env, month=12, year=2026,
                expected_today_revenue=0.0, expected_month_revenue=0.0,
                expected_staff_a_month=0.0, expected_staff_a_inc=0.0,
                expected_staff_b_month=0.0, expected_staff_b_inc=0.0,
                expected_month_services_count=0,
            )

            # Super Admin scoped dashboard check (IST timezone & cancelled/draft excluded)
            super_admin = User(
                email="super@reconcile.com",
                hashed_password="x",
                role=ROLE_SUPER_ADMIN,
                tenant_id=None,
                first_name="Super",
                last_name="Admin",
            )
            await super_admin.insert()
            env["set_actor"](super_admin)
            sa_dash = (await ac.get(f"/api/v1/dashboard?salonId={tid}")).json()["data"]
            sa_kpis = {k["key"]: _parse_inr(k["value"]) for k in sa_dash["kpis"] if k["key"] in {"today_revenue", "monthly_revenue"}}
            assert sa_kpis["today_revenue"] == pytest.approx(0.0)
            assert sa_kpis["monthly_revenue"] == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_fix_a_payroll_recalculated_after_record_payment_detailed(audit_env):
    """
    Fix A: BillingService.record_payment_detailed recalculates unpaid payroll
    ONLY after transaction commit across PENDING -> PARTIALLY_PAID -> PAID transitions,
    while never modifying already-PAID payroll snapshots.
    """
    env = audit_env
    tid = env["tenant_id"]
    staff_a = env["staff_a"]
    staff_b = env["staff_b"]
    fixed_now = datetime(2026, 12, 13, 14, 0, tzinfo=timezone.utc)

    # Unpaid PENDING payroll for staff_a (eligible for recalculation)
    unpaid_payroll = Payroll(
        tenant_id=tid,
        salon_id=tid,
        employee_id=str(staff_a.id),
        employee_name="Anita Stylist",
        month=12,
        year=2026,
        base_salary=10000.0,
        service_incentive_percent=10.0,
        product_incentive_percent=5.0,
        final_salary=10000.0,
        payment_status="PENDING",
    )
    await unpaid_payroll.insert()

    # Paid historical payroll for staff_b (must NEVER be mutated)
    paid_payroll = Payroll(
        tenant_id=tid,
        salon_id=tid,
        employee_id=str(staff_b.id),
        employee_name="Rohit Colorist",
        month=12,
        year=2026,
        base_salary=12000.0,
        service_incentive_percent=20.0,
        product_incentive_percent=10.0,
        service_sales_total=999.0,
        service_incentive=199.8,
        final_salary=12199.8,
        payment_status="PAID",
        is_locked=True,
    )
    await paid_payroll.insert()

    inv = Invoice(
        tenant_id=tid,
        salon_id=tid,
        customer_id=str(env["customer"].id),
        customer_name="Meera Kapoor",
        invoice_number="INV-FIXA-001",
        status="FINALIZED",
        payment_status="PENDING",
        payment_method="CASH",
        items=[
            InvoiceItem(
                item_type="SERVICE",
                item_id=str(env["svc_cut"].id),
                name="Signature Cut",
                quantity=1,
                unit_price=2000.0,
                discount=0.0,
                tax_rate=0.0,
                staff_id=str(staff_a.id),
                staff_name="Anita Stylist",
            )
        ],
        subtotal=2000.0,
        total_amount=2000.0,
        paid_amount=0.0,
        remaining_amount=2000.0,
        created_at=fixed_now,
        finalized_at=fixed_now,
    )
    await inv.insert()

    svc = BillingService()
    events = []
    orig_recalc = svc._recalculate_unpaid_payroll_safe

    async def _spy_recalc(invoice_arg):
        events.append("payroll_recalc")
        return await orig_recalc(invoice_arg)

    @asynccontextmanager
    async def _spy_tx():
        events.append("tx_enter")
        try:
            yield None
        except Exception:
            events.append("tx_abort")
            raise
        else:
            events.append("tx_commit")

    with patch.object(svc, "_recalculate_unpaid_payroll_safe", side_effect=_spy_recalc), \
         patch("app.services.billing.optional_mongo_transaction", new=_spy_tx):
        # PENDING -> PARTIALLY_PAID (1000 / 2000 = 50% -> service sales = 1000, inc = 100)
        pmts1, inv1, is_replay1 = await svc.record_payment_detailed(
            invoice_id=str(inv.id),
            payments=[{"method": "CASH", "amount": 1000.0}],
            idempotency_key="fix-a-part-1",
        )
        assert is_replay1 is False
        assert inv1.payment_status == "PARTIALLY_PAID"
        assert events == ["tx_enter", "tx_commit", "payroll_recalc"]

        pr_a_part = await Payroll.get(unpaid_payroll.id)
        assert pr_a_part is not None
        assert pr_a_part.service_sales_total == pytest.approx(1000.0)
        assert pr_a_part.service_incentive == pytest.approx(100.0)
        assert pr_a_part.final_salary == pytest.approx(10100.0)

        events.clear()
        # PARTIALLY_PAID -> PAID (remaining 1000 -> 100% -> service sales = 2000, inc = 200)
        pmts2, inv2, is_replay2 = await svc.record_payment_detailed(
            invoice_id=str(inv.id),
            payments=[{"method": "UPI", "amount": 1000.0}],
            idempotency_key="fix-a-full-2",
        )
        assert is_replay2 is False
        assert inv2.payment_status == "PAID"
        assert events == ["tx_enter", "tx_commit", "payroll_recalc"]

        pr_a_paid = await Payroll.get(unpaid_payroll.id)
        assert pr_a_paid is not None
        assert pr_a_paid.service_sales_total == pytest.approx(2000.0)
        assert pr_a_paid.service_incentive == pytest.approx(200.0)
        assert pr_a_paid.final_salary == pytest.approx(10200.0)

        # Paid payroll snapshot must never be touched
        pr_b_check = await Payroll.get(paid_payroll.id)
        assert pr_b_check is not None
        assert pr_b_check.service_sales_total == pytest.approx(999.0)
        assert pr_b_check.final_salary == pytest.approx(12199.8)


@pytest.mark.asyncio
async def test_fix_b_payroll_recalculated_once_post_commit_with_replica_set_tx(audit_env):
    """
    Fix B: AppointmentService.create_frontdesk_appointment recalculates unpaid payroll
    AFTER transaction commit (including simulated replica-set session != None)
    and executes logically once even on idempotency retries.
    """
    from app.services.appointment import AppointmentService

    env = audit_env
    tid = env["tenant_id"]
    staff_a = env["staff_a"]
    fixed_now = datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc)

    unpaid_payroll = Payroll(
        tenant_id=tid,
        salon_id=tid,
        employee_id=str(staff_a.id),
        employee_name="Anita Stylist",
        month=12,
        year=2026,
        base_salary=10000.0,
        service_incentive_percent=10.0,
        product_incentive_percent=5.0,
        final_salary=10000.0,
        payment_status="PENDING",
    )
    await unpaid_payroll.insert()

    appt_svc = AppointmentService()
    events = []

    class _FakeSession:
        pass

    fake_sess = _FakeSession()

    @asynccontextmanager
    async def _replica_tx():
        events.append("tx_enter")
        yield fake_sess
        events.append("tx_commit")

    # Wrap repo/service calls to drop fake_sess when hitting mongomock collections while
    # preserving session != None detection in create_frontdesk_appointment & BillingService.
    orig_appt_create = appt_svc.appointment_repo.create
    orig_bill_create = appt_svc.bill_service.create_bill_from_appointment
    orig_inv_create = appt_svc.billing_service.create_invoice_from_appointment
    orig_complete_lock = None
    from app.models import idempotency as idem_mod
    orig_complete_lock = idem_mod.complete_idempotency_lock
    orig_recalc = PayrollService.recalculate_unpaid_payroll_for_invoice

    async def _spy_recalc(self, invoice_arg):
        events.append("payroll_recalc")
        return await orig_recalc(self, invoice_arg)

    async def _create_appt(data, session=None):
        return await orig_appt_create(data, session=None)

    async def _create_bill(*args, **kwargs):
        kwargs["session"] = None
        return await orig_bill_create(*args, **kwargs)

    async def _create_inv(*args, **kwargs):
        # Confirm BillingService skips payroll recalc while replica-set session is active
        passed_sess = kwargs.get("session")
        assert passed_sess is fake_sess
        kwargs["session"] = None
        with patch.object(appt_svc.billing_service, "_recalculate_unpaid_payroll_safe", new=AsyncMock()) as inner_spy:
            res = await orig_inv_create(*args, **kwargs)
            # In real execution session is fake_sess so BillingService skips inner recalc;
            # our post-commit hook in create_frontdesk_appointment runs instead.
            assert res is not None
            return res

    async def _complete_lock(lock, *, resource_id=None, result_ids=None, session=None):
        return await orig_complete_lock(lock, resource_id=resource_id, result_ids=result_ids, session=None)

    orig_save = Appointment.save

    async def _safe_save(self, *args, **kwargs):
        kwargs.pop("session", None)
        return await orig_save(self, *args, **kwargs)

    orig_bill_save = Bill.save

    async def _safe_bill_save(self, *args, **kwargs):
        kwargs.pop("session", None)
        return await orig_bill_save(self, *args, **kwargs)

    with patch("app.services.appointment.optional_mongo_transaction", new=_replica_tx), \
         patch("app.services.appointment.complete_idempotency_lock", side_effect=_complete_lock), \
         patch.object(appt_svc.appointment_repo, "create", side_effect=_create_appt), \
         patch.object(appt_svc.bill_service, "create_bill_from_appointment", side_effect=_create_bill), \
         patch.object(appt_svc.billing_service, "create_invoice_from_appointment", side_effect=_create_inv), \
         patch.object(Appointment, "save", new=_safe_save), \
         patch.object(Bill, "save", new=_safe_bill_save), \
         patch.object(PayrollService, "recalculate_unpaid_payroll_for_invoice", new=_spy_recalc):
        created = await appt_svc.create_frontdesk_appointment(
            salon_id=tid,
            customer_id=str(env["customer"].id),
            start_datetime=fixed_now,
            services=[{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 2000.0}],
            products=[],
            payment_type="CASH",
            payment_status="PAID",
            paid_amount=2000.0,
            booking_source="WALK_IN",
            idempotency_key="fix-b-replica-once",
        )
        assert created is not None
        assert events == ["tx_enter", "tx_commit", "payroll_recalc"]

        # Idempotent retry must NOT re-run transaction or payroll recalculation
        replay = await appt_svc.create_frontdesk_appointment(
            salon_id=tid,
            customer_id=str(env["customer"].id),
            start_datetime=fixed_now,
            services=[{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 2000.0}],
            products=[],
            payment_type="CASH",
            payment_status="PAID",
            paid_amount=2000.0,
            booking_source="WALK_IN",
            idempotency_key="fix-b-replica-once",
        )
        assert str(replay.id) == str(created.id)
        assert events == ["tx_enter", "tx_commit", "payroll_recalc"]

    pr_after = await Payroll.get(unpaid_payroll.id)
    assert pr_after is not None
    assert pr_after.service_sales_total == pytest.approx(2000.0)
    assert pr_after.service_incentive == pytest.approx(200.0)
    assert pr_after.final_salary == pytest.approx(10200.0)


@pytest.mark.asyncio
async def test_fix_c_customer_reassignment_and_refund_rewards_idempotent(audit_env):
    """
    Fix C:
    1) Reassigning customer on bill edit reverses old customer's total_spent,
       reward_points, total_visits & preserves historical audit transactions,
       while crediting the new customer.
    2) Partial & full refunds reconcile customer spend and reward points using actual
       refunded amount, and retries never duplicate reward reversals.
    """
    from app.models.customer_reward_transaction import CustomerRewardTransaction
    from app.services.reward import RewardService

    env = audit_env
    tid = env["tenant_id"]
    cust_a = env["customer"]
    cust_b = Customer(
        tenant_id=tid,
        first_name="Kabir",
        last_name="Verma",
        phone="9876500000",
    )
    await cust_b.insert()

    staff_a = env["staff_a"]
    fixed_now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r_create = await ac.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": tid,
                "customer_id": str(cust_a.id),
                "start_datetime": fixed_now.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 2000.0}],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "paid_amount": 2000.0,
                "booking_source": "WALK_IN",
            },
        )
        assert r_create.status_code == 201, r_create.text
        appt_id = r_create.json()["data"]["id"]
        inv = await Invoice.find_one({"appointment_id": appt_id, "is_deleted": False})
        assert inv is not None

        cust_a_init = await Customer.get(cust_a.id)
        assert cust_a_init.total_spent == pytest.approx(2000.0)
        assert cust_a_init.total_visits == 1
        assert cust_a_init.reward_points == 100

        # Reassign bill from cust_a -> cust_b (keep amount 2000 -> previously skipped!)
        r_reassign = await ac.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": tid,
                "customer_id": str(cust_b.id),
                "start_datetime": fixed_now.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 2000.0}],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "paid_amount": 2000.0,
                "booking_source": "WALK_IN",
            },
        )
        assert r_reassign.status_code == 200, r_reassign.text

        cust_a_after = await Customer.get(cust_a.id)
        cust_b_after = await Customer.get(cust_b.id)
        assert cust_a_after.total_spent == pytest.approx(0.0)
        assert cust_a_after.total_visits == 0
        assert cust_a_after.reward_points == 0
        assert cust_b_after.total_spent == pytest.approx(2000.0)
        assert cust_b_after.total_visits == 1
        assert cust_b_after.reward_points == 100

        # Historical audit trail preserved for cust_a (soft-deleted EARNED + ADJUSTED audit row)
        cust_a_txns = await CustomerRewardTransaction.find({"customer_id": str(cust_a.id), "invoice_id": str(inv.id)}).to_list()
        assert any(t.type == "EARNED" and t.is_deleted is True for t in cust_a_txns)
        assert any(t.type == "ADJUSTED" and t.bill_amount == pytest.approx(2000.0) and t.points == -100 for t in cust_a_txns)

        # Partial refund ₹600 with idempotency_key -> remaining ₹1,400 -> segment drops 100 -> 50 pts!
        pmt = await Payment.find_one({"invoice_id": str(inv.id), "is_deleted": False})
        assert pmt is not None
        await BillingService().record_refund(str(pmt.id), 600.0, "Partial refund", idempotency_key="refund-part-key-1")

        # Exact HTTP/service retry with same idempotency_key must NOT refund another ₹600!
        retried_pmt = await BillingService().record_refund(str(pmt.id), 600.0, "Partial refund", idempotency_key="refund-part-key-1")
        assert float(retried_pmt.refunded_amount) == pytest.approx(600.0)

        cust_b_part = await Customer.get(cust_b.id)
        assert cust_b_part.total_spent == pytest.approx(1400.0)
        assert cust_b_part.reward_points == 50

        # Retry of reward reconciliation directly also must NOT double-reverse!
        await RewardService().reconcile_invoice_refund(
            customer_id=str(cust_b.id),
            invoice_id=str(inv.id),
            total_invoice_non_tip=2000.0,
            new_remaining_spend=1400.0,
            tenant_id=tid,
        )
        cust_b_retry = await Customer.get(cust_b.id)
        assert cust_b_retry.total_spent == pytest.approx(1400.0)
        assert cust_b_retry.reward_points == 50

        # Create a second ₹2,000 bill on cust_b, partially refund ₹600 (net ₹1,400), then CANCEL it:
        # Cancellation must reverse ONLY remaining ₹1,400 (no double-subtraction of refunded ₹600!).
        r_cancel_test = await ac.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": tid,
                "customer_id": str(cust_b.id),
                "start_datetime": fixed_now.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(staff_a.id), "price": 2000.0}],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "paid_amount": 2000.0,
                "booking_source": "WALK_IN",
            },
        )
        assert r_cancel_test.status_code == 201
        appt2_id = r_cancel_test.json()["data"]["id"]
        inv2 = await Invoice.find_one({"appointment_id": appt2_id, "is_deleted": False})
        pmt2 = await Payment.find_one({"invoice_id": str(inv2.id), "is_deleted": False})
        await BillingService().record_refund(str(pmt2.id), 600.0, "Partial before cancel")
        await BillingService().cancel_invoice(str(inv2.id), reason="Cancelled after partial refund")
        cust_b_after_cancel = await Customer.get(cust_b.id)
        assert cust_b_after_cancel.total_spent == pytest.approx(1400.0)
        assert cust_b_after_cancel.reward_points == 50
        assert cust_b_after_cancel.total_visits == 1

        # Full refund of remaining ₹1,400 on first invoice -> spend = 0.0, reward_points = 0
        await BillingService().record_refund(str(pmt.id), 1400.0, "Full refund")
        cust_b_full = await Customer.get(cust_b.id)
        assert cust_b_full.total_spent == pytest.approx(0.0)
        assert cust_b_full.reward_points == 0
        assert cust_b_full.total_visits == 1


@pytest.mark.asyncio
async def test_fix_d_dashboard_strict_branch_scoping(audit_env):
    """
    Fix D: Dashboard enforces identical branch/tenant scope across Invoices,
    Appointments, Active Customers, Payment Summaries, and Low-Stock Alerts
    without cross-branch leakage.
    """
    from app.auth.rbac_config import ROLE_SALON_MANAGER

    env = audit_env
    tid = env["tenant_id"]
    branch_1 = str(ObjectId())
    branch_2 = str(ObjectId())
    now = datetime.now(timezone.utc)

    # Create branch-specific customers, appointments, invoices, payments & inventory
    cust_1 = Customer(tenant_id=tid, first_name="BranchOne", last_name="Client", phone="9000000001", last_visit_at=now)
    cust_2a = Customer(tenant_id=tid, first_name="BranchTwoA", last_name="Client", phone="9000000002", last_visit_at=now)
    cust_2b = Customer(tenant_id=tid, first_name="BranchTwoB", last_name="Client", phone="9000000003", last_visit_at=now)
    await cust_1.insert()
    await cust_2a.insert()
    await cust_2b.insert()

    for bid, cid, amt, method in [
        (branch_1, str(cust_1.id), 1200.0, "CASH"),
        (branch_2, str(cust_2a.id), 3000.0, "UPI"),
        (branch_2, str(cust_2b.id), 1500.0, "UPI"),
    ]:
        appt = Appointment(
            tenant_id=tid,
            salon_id=bid,
            customer_id=cid,
            staff_id=str(env["staff_a"].id),
            appointment_date=now.astimezone(IST).strftime("%Y-%m-%d"),
            appointment_time="10:00",
            start_datetime=now,
            end_datetime=now + timedelta(minutes=30),
            services=[],
            total_price=amt,
            status="COMPLETED",
            payment_type=method,
            payment_status="PAID",
            paid_amount=amt,
        )
        await appt.insert()
        inv = Invoice(
            tenant_id=tid,
            salon_id=bid,
            customer_id=cid,
            appointment_id=str(appt.id),
            invoice_number=f"INV-{bid[-4:]}-{amt:.0f}",
            status="PAID",
            payment_status="PAID",
            payment_method=method,
            subtotal=amt,
            total_amount=amt,
            paid_amount=amt,
            remaining_amount=0.0,
            created_at=now,
            finalized_at=now,
        )
        await inv.insert()
        await Payment(
            invoice_id=str(inv.id),
            salon_id=bid,
            tenant_id=tid,
            amount=amt,
            payment_method=method,
            status="SUCCESSFUL",
            payment_date=now,
        ).insert()

    # Branch 1 has 1 low-stock item; Branch 2 has 2 low-stock items
    await ProductInventory(
        tenant_id=tid, salon_id=branch_1, product_id=str(ObjectId()),
        product_name_snapshot="B1 Oil", category="Hair", stock_quantity=1, min_threshold=5,
    ).insert()
    for i in range(2):
        await ProductInventory(
            tenant_id=tid, salon_id=branch_2, product_id=str(ObjectId()),
            product_name_snapshot=f"B2 Mask {i}", category="Hair", stock_quantity=1, min_threshold=5,
        ).insert()

    mgr_branch_1 = User(
        email="mgr1@reconcile.com",
        hashed_password="x",
        role=ROLE_SALON_MANAGER,
        tenant_id=tid,
        branch_id=branch_1,
        first_name="Branch1",
        last_name="Manager",
    )
    await mgr_branch_1.insert()

    dash_svc = DashboardService()
    perms = default_permissions_for_role(ROLE_SALON_MANAGER)
    # Even if branch_1 manager requests ?salonId=branch_2, must remain strictly locked to branch_1!
    dash_b1 = await dash_svc.get_dashboard(mgr_branch_1, salon_id=branch_2, merged_permissions=perms)
    kpis_b1 = {k.key: k.value for k in dash_b1.kpis}
    ops_b1 = {op.key: op.value for op in dash_b1.operations}
    assert _parse_inr(kpis_b1["today_revenue"]) == pytest.approx(1200.0)
    assert kpis_b1["appointments_today"] == "1"
    assert ops_b1["low_stock"] == "1"
    assert dash_b1.payment_summary is not None
    assert dash_b1.payment_summary.today.cash == pytest.approx(1200.0)
    assert dash_b1.payment_summary.today.upi == pytest.approx(0.0)

    # Admin without branch_id can filter strictly by branch_1 or branch_2 without leakage
    owner_perms = default_permissions_for_role(ROLE_SALON_OWNER)
    admin_b2 = await dash_svc.get_dashboard(env["owner"], salon_id=branch_2, merged_permissions=owner_perms)
    admin_b2_kpis = {k.key: k.value for k in admin_b2.kpis}
    admin_b2_ops = {op.key: op.value for op in admin_b2.operations}
    assert _parse_inr(admin_b2_kpis["today_revenue"]) == pytest.approx(4500.0)
    assert admin_b2_kpis["appointments_today"] == "2"
    assert admin_b2_kpis["active_clients"] == "2"
    assert admin_b2_kpis["low_stock"] == "2"
    assert admin_b2_ops["inventory_alerts"] == "2"
    assert admin_b2.payment_summary is not None
    assert admin_b2.payment_summary.today.upi == pytest.approx(4500.0)
    assert admin_b2.payment_summary.today.cash == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_fix_e_tax_inclusive_pos_vs_tax_exclusive_draft(audit_env):
    """
    Fix E: Frontdesk POS displayed service/product prices are tax-inclusive
    (effective total == subtotal - discount + tip), so tax_amount == 0 and no
    additive tax is fabricated in Invoice, Bill, get_bill_detail, list_bills,
    Dashboard, SalonEarnings, or MyEarnings; meanwhile draft/manual tax-exclusive
    invoices preserve additive tax calculations cleanly.
    """
    from app.services.my_earnings import MyEarningsService

    env = audit_env
    tid = env["tenant_id"]
    staff_a = env["staff_a"]
    fixed_now = datetime(2026, 12, 13, 13, 0, tzinfo=timezone.utc)

    # Configure a service with tax_rate = 18.0% and catalog POS price = Rs. 400
    svc_taxed = await Service.get(env["svc_facial"].id)
    svc_taxed.tax_rate = 18.0
    await svc_taxed.save()
    ss_taxed = await SalonService.get(env["salon_svc_facial"].id)
    ss_taxed.price = 400.0
    await ss_taxed.save()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r_pos = await ac.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": tid,
                "customer_id": str(env["customer"].id),
                "start_datetime": fixed_now.isoformat(),
                "services": [{"salon_service_id": str(ss_taxed.id), "staff_id": str(staff_a.id), "price": 400.0}],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "paid_amount": 400.0,
                "booking_source": "WALK_IN",
            },
        )
        assert r_pos.status_code == 201, r_pos.text
        appt_id = r_pos.json()["data"]["id"]

        inv = await Invoice.find_one({"appointment_id": appt_id, "is_deleted": False})
        bill = await Bill.find_one({"appointment_id": appt_id, "is_deleted": False})
        assert inv is not None and bill is not None
        await inv.set({"created_at": fixed_now, "finalized_at": fixed_now})
        for p in await Payment.find({"invoice_id": str(inv.id), "is_deleted": False}).to_list():
            await p.set({"payment_date": fixed_now, "created_at": fixed_now})

        # Invoice & Bill both store subtotal=400, tax_amount=0, total=400 (no double-added tax)
        assert inv.subtotal == pytest.approx(400.0)
        assert inv.tax_amount == pytest.approx(0.0)
        assert inv.total_amount == pytest.approx(400.0)
        assert inv.items[0].tax_rate == pytest.approx(0.0)
        assert bill.tax_amount == pytest.approx(0.0)
        assert bill.total_amount == pytest.approx(400.0)
        assert bill.items[0].line_total == pytest.approx(400.0)

        # Bill detail API does not fabricate additive tax onto tax-inclusive POS line
        detail_resp = await ac.get(f"/api/v1/billing/bills/{inv.id}")
        assert detail_resp.status_code == 200
        detail_data = detail_resp.json()["data"]
        assert detail_data["tax_amount"] == pytest.approx(0.0)
        assert detail_data["total_amount"] == pytest.approx(400.0)
        assert detail_data["services"][0]["tax_amount"] == pytest.approx(0.0)
        assert detail_data["services"][0]["line_total"] == pytest.approx(400.0)

        # SalonEarnings & MyEarnings agree with 400.0 and 0.0 tax
        report = await SalonEarningsService().get_report(env["owner"], month=12, year=2026)
        assert report.summary.total_revenue == pytest.approx(400.0)
        assert report.summary.taxes == pytest.approx(0.0)
        assert report.summary.staff_incentives == pytest.approx(40.0)

        txns = await MyEarningsService().list_transactions(staff_a, month=12, year=2026)
        assert txns.items[0].gross_amount == pytest.approx(400.0)
        assert txns.items[0].net_amount == pytest.approx(400.0)

        # Legacy POS invoice with erroneous tax_amount=72 while total_amount == 400
        # is also normalized in get_bill_detail and earnings reports (not double-counted)
        legacy_inv = Invoice(
            tenant_id=tid,
            salon_id=tid,
            customer_id=str(env["customer"].id),
            invoice_number="INV-LEG-TAX",
            status="PAID",
            payment_status="PAID",
            payment_method="CASH",
            items=[
                InvoiceItem(
                    item_type="SERVICE",
                    item_id=str(svc_taxed.id),
                    name="Gold Facial",
                    quantity=1,
                    unit_price=400.0,
                    discount=0.0,
                    tax_rate=18.0,
                    staff_id=str(staff_a.id),
                    staff_name="Anita Stylist",
                )
            ],
            subtotal=400.0,
            tax_amount=72.0,
            discount_amount=0.0,
            total_amount=400.0,
            paid_amount=400.0,
            remaining_amount=0.0,
            created_at=fixed_now,
            finalized_at=fixed_now,
        )
        await legacy_inv.insert()
        leg_detail = (await ac.get(f"/api/v1/billing/bills/{legacy_inv.id}")).json()["data"]
        assert leg_detail["tax_amount"] == pytest.approx(0.0)
        assert leg_detail["services"][0]["line_total"] == pytest.approx(400.0)

        # Draft/manual tax-exclusive invoice keeps additive tax intact (400 + 18% = 472)
        draft = await BillingService().create_draft_invoice(
            salon_id=tid,
            customer_id=str(env["customer"].id),
            appointment_id=None,
            items_payload=[
                {
                    "item_type": "SERVICE",
                    "item_id": str(svc_taxed.id),
                    "name": "Gold Facial",
                    "quantity": 1,
                    "unit_price": 400.0,
                    "discount": 0.0,
                    "tax_rate": 18.0,
                }
            ],
        )
        assert draft.tax_amount == pytest.approx(72.0)
        assert draft.total_amount == pytest.approx(472.0)


@pytest.mark.asyncio
async def test_blocker_1_branch_api_authorization_and_historical_tax_aggregation(audit_env):
    """
    Blocker 1 & Blocker 3:
    - Branch managers cannot bypass branch isolation by manipulating salon_id,
      salonId, branch_id, or branchId on /billing/bills or /appointments/* endpoints.
    - Org owners retain consolidated access across branches and per-branch filtering.
    - Historical tax-inclusive POS invoices (tax_amount=72, total_amount=400) do not
      inflate list_bills totals['total_tax'], while tax-exclusive finalized/bulk
      invoices preserve real additive GST.
    """
    from app.auth.rbac_config import ROLE_SALON_MANAGER

    env = audit_env
    tid = env["tenant_id"]
    branch_1 = str(ObjectId())
    branch_2 = str(ObjectId())
    now = datetime.now(timezone.utc)
    today_ist_date = now.astimezone(IST).strftime("%Y-%m-%d")

    await Salon(id=ObjectId(branch_1), tenant_id=tid, name="Branch 1", phone="9111111111", timezone="Asia/Kolkata").insert()
    await Salon(id=ObjectId(branch_2), tenant_id=tid, name="Branch 2", phone="9222222222", timezone="Asia/Kolkata").insert()

    mgr_1 = User(
        email="bm1@reconcile.com",
        hashed_password="x",
        role=ROLE_SALON_MANAGER,
        tenant_id=tid,
        branch_id=branch_1,
        first_name="Branch1",
        last_name="Mgr",
    )
    await mgr_1.insert()

    # Seed Branch 1 POS invoice (historical tax-inclusive bug: tax_amount=72 while total_amount=400)
    appt_1 = Appointment(
        tenant_id=tid, salon_id=branch_1, customer_id=str(env["customer"].id),
        staff_id=str(env["staff_a"].id), appointment_date=today_ist_date, appointment_time="11:00",
        start_datetime=now, end_datetime=now + timedelta(minutes=30), services=[],
        total_price=400.0, status="COMPLETED", payment_type="CASH", payment_status="PAID", paid_amount=400.0,
    )
    await appt_1.insert()
    inv_1 = Invoice(
        tenant_id=tid, salon_id=branch_1, customer_id=str(env["customer"].id),
        customer_name="Meera Kapoor", appointment_id=str(appt_1.id),
        invoice_number="INV-BR1-001", status="PAID", payment_status="PAID", payment_method="CASH",
        items=[InvoiceItem(item_type="SERVICE", item_id=str(env["svc_facial"].id), name="Facial", quantity=1, unit_price=400.0, tax_rate=18.0, discount=0.0, staff_id=str(env["staff_a"].id))],
        subtotal=400.0, tax_amount=72.0, discount_amount=0.0, total_amount=400.0, paid_amount=400.0, remaining_amount=0.0,
        created_at=now, finalized_at=now,
    )
    await inv_1.insert()

    # Seed Branch 2 tax-exclusive bulk/finalized invoice (subtotal=1000, tax=180, total=1180)
    appt_2 = Appointment(
        tenant_id=tid, salon_id=branch_2, customer_id=str(env["customer"].id),
        staff_id=str(env["staff_b"].id), appointment_date=today_ist_date, appointment_time="12:00",
        start_datetime=now, end_datetime=now + timedelta(minutes=30), services=[],
        total_price=1180.0, status="COMPLETED", payment_type="UPI", payment_status="PAID", paid_amount=1180.0,
    )
    await appt_2.insert()
    inv_2 = Invoice(
        tenant_id=tid, salon_id=branch_2, customer_id=str(env["customer"].id),
        customer_name="Meera Kapoor", appointment_id=str(appt_2.id),
        invoice_number="INV-BR2-001", status="PAID", payment_status="PAID", payment_method="UPI",
        items=[InvoiceItem(item_type="SERVICE", item_id=str(env["svc_cut"].id), name="Cut", quantity=1, unit_price=1000.0, tax_rate=18.0, discount=0.0, staff_id=str(env["staff_b"].id))],
        subtotal=1000.0, tax_amount=180.0, discount_amount=0.0, total_amount=1180.0, paid_amount=1180.0, remaining_amount=0.0,
        created_at=now, finalized_at=now,
    )
    await inv_2.insert()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # 1) Org Owner sees consolidated data (Branch 1 + Branch 2) AND accurate tax (only 180.0, not 252.0!)
        env["set_actor"](env["owner"])
        owner_all_bills = await ac.get(f"/api/v1/billing/bills?salon_id={tid}")
        assert owner_all_bills.status_code == 200
        owner_data = owner_all_bills.json()["data"]
        assert owner_data["total"] == 2
        assert owner_data["totals"]["total_amount"] == pytest.approx(1580.0)
        assert owner_data["totals"]["total_tax"] == pytest.approx(180.0)

        owner_all_appts = await ac.get(f"/api/v1/appointments/list?salon_id={tid}")
        assert owner_all_appts.status_code == 200
        assert {row["salon_id"] for row in owner_all_appts.json()["data"]["items"]} == {branch_1, branch_2}

        # Org Owner can also filter down strictly to Branch 1 or Branch 2
        owner_b1 = (await ac.get(f"/api/v1/billing/bills?salon_id={tid}&branch_id={branch_1}")).json()["data"]
        assert owner_b1["total"] == 1
        assert owner_b1["items"][0]["id"] == str(inv_1.id)
        assert owner_b1["items"][0]["tax_amount"] == pytest.approx(0.0)
        assert owner_b1["totals"]["total_tax"] == pytest.approx(0.0)

        # 2) Switch to Branch 1 Manager: cross-branch attempts MUST return 403
        env["set_actor"](mgr_1)
        for url in [
            f"/api/v1/billing/bills?salon_id={branch_2}",
            f"/api/v1/billing/bills?salonId={branch_2}",
            f"/api/v1/billing/bills?salon_id={branch_1}&branch_id={branch_2}",
            f"/api/v1/billing/bills?salon_id={branch_1}&branchId={branch_2}",
            f"/api/v1/billing/bills/{inv_2.id}",
            f"/api/v1/appointments/list?salon_id={branch_2}",
            f"/api/v1/appointments/list?salonId={branch_2}",
            f"/api/v1/appointments/list?salon_id={branch_1}&branchId={branch_2}",
            f"/api/v1/appointments/{appt_2.id}",
            f"/api/v1/appointments/today?salon_id={branch_2}",
            f"/api/v1/appointments/frontdesk/today?salon_id={branch_2}",
        ]:
            resp = await ac.get(url)
            assert resp.status_code == 403, f"Expected 403 for {url}, got {resp.status_code}: {resp.text}"

        # Manipulated mutations against Branch 2 must also return 403
        r_mut_create = await ac.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": branch_2,
                "customer_id": str(env["customer"].id),
                "start_datetime": now.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(env["staff_a"].id), "price": 500.0}],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "paid_amount": 500.0,
            },
        )
        assert r_mut_create.status_code == 403
        r_mut_status = await ac.put(
            f"/api/v1/appointments/{appt_2.id}/status",
            json={"status": "CANCELLED", "reason": "Unauthorized"},
        )
        assert r_mut_status.status_code == 403
        r_mut_pay = await ac.put(
            f"/api/v1/appointments/{appt_2.id}/payment",
            json={"payment_status": "PAID", "payment_type": "CASH"},
        )
        assert r_mut_pay.status_code == 403

        # Even if Branch 1 Manager sends tenant_id as salon_id, query is clamped strictly to branch_1!
        mgr_clamped = (await ac.get(f"/api/v1/billing/bills?salon_id={tid}")).json()["data"]
        assert mgr_clamped["total"] == 1
        assert mgr_clamped["items"][0]["id"] == str(inv_1.id)
        mgr_appts = (await ac.get(f"/api/v1/appointments/list?salon_id={tid}")).json()["data"]
        assert {row["salon_id"] for row in mgr_appts["items"]} == {branch_1}


@pytest.mark.asyncio
async def test_blocker_2_partial_refund_http_retry_different_keys_and_full_refund(audit_env):
    """
    Blocker 2: POST /api/v1/billing/payments/{id}/refund
    - Partial refund with idempotency_key succeeds cleanly.
    - Retrying the exact same request with same idempotency_key is idempotent (no 2nd refund).
    - Separate partial refund with a different idempotency_key succeeds.
    - Final remaining refund completes to REFUNDED with 0 customer balance & points.
    """
    env = audit_env
    tid = env["tenant_id"]
    fixed_now = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r_create = await ac.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": tid,
                "customer_id": str(env["customer"].id),
                "start_datetime": fixed_now.isoformat(),
                "services": [{"salon_service_id": str(env["salon_svc_cut"].id), "staff_id": str(env["staff_a"].id), "price": 2000.0}],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "paid_amount": 2000.0,
                "booking_source": "WALK_IN",
            },
        )
        assert r_create.status_code == 201
        inv = await Invoice.find_one({"appointment_id": r_create.json()["data"]["id"], "is_deleted": False})
        pmt = await Payment.find_one({"invoice_id": str(inv.id), "is_deleted": False})
        assert pmt is not None

        # 1) Partial refund Rs. 600
        r1 = await ac.post(
            f"/api/v1/billing/payments/{pmt.id}/refund",
            json={"amount": 600.0, "reason": "Partial 1", "idempotency_key": "http-ref-1"},
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["refunded_amount"] == pytest.approx(600.0)
        cust = await Customer.get(env["customer"].id)
        assert cust.total_spent == pytest.approx(1400.0)
        assert cust.reward_points == 50

        # 2) Retry exact same request (same idempotency_key) -> must NOT refund another 600!
        r1_retry = await ac.post(
            f"/api/v1/billing/payments/{pmt.id}/refund",
            json={"amount": 600.0, "reason": "Partial 1", "idempotency_key": "http-ref-1"},
        )
        assert r1_retry.status_code == 200, r1_retry.text
        assert r1_retry.json()["refunded_amount"] == pytest.approx(600.0)
        cust_after_retry = await Customer.get(env["customer"].id)
        assert cust_after_retry.total_spent == pytest.approx(1400.0)
        assert cust_after_retry.reward_points == 50

        # 3) Second partial refund Rs. 400 with a NEW key -> total refunded 1000
        r2 = await ac.post(
            f"/api/v1/billing/payments/{pmt.id}/refund",
            json={"amount": 400.0, "reason": "Partial 2", "idempotency_key": "http-ref-2"},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["refunded_amount"] == pytest.approx(1000.0)
        cust_p2 = await Customer.get(env["customer"].id)
        assert cust_p2.total_spent == pytest.approx(1000.0)
        assert cust_p2.reward_points == 50

        # 4) Full refund of remaining Rs. 1000 with NEW key -> REFUNDED, 0 spend & 0 pts
        r3 = await ac.post(
            f"/api/v1/billing/payments/{pmt.id}/refund",
            json={"amount": 1000.0, "reason": "Full remainder", "idempotency_key": "http-ref-3"},
        )
        assert r3.status_code == 200, r3.text
        assert r3.json()["refunded_amount"] == pytest.approx(2000.0)
        assert r3.json()["status"] == "REFUNDED"
        cust_full = await Customer.get(env["customer"].id)
        assert cust_full.total_spent == pytest.approx(0.0)
        assert cust_full.reward_points == 0
