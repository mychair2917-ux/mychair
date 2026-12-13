"""
Comprehensive End-to-End Test Suite for Staff & Manager Work Performance & Earnings Dashboard.

Covers all acceptance scenarios A-H:
- Scenario A: 2 services worth ₹500 each -> service value ₹1,000, 10% commission -> ₹100; Dashboard and My Earnings match.
- Scenario B: Multi-staff bill -> each staff gets only their attributable service value & commission.
- Scenario C: Split payment (₹500 CASH + ₹500 UPI on ₹1,000 bill) -> service value ₹1,000, commission ₹100 (no duplication/division).
- Scenario D: Bill edited after completion -> totals update without duplicate records.
- Scenario E: Bill refunded (partial/full) or appointment cancelled -> earnings & service values adjust accurately.
- Scenario F: Staff isolation -> Staff A and Staff B see only their own private earnings (403 on cross-staff inspection).
- Scenario G: Manager dashboard -> Manager sees own service value & earnings + authorized team performance (no owner-only profit/cost exposure; respects revoked permissions).
- Scenario H: Salon timezone & date/month boundaries (IST midnight boundary accuracy).
- Plus: Line-level discounts not double-subtracted, tips excluded from service commission, locked Payroll snapshot rate preserved when user commission rate changes later.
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
        pass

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
)
from app.core import tenant_context
from app.core.exceptions import SalonERPException
from app.db.connection import BEANIE_MODELS
from app.middleware.tenant import TenantMiddleware
from app.models.appointment import Appointment
from app.models.billing import Invoice, InvoiceItem, Payment
from app.models.customer import Customer
from app.models.payroll import Payroll
from app.models.salon import Salon
from app.models.salon_service import SalonService
from app.models.service import Service
from app.models.tenant import Tenant
from app.models.user import User
from app.services.billing import BillingService
from app.services.incentive import IncentiveCalculationService, StaffIncentiveConfig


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

    test_app.include_router(appointments.router, prefix="/api/v1/appointments")
    test_app.include_router(billing.router, prefix="/api/v1/billing")
    test_app.include_router(dashboard.router, prefix="/api/v1/dashboard")
    test_app.include_router(my_earnings.router, prefix="/api/v1/my-earnings")
    return test_app


app = _build_test_app()


@pytest.fixture
async def earnings_env():
    client = AsyncMongoMockClient()
    db = client["mychair_test_earnings_dashboard_e2e"]
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    salon_a_oid = ObjectId("607f1f77bcf86cd799439021")
    tenant_id = str(salon_a_oid)

    tenant = Tenant(
        id=salon_a_oid,
        name="Aura Salon",
        slug="aura-salon",
        owner_email="owner@aura.com",
        timezone="Asia/Kolkata",
        currency="INR",
    )
    await tenant.insert()

    salon = Salon(
        name="Aura Salon Main",
        phone="9999999999",
        tenant_id=tenant_id,
        timezone="Asia/Kolkata",
    )
    await salon.insert()

    owner = User(
        email="owner@aura.com",
        hashed_password="x",
        role=ROLE_SALON_OWNER,
        tenant_id=tenant_id,
        first_name="Vikram",
        last_name="Owner",
    )
    await owner.insert()

    manager = User(
        email="manager@aura.com",
        hashed_password="x",
        role=ROLE_SALON_MANAGER,
        tenant_id=tenant_id,
        first_name="Meera",
        last_name="Manager",
        incentive_base=True,
        service_incentive_percent=15.0,
        product_incentive_percent=5.0,
    )
    await manager.insert()

    staff_a = User(
        email="anita@aura.com",
        hashed_password="x",
        role=ROLE_EMPLOYEE,
        tenant_id=tenant_id,
        first_name="Anita",
        last_name="Stylist",
        incentive_base=True,
        service_incentive_percent=10.0,
        product_incentive_percent=5.0,
    )
    await staff_a.insert()

    staff_b = User(
        email="rohit@aura.com",
        hashed_password="x",
        role=ROLE_EMPLOYEE,
        tenant_id=tenant_id,
        first_name="Rohit",
        last_name="Colorist",
        incentive_base=True,
        service_incentive_percent=20.0,
        product_incentive_percent=10.0,
    )
    await staff_b.insert()

    customer = Customer(
        tenant_id=tenant_id,
        first_name="Priya",
        last_name="Sharma",
        phone="9876543210",
    )
    await customer.insert()

    svc_haircut = Service(
        tenant_id=tenant_id,
        name="Haircut",
        category="Hair",
        price=500.0,
        duration_minutes=30,
        tax_rate=0.0,
    )
    await svc_haircut.insert()

    svc_facial = Service(
        tenant_id=tenant_id,
        name="Facial",
        category="Skin",
        price=500.0,
        duration_minutes=45,
        tax_rate=0.0,
    )
    await svc_facial.insert()

    salon_svc_haircut = SalonService(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        service_id=str(svc_haircut.id),
        price=500.0,
    )
    await salon_svc_haircut.insert()

    salon_svc_facial = SalonService(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        service_id=str(svc_facial.id),
        price=500.0,
    )
    await salon_svc_facial.insert()

    active_actor = {"user": staff_a, "perms": default_permissions_for_role(ROLE_EMPLOYEE)}

    def _override_user():
        return active_actor["user"]

    def _override_perms():
        return active_actor["perms"]

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_merged_permissions] = _override_perms

    def set_actor(u: User, perms=None):
        active_actor["user"] = u
        active_actor["perms"] = perms if perms is not None else default_permissions_for_role(u.role)

    with patch(
        "app.services.plan_service.PlanService.is_feature_enabled_for_tenant",
        new=AsyncMock(return_value=True),
    ):
        yield {
            "tenant_id": tenant_id,
            "owner": owner,
            "manager": manager,
            "staff_a": staff_a,
            "staff_b": staff_b,
            "customer": customer,
            "salon_svc_haircut": salon_svc_haircut,
            "salon_svc_facial": salon_svc_facial,
            "set_actor": set_actor,
        }

    app.dependency_overrides.clear()
    tenant_context.clear_context()


@pytest.mark.asyncio
async def test_scenario_a_service_value_vs_earnings_consistency(earnings_env):
    """
    Scenario A:
    - 2 services worth ₹500 each -> Service Value = ₹1,000.
    - 10% commission -> My Earnings = ₹100.
    - Dashboard and My Earnings match 100%.
    """
    env = earnings_env
    tenant_id = env["tenant_id"]
    staff_a = env["staff_a"]
    customer = env["customer"]

    billing_svc = BillingService()
    tenant_context.set_tenant_id(tenant_id)
    tenant_context.set_user_id(str(env["manager"].id))

    await billing_svc.create_invoice_from_appointment(
        appointment_id=str(ObjectId()),
        salon_id=tenant_id,
        salon_name="Aura Salon",
        salon_phone="9999999999",
        salon_address="MG Road",
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        customer_phone=customer.phone,
        services=[
            {
                "service_id": env["salon_svc_haircut"].service_id,
                "name": "Haircut",
                "price": 500.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_a.id),
                "staff_name": "Anita Stylist",
            },
            {
                "service_id": env["salon_svc_facial"].service_id,
                "name": "Facial",
                "price": 500.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_a.id),
                "staff_name": "Anita Stylist",
            },
        ],
        products=[],
        payment_status="PAID",
        payment_method="CASH",
        total_amount=1000.0,
        paid_amount=1000.0,
        tips=[{"staff_id": str(staff_a.id), "staff_name": "Anita Stylist", "amount": 50.0}],
    )

    env["set_actor"](staff_a)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        dash_res = await ac.get("/api/v1/dashboard")
        assert dash_res.status_code == 200, dash_res.text
        dash = dash_res.json()["data"]
        pe = dash["personal_earnings"]
        assert pe["today_services_count"] == 2
        assert pe["today_service_value"] == 1000.0
        assert pe["today_earnings"] == 100.0
        assert pe["month_services_count"] == 2
        assert pe["month_service_value"] == 1000.0
        assert pe["month_earnings"] == 100.0
        assert len(pe["recent_services"]) == 2

        me_sum_res = await ac.get("/api/v1/my-earnings/summary?period=monthly")
        assert me_sum_res.status_code == 200, me_sum_res.text
        me_sum = me_sum_res.json()["data"]
        assert me_sum["today_services_count"] == pe["today_services_count"] == 2
        assert me_sum["today_service_value"] == pe["today_service_value"] == 1000.0
        assert me_sum["today_earnings"] == pe["today_earnings"] == 100.0
        assert me_sum["month_services_count"] == pe["month_services_count"] == 2
        assert me_sum["month_service_value"] == pe["month_service_value"] == 1000.0
        assert me_sum["month_earnings_to_date"] == pe["month_earnings"] == 100.0

        tx_res = await ac.get("/api/v1/my-earnings/transactions?period=monthly")
        assert tx_res.status_code == 200
        tx = tx_res.json()["data"]
        assert tx["total"] == 2
        assert tx["today_service_value"] == 1000.0
        assert tx["today_earnings"] == 100.0
        assert all(item["earning_status"] == "EARNED" for item in tx["items"])


@pytest.mark.asyncio
async def test_scenario_b_and_f_multi_staff_bill_and_isolation(earnings_env):
    """
    Scenario B + Scenario F:
    - One bill with Haircut (₹500, Staff A @ 10%) and Facial (₹500, Staff B @ 20%).
    - Staff A sees ₹500 value / ₹50 earnings.
    - Staff B sees ₹500 value / ₹100 earnings.
    - Staff A cannot inspect Staff B's earnings (403).
    """
    env = earnings_env
    tenant_id = env["tenant_id"]
    staff_a = env["staff_a"]
    staff_b = env["staff_b"]
    customer = env["customer"]

    billing_svc = BillingService()
    tenant_context.set_tenant_id(tenant_id)

    await billing_svc.create_invoice_from_appointment(
        appointment_id=str(ObjectId()),
        salon_id=tenant_id,
        salon_name="Aura Salon",
        salon_phone="9999999999",
        salon_address="MG Road",
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        customer_phone=customer.phone,
        services=[
            {
                "service_id": env["salon_svc_haircut"].service_id,
                "name": "Haircut",
                "price": 500.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_a.id),
                "staff_name": "Anita Stylist",
            },
            {
                "service_id": env["salon_svc_facial"].service_id,
                "name": "Facial",
                "price": 500.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_b.id),
                "staff_name": "Rohit Colorist",
            },
        ],
        products=[],
        payment_status="PAID",
        payment_method="UPI",
        total_amount=1000.0,
        paid_amount=1000.0,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        env["set_actor"](staff_a)
        r_a_dash = await ac.get("/api/v1/dashboard")
        assert r_a_dash.status_code == 200
        a_pe = r_a_dash.json()["data"]["personal_earnings"]
        assert r_a_dash.json()["data"]["team_performance"] is None
        assert a_pe["today_services_count"] == 1
        assert a_pe["today_service_value"] == 500.0
        assert a_pe["today_earnings"] == 50.0

        # Staff A blocked from inspecting Staff B
        r_forbid = await ac.get(f"/api/v1/my-earnings/summary?employeeId={staff_b.id}")
        assert r_forbid.status_code == 403

        env["set_actor"](staff_b)
        r_b_dash = await ac.get("/api/v1/dashboard")
        assert r_b_dash.status_code == 200
        b_pe = r_b_dash.json()["data"]["personal_earnings"]
        assert b_pe["today_services_count"] == 1
        assert b_pe["today_service_value"] == 500.0
        assert b_pe["today_earnings"] == 100.0


@pytest.mark.asyncio
async def test_scenario_c_split_payment_no_duplication(earnings_env):
    """
    Scenario C:
    - ₹1,000 bill paid with ₹500 CASH + ₹500 UPI.
    - Service value remains ₹1,000, commission remains ₹100 (not duplicated or halved).
    """
    env = earnings_env
    tenant_id = env["tenant_id"]
    staff_a = env["staff_a"]
    customer = env["customer"]

    billing_svc = BillingService()
    tenant_context.set_tenant_id(tenant_id)

    inv = await billing_svc.create_invoice_from_appointment(
        appointment_id=str(ObjectId()),
        salon_id=tenant_id,
        salon_name="Aura Salon",
        salon_phone="9999999999",
        salon_address="MG Road",
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        customer_phone=customer.phone,
        services=[
            {
                "service_id": env["salon_svc_haircut"].service_id,
                "name": "Haircut",
                "price": 500.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_a.id),
                "staff_name": "Anita Stylist",
            },
            {
                "service_id": env["salon_svc_facial"].service_id,
                "name": "Facial",
                "price": 500.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_a.id),
                "staff_name": "Anita Stylist",
            },
        ],
        products=[],
        payment_status="PARTIALLY_PAID",
        payment_method="CASH",
        total_amount=1000.0,
        paid_amount=500.0,
    )
    await billing_svc.record_payment(
        invoice_id=str(inv.id),
        amount=500.0,
        payment_method="UPI",
        transaction_reference="UPI-SPLIT-01",
    )

    env["set_actor"](staff_a)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.get("/api/v1/my-earnings/summary?period=monthly")
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["today_services_count"] == 2
        assert data["today_service_value"] == 1000.0
        assert data["today_earnings"] == 100.0


@pytest.mark.asyncio
async def test_scenario_d_and_e_bill_edit_refund_and_cancellation(earnings_env):
    """
    Scenario D + Scenario E:
    - Edit bill after completion: totals update cleanly with zero duplicates.
    - Partial refund (₹300 refunded of ₹1,000) -> net value ₹700, commission ₹70 (not double-subtracted!).
    - Full refund / cancellation -> net value ₹0, commission ₹0.
    """
    env = earnings_env
    tenant_id = env["tenant_id"]
    staff_a = env["staff_a"]
    customer = env["customer"]

    billing_svc = BillingService()
    tenant_context.set_tenant_id(tenant_id)

    appt_id = str(ObjectId())
    inv = await billing_svc.create_invoice_from_appointment(
        appointment_id=appt_id,
        salon_id=tenant_id,
        salon_name="Aura Salon",
        salon_phone="9999999999",
        salon_address="MG Road",
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        customer_phone=customer.phone,
        services=[
            {
                "service_id": env["salon_svc_haircut"].service_id,
                "name": "Haircut",
                "price": 500.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_a.id),
                "staff_name": "Anita Stylist",
            }
        ],
        products=[],
        payment_status="PAID",
        payment_method="CASH",
        total_amount=500.0,
        paid_amount=500.0,
    )

    # Edit bill to ₹1,000
    await billing_svc.update_invoice_from_appointment(
        appointment_id=appt_id,
        salon_id=tenant_id,
        salon_name="Aura Salon",
        salon_phone="9999999999",
        salon_address="MG Road",
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        customer_phone=customer.phone,
        services=[
            {
                "service_id": env["salon_svc_haircut"].service_id,
                "name": "Haircut",
                "price": 1000.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_a.id),
                "staff_name": "Anita Stylist",
            }
        ],
        products=[],
        payment_status="PAID",
        payment_method="CASH",
        total_amount=1000.0,
        paid_amount=1000.0,
    )

    env["set_actor"](staff_a)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        after_edit = (await ac.get("/api/v1/my-earnings/summary")).json()["data"]
        assert after_edit["today_services_count"] == 1
        assert after_edit["today_service_value"] == 1000.0
        assert after_edit["today_earnings"] == 100.0

        # Partial refund ₹300 -> ₹700 net value, ₹70 earnings
        pmt = await Payment.find_one({"invoice_id": str(inv.id), "is_deleted": False})
        assert pmt is not None
        await billing_svc.record_refund(str(pmt.id), 300.0, "Partial dissatisfaction")

        after_partial_refund = (await ac.get("/api/v1/my-earnings/summary")).json()["data"]
        assert after_partial_refund["today_service_value"] == 700.0
        assert after_partial_refund["today_earnings"] == 70.0

        tx_partial = (await ac.get("/api/v1/my-earnings/transactions")).json()["data"]
        assert tx_partial["items"][0]["earning_status"] == "PARTIALLY_REFUNDED"

        # Cancel/Void invoice -> ₹0 net value, ₹0 earnings
        await billing_svc.cancel_invoice(str(inv.id), reason="Cancelled")
        after_cancel = (await ac.get("/api/v1/my-earnings/summary")).json()["data"]
        assert after_cancel["today_services_count"] == 0
        assert after_cancel["today_service_value"] == 0.0
        assert after_cancel["today_earnings"] == 0.0

        tx_cancel = (await ac.get("/api/v1/my-earnings/transactions")).json()["data"]
        assert tx_cancel["items"][0]["earning_status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_scenario_g_manager_dashboard_and_permissions(earnings_env):
    """
    Scenario G:
    - Manager sees own service value (₹1,000) & own earnings (₹150 @ 15%).
    - Manager sees today & monthly overall staff service value (₹1,500) & staff earnings (₹200 = ₹50 + ₹150? Let's check exact values!).
    - Manager can inspect Staff A's earnings, CANNOT inspect Owner's earnings, CANNOT view owner-only salon report.
    - When `employees` permission is disabled for manager, `team_performance` is hidden.
    """
    env = earnings_env
    tenant_id = env["tenant_id"]
    manager = env["manager"]
    owner = env["owner"]
    staff_a = env["staff_a"]
    staff_b = env["staff_b"]
    customer = env["customer"]

    billing_svc = BillingService()
    tenant_context.set_tenant_id(tenant_id)

    # Manager performs ₹1,000 service -> 15% = ₹150
    # Staff A performs ₹500 service -> 10% = ₹50
    # Staff B performs ₹1,000 service -> 20% = ₹200
    await billing_svc.create_invoice_from_appointment(
        appointment_id=str(ObjectId()),
        salon_id=tenant_id,
        salon_name="Aura Salon",
        salon_phone="9999999999",
        salon_address="MG Road",
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        customer_phone=customer.phone,
        services=[
            {
                "service_id": env["salon_svc_haircut"].service_id,
                "name": "Haircut",
                "price": 1000.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(manager.id),
                "staff_name": "Meera Manager",
            },
            {
                "service_id": env["salon_svc_haircut"].service_id,
                "name": "Haircut",
                "price": 500.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_a.id),
                "staff_name": "Anita Stylist",
            },
            {
                "service_id": env["salon_svc_facial"].service_id,
                "name": "Facial",
                "price": 1000.0,
                "tax_rate": 0.0,
                "discount": 0.0,
                "staff_id": str(staff_b.id),
                "staff_name": "Rohit Colorist",
            },
        ],
        products=[],
        payment_status="PAID",
        payment_method="UPI",
        total_amount=2500.0,
        paid_amount=2500.0,
    )

    env["set_actor"](manager)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.get("/api/v1/dashboard")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["role_view"] == "manager"

        pe = data["personal_earnings"]
        assert pe["today_service_value"] == 1000.0
        assert pe["today_earnings"] == 150.0
        assert pe["month_service_value"] == 1000.0
        assert pe["month_earnings"] == 150.0

        tp = data["team_performance"]
        assert tp is not None
        assert tp["today_services_count"] == 2
        assert tp["today_service_value"] == 1500.0
        assert tp["today_staff_earnings"] == 250.0
        assert tp["month_services_count"] == 2
        assert tp["month_service_value"] == 1500.0
        assert tp["month_staff_earnings"] == 250.0
        assert len(tp["staff_breakdown"]) == 2

        # Manager can inspect Staff A
        r_staff = await ac.get(f"/api/v1/my-earnings/summary?employeeId={staff_a.id}")
        assert r_staff.status_code == 200
        assert r_staff.json()["data"]["today_service_value"] == 500.0
        assert r_staff.json()["data"]["today_earnings"] == 50.0

        # Manager CANNOT inspect Owner
        r_owner = await ac.get(f"/api/v1/my-earnings/summary?employeeId={owner.id}")
        assert r_owner.status_code == 403

        # Manager CANNOT access owner-only salon report
        r_salon_rep = await ac.get("/api/v1/my-earnings/salon/report")
        assert r_salon_rep.status_code == 403

        # When `employees` permission is revoked for manager, team_performance is omitted
        revoked_perms = default_permissions_for_role(ROLE_SALON_MANAGER)
        revoked_perms["employees"] = False
        env["set_actor"](manager, perms=revoked_perms)
        res_revoked = await ac.get("/api/v1/dashboard")
        assert res_revoked.status_code == 200
        assert res_revoked.json()["data"]["team_performance"] is None
        assert res_revoked.json()["data"]["personal_earnings"]["today_earnings"] == 150.0


@pytest.mark.asyncio
async def test_scenario_h_timezone_boundaries_and_historical_snapshot(earnings_env):
    """
    Scenario H + Line Discount + Historical Payroll Snapshot:
    - Invoice at 2026-12-01 00:30 IST (= 2026-11-30 19:00 UTC) MUST count in Dec 2026 (IST), NOT Nov 2026!
    - Invoice at 2026-12-07 01:00 IST (= 2026-12-06 19:30 UTC) MUST count in Today (Dec 7 IST).
    - Line discount of ₹100 on ₹600 service is NOT double-subtracted (net = ₹500, 10% = ₹50).
    - Locked Payroll snapshot for Nov 2026 (10%) prevents later User rate change (to 25%) from altering Nov 2026 historical earnings.
    """
    env = earnings_env
    tenant_id = env["tenant_id"]
    staff_a = env["staff_a"]
    customer = env["customer"]
    ist = ZoneInfo("Asia/Kolkata")

    # 1. Invoice on Dec 1, 2026 00:30 IST (Nov 30 19:00 UTC) with line discount ₹100
    dec1_ist_utc = datetime(2026, 12, 1, 0, 30, 0, tzinfo=ist).astimezone(timezone.utc)
    inv_dec1 = Invoice(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        invoice_number="INV-DEC1-001",
        status="FINALIZED",
        payment_status="PAID",
        payment_method="CASH",
        items=[
            InvoiceItem(
                item_type="SERVICE",
                item_id=env["salon_svc_haircut"].service_id,
                name="Haircut",
                quantity=1,
                unit_price=600.0,
                discount=100.0,
                tax_rate=0.0,
                staff_id=str(staff_a.id),
                staff_name="Anita Stylist",
            )
        ],
        subtotal=600.0,
        discount_amount=100.0,
        total_amount=500.0,
        paid_amount=500.0,
        remaining_amount=0.0,
        finalized_at=dec1_ist_utc,
        created_at=dec1_ist_utc,
    )
    await inv_dec1.insert()

    # 2. Invoice on Dec 7, 2026 01:00 IST (Dec 6 19:30 UTC)
    dec7_ist_utc = datetime(2026, 12, 7, 1, 0, 0, tzinfo=ist).astimezone(timezone.utc)
    inv_dec7 = Invoice(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        invoice_number="INV-DEC7-001",
        status="FINALIZED",
        payment_status="PAID",
        payment_method="UPI",
        items=[
            InvoiceItem(
                item_type="SERVICE",
                item_id=env["salon_svc_facial"].service_id,
                name="Facial",
                quantity=1,
                unit_price=500.0,
                discount=0.0,
                tax_rate=0.0,
                staff_id=str(staff_a.id),
                staff_name="Anita Stylist",
            )
        ],
        subtotal=500.0,
        discount_amount=0.0,
        total_amount=500.0,
        paid_amount=500.0,
        remaining_amount=0.0,
        finalized_at=dec7_ist_utc,
        created_at=dec7_ist_utc,
    )
    await inv_dec7.insert()

    # 3. Historical Nov 2026 invoice + locked Payroll @ 10%
    nov15_ist_utc = datetime(2026, 11, 15, 14, 0, 0, tzinfo=ist).astimezone(timezone.utc)
    inv_nov = Invoice(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        invoice_number="INV-NOV-001",
        status="FINALIZED",
        payment_status="PAID",
        payment_method="CASH",
        items=[
            InvoiceItem(
                item_type="SERVICE",
                item_id=env["salon_svc_haircut"].service_id,
                name="Haircut",
                quantity=1,
                unit_price=1000.0,
                discount=0.0,
                tax_rate=0.0,
                staff_id=str(staff_a.id),
                staff_name="Anita Stylist",
            )
        ],
        subtotal=1000.0,
        discount_amount=0.0,
        total_amount=1000.0,
        paid_amount=1000.0,
        remaining_amount=0.0,
        finalized_at=nov15_ist_utc,
        created_at=nov15_ist_utc,
    )
    await inv_nov.insert()

    nov_payroll = Payroll(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        employee_id=str(staff_a.id),
        employee_name="Anita Stylist",
        employee_role=ROLE_EMPLOYEE,
        month=11,
        year=2026,
        base_salary=15000.0,
        service_incentive_percent=10.0,
        product_incentive_percent=5.0,
        service_sales_total=1000.0,
        service_incentive=100.0,
        final_salary=15100.0,
        final_paid_amount=15100.0,
        payment_status="PAID",
        is_locked=True,
    )
    await nov_payroll.insert()

    # Later, change staff_a's live service_incentive_percent to 25%
    staff_a.service_incentive_percent = 25.0
    await staff_a.save()

    fixed_now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=ist).astimezone(timezone.utc)
    env["set_actor"](staff_a)

    with patch("app.services.my_earnings.now_utc", return_value=fixed_now):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            # December summary in IST: both Dec 1 (00:30 IST) and Dec 7 (01:00 IST) included!
            # Total Dec service value = 500 + 500 = 1000; 25% commission = 250.
            # Today (Dec 7 IST) = 500 value, 125 commission.
            dec_res = (await ac.get("/api/v1/my-earnings/summary?month=12&year=2026&period=monthly")).json()["data"]
            assert dec_res["today_services_count"] == 1
            assert dec_res["today_service_value"] == 500.0
            assert dec_res["today_earnings"] == 125.0
            assert dec_res["month_services_count"] == 2
            assert dec_res["month_service_value"] == 1000.0
            assert dec_res["month_earnings_to_date"] == 250.0

            # November summary in IST: ONLY Nov 15 invoice (NOT Dec 1 00:30 IST!),
            # AND locked Payroll 10% rate preserved (₹100, NOT 25% = ₹250!)
            nov_res = (await ac.get("/api/v1/my-earnings/summary?month=11&year=2026&period=monthly")).json()["data"]
            assert nov_res["month_services_count"] == 1
            assert nov_res["month_service_value"] == 1000.0
            assert nov_res["month_earnings_to_date"] == 100.0
            # Today's figures remain accurate even when viewing historical month!
            assert nov_res["today_service_value"] == 500.0
            assert nov_res["today_earnings"] == 125.0

            nov_tx = (await ac.get("/api/v1/my-earnings/transactions?month=11&year=2026&period=monthly")).json()["data"]
            assert nov_tx["items"][0]["earning_status"] == "SETTLED"
            assert nov_tx["items"][0]["commission_rate_pct"] == 10.0


def test_line_discount_not_double_subtracted():
    """Verify IncentiveCalculationService does not double-subtract line-level discount."""
    from types import SimpleNamespace

    inv = SimpleNamespace(
        id="inv-disc-1",
        salon_id="s1",
        customer_id="c1",
        invoice_number="INV-DISC-1",
        status="FINALIZED",
        payment_status="PAID",
        items=[
            SimpleNamespace(
                item_type="SERVICE",
                item_id="svc-1",
                name="Haircut",
                quantity=1,
                unit_price=600.0,
                discount=100.0,
                tax_rate=0.0,
                staff_id="staff-1",
                staff_name="Anita",
            )
        ],
        subtotal=600.0,
        discount_amount=100.0,
        total_amount=500.0,
        paid_amount=500.0,
    )
    cfg = {"staff-1": StaffIncentiveConfig(incentive_base=True, service_incentive_percent=10.0)}
    summary = IncentiveCalculationService.calculate_invoice_incentives(inv, cfg)
    assert summary.lines[0].sales_subtotal == 500.0
    assert summary.lines[0].net_collected_sales == 500.0
    assert summary.lines[0].incentive_amount == 50.0


@pytest.mark.asyncio
async def test_single_source_of_truth_payroll_and_salon_earnings(earnings_env):
    """
    Verify single source of truth across DashboardService, MyEarningsService,
    SalonEarningsService, and PayrollService.preview_payroll for the same month.
    """
    from app.services.payroll import PayrollService
    from app.services.salon_earnings import SalonEarningsService

    env = earnings_env
    tenant_id = env["tenant_id"]
    owner = env["owner"]
    staff_a = env["staff_a"]
    staff_b = env["staff_b"]
    customer = env["customer"]

    ist = ZoneInfo("Asia/Kolkata")
    dec_noon_utc = datetime(2026, 12, 7, 12, 0, 0, tzinfo=ist).astimezone(timezone.utc)

    inv = Invoice(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        invoice_number="INV-SSOT-1",
        status="FINALIZED",
        payment_status="PAID",
        payment_method="CASH",
        items=[
            InvoiceItem(
                item_type="SERVICE",
                item_id=env["salon_svc_haircut"].service_id,
                name="Haircut",
                quantity=1,
                unit_price=1000.0,
                discount=0.0,
                tax_rate=0.0,
                staff_id=str(staff_a.id),
                staff_name="Anita Stylist",
            ),
            InvoiceItem(
                item_type="SERVICE",
                item_id=env["salon_svc_facial"].service_id,
                name="Facial",
                quantity=1,
                unit_price=500.0,
                discount=0.0,
                tax_rate=0.0,
                staff_id=str(staff_b.id),
                staff_name="Rohit Colorist",
            ),
        ],
        subtotal=1500.0,
        discount_amount=0.0,
        total_amount=1500.0,
        paid_amount=1500.0,
        remaining_amount=0.0,
        finalized_at=dec_noon_utc,
        created_at=dec_noon_utc,
    )
    await inv.insert()

    payroll_svc = PayrollService()
    salon_earnings_svc = SalonEarningsService()

    with (
        patch("app.services.my_earnings.now_utc", return_value=dec_noon_utc),
        patch("app.services.salon_earnings.now_utc", return_value=dec_noon_utc),
    ):
        preview = await payroll_svc.preview_payroll(owner, month=12, year=2026)
        report = await salon_earnings_svc.get_report(owner, month=12, year=2026, period="monthly")

    by_emp = {item.employee_id: item for item in preview.items}
    assert by_emp[str(staff_a.id)].calculation_log["service_sales_total"] == 1000.0
    assert by_emp[str(staff_a.id)].service_incentive == 100.0  # 10%
    assert by_emp[str(staff_b.id)].calculation_log["service_sales_total"] == 500.0
    assert by_emp[str(staff_b.id)].service_incentive == 100.0   # 20%

    by_staff_report = {row.staff_id: row for row in report.staff_performance}
    assert by_staff_report[str(staff_a.id)].service_revenue == 1000.0
    assert by_staff_report[str(staff_a.id)].incentive == 100.0
    assert by_staff_report[str(staff_b.id)].service_revenue == 500.0
    assert by_staff_report[str(staff_b.id)].incentive == 100.0
    assert report.summary.staff_incentives == 200.0

    env["set_actor"](staff_a)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        me_a = (await ac.get("/api/v1/my-earnings/summary?month=12&year=2026&period=monthly")).json()["data"]
        assert me_a["month_service_value"] == 1000.0
        assert me_a["month_earnings_to_date"] == 100.0


@pytest.mark.asyncio
async def test_legacy_invoice_without_finalized_at_super_admin_and_zero_state(earnings_env):
    """
    Production safety audit regressions:
    - Legacy invoice missing finalized_at still aggregates via created_at fallback.
    - Super admin inspecting an employee even when tenant_context='system' gets that employee's tenant data.
    - Revoking my_earnings custom permission hides personal_earnings from employee dashboard.
    - Zero-activity month returns clean zero state.
    """
    from app.auth.rbac_config import ROLE_EMPLOYEE, ROLE_SUPER_ADMIN
    from app.auth.module_permission_registry import default_permissions_for_role
    from app.models.user import User

    env = earnings_env
    tenant_id = env["tenant_id"]
    staff_a = env["staff_a"]
    customer = env["customer"]

    ist = ZoneInfo("Asia/Kolkata")
    oct_dt = datetime(2026, 10, 10, 14, 0, 0, tzinfo=ist).astimezone(timezone.utc)
    legacy_inv = Invoice(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        customer_id=str(customer.id),
        customer_name=customer.full_name,
        invoice_number="INV-LEGACY-1",
        status="FINALIZED",
        payment_status="PAID",
        payment_method="CASH",
        items=[
            InvoiceItem(
                item_type="SERVICE",
                item_id=env["salon_svc_haircut"].service_id,
                name="Haircut",
                quantity=1,
                unit_price=800.0,
                discount=0.0,
                tax_rate=0.0,
                staff_id=str(staff_a.id),
                staff_name="Anita Stylist",
            )
        ],
        subtotal=800.0,
        discount_amount=0.0,
        total_amount=800.0,
        paid_amount=800.0,
        remaining_amount=0.0,
        finalized_at=None,
        created_at=oct_dt,
    )
    await legacy_inv.insert()
    await legacy_inv.set({"created_at": oct_dt})

    super_admin = User(
        email="super@mychair.com",
        hashed_password="x",
        role=ROLE_SUPER_ADMIN,
        tenant_id=None,
        first_name="Super",
        last_name="Admin",
    )
    await super_admin.insert()

    env["set_actor"](super_admin)
    # Simulate super_admin request without X-Tenant-ID where tenant_context is 'system'
    tenant_context.set_tenant_id("system")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        sa_res = await ac.get(
            f"/api/v1/my-earnings/summary?month=10&year=2026&period=monthly&employeeId={staff_a.id}"
        )
        assert sa_res.status_code == 200, sa_res.text
        sa_data = sa_res.json()["data"]
        assert sa_data["month_services_count"] == 1
        assert sa_data["month_service_value"] == 800.0
        assert sa_data["month_earnings_to_date"] == 80.0

        # Empty historical month returns clean zeros
        empty_res = await ac.get(
            f"/api/v1/my-earnings/summary?month=8&year=2026&period=monthly&employeeId={staff_a.id}"
        )
        assert empty_res.status_code == 200
        assert empty_res.json()["data"]["month_service_value"] == 0.0
        assert empty_res.json()["data"]["month_earnings_to_date"] == 0.0

    # Staff dashboard respects custom my_earnings=False permission override
    revoked_staff_perms = default_permissions_for_role(ROLE_EMPLOYEE)
    revoked_staff_perms["my_earnings"] = False
    env["set_actor"](staff_a, perms=revoked_staff_perms)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        dash_res = await ac.get("/api/v1/dashboard")
        assert dash_res.status_code == 200
        assert dash_res.json()["data"]["personal_earnings"] is None
        kpi_keys = {k["key"] for k in dash_res.json()["data"]["kpis"]}
        assert "today_earnings" not in kpi_keys
        assert "today_service_value" not in kpi_keys
