"""
Comprehensive End-to-End Test Suite for MyChair Staff Tips Management System.

Covers billing UI/API contracts, grand total validation, multi-staff & duplicate-staff tips,
partial/multiple/full payment tip allocation, draft/edit/cancel/refund lifecycles,
post-payout recovery adjustments, FIFO consolidated payouts, idempotency, cross-salon
isolation, PDF rendering assertions, incentive/profit/inventory/reward isolation, and migration.
"""

from __future__ import annotations

import io
import os
import sys
import types
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch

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

from app.api.dependencies.auth import PermissionChecker, get_current_user
from app.api.dependencies.rbac import get_merged_permissions
from app.api.v1.endpoints import appointments, billing, my_earnings
from app.auth.module_permission_registry import default_permissions_for_role
from app.auth.rbac_config import ROLE_EMPLOYEE, ROLE_SALON_MANAGER, ROLE_SALON_OWNER
from app.core import tenant_context
from app.core.exceptions import SalonERPException
from app.db.connection import BEANIE_MODELS
from app.middleware.tenant import TenantMiddleware
from app.models.appointment import Appointment
from app.models.bill import Bill
from app.models.billing import Invoice, Payment
from app.models.brand import Brand
from app.models.customer import Customer
from app.models.inventory import InventoryTransaction, ProductInventory
from app.models.product import Product
from app.models.salon import Salon
from app.models.salon_product import SalonProduct
from app.models.salon_service import SalonService
from app.models.service import Service
from app.models.tenant import Tenant
from app.models.tip import StaffTip, TipAdjustment, TipPayout
from app.models.user import User
from app.services.dashboard_service import DashboardService
from app.services.invoice_pdf import InvoicePDFService
from app.services.my_earnings import MyEarningsService
from app.services.payment_summary import compute_salon_payment_summary
from app.services.salon_earnings import SalonEarningsService
from scripts.migrate_staff_tips import backfill_staff_tips
from tests.conftest import make_user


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
    test_app.include_router(my_earnings.router, prefix="/api/v1/my-earnings")
    return test_app


app = _build_test_app()


def _extract_pdf_text(pdf_path: str) -> str:
    """Extract raw printable text tokens from generated PDF bytes (uncompressed ReportLab stream)."""
    with open(pdf_path, "rb") as f:
        raw = f.read()
    # ReportLab sometimes compresses page streams unless pageCompression=0; inspect via pypdf if available else zlib decompress streams
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(io.BytesIO(raw))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception:
        import re
        import zlib

        chunks = [raw.decode("latin-1", errors="ignore")]
        for match in re.finditer(rb"stream[\r\n]+(.*?)[\r\n]+endstream", raw, re.DOTALL):
            try:
                chunks.append(zlib.decompress(match.group(1)).decode("latin-1", errors="ignore"))
            except Exception:
                chunks.append(match.group(1).decode("latin-1", errors="ignore"))
        return "\n".join(chunks)


@pytest.fixture
async def tips_env():
    client = AsyncMongoMockClient()
    db = client["mychair_test_staff_tips_e2e"]
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    salon_a_oid = ObjectId("607f1f77bcf86cd799439011")
    salon_b_oid = ObjectId("607f1f77bcf86cd799439099")
    salon_a_id = str(salon_a_oid)
    salon_b_id = str(salon_b_oid)

    await Tenant(
        id=salon_a_oid,
        name="Aura Salon",
        slug="aura-salon",
        owner_email="owner@aura.com",
    ).insert()
    await Salon(id=salon_a_oid, tenant_id=salon_a_id, name="Aura Salon", phone="9999999999").insert()

    await Tenant(
        id=salon_b_oid,
        name="Other Salon",
        slug="other-salon",
        owner_email="owner@other.com",
    ).insert()
    await Salon(id=salon_b_oid, tenant_id=salon_b_id, name="Other Salon", phone="8888888888").insert()

    owner_a = User(
        id=ObjectId("607f1f77bcf86cd799439001"),
        tenant_id=salon_a_id,
        email="owner@aura.com",
        hashed_password="x",
        first_name="Asha",
        last_name="Owner",
        role=ROLE_SALON_OWNER,
        status="ACTIVE",
        is_active=True,
    )
    await owner_a.insert()

    staff_rahul = User(
        id=ObjectId("607f1f77bcf86cd799439021"),
        tenant_id=salon_a_id,
        email="rahul@aura.com",
        hashed_password="x",
        first_name="Rahul",
        last_name="Verma",
        role=ROLE_EMPLOYEE,
        status="ACTIVE",
        is_active=True,
        incentive_base=True,
        service_incentive_percent=10.0,
        product_incentive_percent=5.0,
    )
    await staff_rahul.insert()

    staff_amit = User(
        id=ObjectId("607f1f77bcf86cd799439022"),
        tenant_id=salon_a_id,
        email="amit@aura.com",
        hashed_password="x",
        first_name="Amit",
        last_name="Sharma",
        role=ROLE_EMPLOYEE,
        status="ACTIVE",
        is_active=True,
        incentive_base=True,
        service_incentive_percent=20.0,
        product_incentive_percent=10.0,
    )
    await staff_amit.insert()

    staff_priya = User(
        id=ObjectId("607f1f77bcf86cd799439023"),
        tenant_id=salon_a_id,
        email="priya@aura.com",
        hashed_password="x",
        first_name="Priya",
        last_name="Nair",
        role=ROLE_EMPLOYEE,
        status="ACTIVE",
        is_active=True,
    )
    await staff_priya.insert()

    staff_other_salon = User(
        id=ObjectId("607f1f77bcf86cd799439095"),
        tenant_id=salon_b_id,
        email="intruder@other.com",
        hashed_password="x",
        first_name="Vikram",
        last_name="Other",
        role=ROLE_EMPLOYEE,
        status="ACTIVE",
        is_active=True,
    )
    await staff_other_salon.insert()

    customer_1 = Customer(
        id=ObjectId("607f1f77bcf86cd799439031"),
        tenant_id=salon_a_id,
        first_name="Neha",
        last_name="Kapoor",
        phone="+919811112222",
        is_member=False,
    )
    await customer_1.insert()

    master_svc = Service(
        id=ObjectId("607f1f77bcf86cd799439041"),
        tenant_id=salon_a_id,
        name="Hair Spa",
        category="Hair",
        price=1000.0,
        duration_minutes=45,
        tax_rate=0.0,
    )
    await master_svc.insert()

    salon_svc = SalonService(
        id=ObjectId("607f1f77bcf86cd799439042"),
        tenant_id=salon_a_id,
        salon_id=salon_a_id,
        service_id=str(master_svc.id),
        price=1000.0,
        status="ACTIVE",
    )
    await salon_svc.insert()

    brand = Brand(
        id=ObjectId("607f1f77bcf86cd799439050"),
        tenant_id=salon_a_id,
        name="Loreal",
    )
    await brand.insert()

    master_prod = Product(
        id=ObjectId("607f1f77bcf86cd799439051"),
        tenant_id=salon_a_id,
        name="Serum",
        price=500.0,
        cost_price=200.0,
        buying_price=200.0,
        tax_rate=0.0,
    )
    await master_prod.insert()

    salon_prod = SalonProduct(
        id=ObjectId("607f1f77bcf86cd799439052"),
        tenant_id=salon_a_id,
        salon_id=salon_a_id,
        product_id=str(master_prod.id),
        price=500.0,
        product_type="SELLING",
        status="ACTIVE",
    )
    await salon_prod.insert()

    inv_rec = ProductInventory(
        tenant_id=salon_a_id,
        salon_id=salon_a_id,
        product_id=str(master_prod.id),
        brand_id=None,
        product_name_snapshot="Serum",
        product_type="SELLING",
        stock_quantity=20,
        buying_price=200.0,
        selling_price=500.0,
    )
    await inv_rec.insert()

    await InventoryTransaction(
        tenant_id=salon_a_id,
        salon_id=salon_a_id,
        product_id=str(master_prod.id),
        brand_id=None,
        type="PURCHASE",
        transaction_type="PURCHASE",
        quantity=20,
        quantity_change=20,
        price=200.0,
        unit_cost=200.0,
        stock_before=0,
        stock_after=20,
    ).insert()

    return {
        "salon_a_id": salon_a_id,
        "salon_b_id": salon_b_id,
        "owner_a": owner_a,
        "staff_rahul": staff_rahul,
        "staff_amit": staff_amit,
        "staff_priya": staff_priya,
        "staff_other_salon": staff_other_salon,
        "customer_1": customer_1,
        "master_svc": master_svc,
        "salon_svc": salon_svc,
        "master_prod": master_prod,
        "salon_prod": salon_prod,
    }


def _set_actor(user: User, tenant_id: str, permissions=None):
    token_t = tenant_context.set_tenant_id(tenant_id)
    token_u = tenant_context.set_user_id(str(user.id))
    perms = permissions if permissions is not None else default_permissions_for_role(user.role)

    async def _get_user():
        return user

    async def _get_perms():
        return perms

    app.dependency_overrides[get_current_user] = _get_user
    app.dependency_overrides[get_merged_permissions] = _get_perms
    return token_t, token_u


def _clear_actor(_tokens):
    app.dependency_overrides.clear()
    tenant_context.clear_context()


def _install_reportlab_capture_if_needed():
    """On Python 3.9 where reportlab refuses 3.9, install a minimal capture stub to inspect rendered rows & text."""
    try:
        import reportlab.platypus  # noqa: F401
        return None
    except Exception:
        captured = {}
        rl = types.ModuleType("reportlab")
        rl_lib = types.ModuleType("reportlab.lib")
        rl_colors = types.ModuleType("reportlab.lib.colors")
        rl_colors.HexColor = lambda x: x
        rl_pagesizes = types.ModuleType("reportlab.lib.pagesizes")
        rl_pagesizes.A4 = (595, 842)
        rl_styles = types.ModuleType("reportlab.lib.styles")
        rl_styles.getSampleStyleSheet = lambda: {"Title": "Title", "Normal": "Normal", "Heading3": "Heading3"}
        rl_units = types.ModuleType("reportlab.lib.units")
        rl_units.mm = 1
        rl_platypus = types.ModuleType("reportlab.platypus")

        class _Paragraph:
            def __init__(self, text, _style=None):
                self.text = str(text)

        class _Spacer:
            def __init__(self, *_a, **_kw):
                pass

        class _TableStyle:
            def __init__(self, *_a, **_kw):
                pass

        class _Table:
            def __init__(self, rows, **_kw):
                self.rows = rows

            def setStyle(self, _style):
                pass

        class _SimpleDocTemplate:
            def __init__(self, path, **_kw):
                self.path = str(path)

            def build(self, story):
                lines = []
                for item in story:
                    if isinstance(item, _Paragraph):
                        lines.append(item.text)
                    elif isinstance(item, _Table):
                        for r in item.rows:
                            lines.append(" | ".join(str(c) for c in r))
                content = "\n".join(lines)
                captured[self.path] = content
                with open(self.path, "wb") as f:
                    f.write(content.encode("utf-8"))

        rl_platypus.Paragraph = _Paragraph
        rl_platypus.Spacer = _Spacer
        rl_platypus.Table = _Table
        rl_platypus.TableStyle = _TableStyle
        rl_platypus.SimpleDocTemplate = _SimpleDocTemplate
        for name, mod in [
            ("reportlab", rl),
            ("reportlab.lib", rl_lib),
            ("reportlab.lib.colors", rl_colors),
            ("reportlab.lib.pagesizes", rl_pagesizes),
            ("reportlab.lib.styles", rl_styles),
            ("reportlab.lib.units", rl_units),
            ("reportlab.platypus", rl_platypus),
        ]:
            sys.modules[name] = mod
        return captured


@pytest.mark.asyncio
async def test_billing_with_tips_totals_invoices_pdf_and_financial_separation(tips_env, tmp_path):
    """Covers bills without tips, single/multi/same-staff tips, grand total tampering defense, PDF rendering, incentives/profits/inventory/rewards isolation."""
    owner_a = tips_env["owner_a"]
    salon_a_id = tips_env["salon_a_id"]
    staff_rahul = tips_env["staff_rahul"]
    staff_amit = tips_env["staff_amit"]
    customer_1 = tips_env["customer_1"]
    salon_svc = tips_env["salon_svc"]
    master_svc = tips_env["master_svc"]
    salon_prod = tips_env["salon_prod"]
    master_prod = tips_env["master_prod"]

    tokens = _set_actor(owner_a, salon_a_id)
    pdf_svc = InvoicePDFService()
    pdf_svc.asset_root = tmp_path
    pdf_svc.invoice_dir = tmp_path / "invoices"
    os.makedirs(pdf_svc.invoice_dir, exist_ok=True)
    _install_reportlab_capture_if_needed()

    try:
        with patch("app.services.billing.BillingService._dispatch_billing_whatsapp", new=AsyncMock()):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Tenant-ID": salon_a_id},
            ) as ac:
                # 1. Invoice WITHOUT tips -> preserved cleanly
                r0 = await ac.post(
                    "/api/v1/appointments/frontdesk",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "start_datetime": datetime.now(timezone.utc).isoformat(),
                        "services": [{
                            "service_id": str(master_svc.id),
                            "salon_service_id": str(salon_svc.id),
                            "staff_id": str(staff_rahul.id),
                            "price": 1000.0,
                        }],
                        "products": [],
                        "tips": [],
                        "payment_type": "CASH",
                        "payment_status": "PAID",
                        "total_amount": 1000.0,
                        "booking_source": "WALK_IN",
                    },
                )
                assert r0.status_code == 201, r0.text
                appt0_id = r0.json()["data"]["id"]
                inv0 = await Invoice.find_one({"appointment_id": appt0_id})
                assert inv0 is not None
                assert inv0.tip_amount == 0.0
                assert inv0.tips == []
                assert inv0.total_amount == 1000.0

                pdf0_url = await pdf_svc.ensure_invoice_pdf_url(inv0)
                assert pdf0_url is not None
                pdf0_filename = pdf0_url.rsplit("/", 1)[-1]
                pdf0_text = _extract_pdf_text(str(pdf_svc.invoice_dir / pdf0_filename))
                assert "Tip -" not in pdf0_text

                # 2. Invoice with Services (1000) + Products (500) + Multiple Tips including same staff (Rahul 100, Rahul 50, Amit 200 -> total tips 350)
                # Frontend tries passing stale/tampered total_amount=1500 -> backend MUST ignore and compute 1850!
                r1 = await ac.post(
                    "/api/v1/appointments/frontdesk",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "start_datetime": datetime.now(timezone.utc).isoformat(),
                        "services": [{
                            "service_id": str(master_svc.id),
                            "salon_service_id": str(salon_svc.id),
                            "staff_id": str(staff_rahul.id),
                            "price": 1000.0,
                        }],
                        "products": [{
                            "product_id": str(master_prod.id),
                            "salon_product_id": str(salon_prod.id),
                            "staff_id": str(staff_amit.id),
                            "price": 500.0,
                            "quantity": 1,
                        }],
                        "tips": [
                            {"staff_id": str(staff_rahul.id), "amount": 100.0},
                            {"staff_id": str(staff_rahul.id), "amount": 50.0},
                            {"staff_id": str(staff_amit.id), "amount": 200.0},
                        ],
                        "payment_type": "UPI",
                        "payment_status": "PAID",
                        "total_amount": 1500.0,  # tampered frontend total missing tips
                        "booking_source": "WALK_IN",
                    },
                )
                assert r1.status_code == 201, r1.text
                appt1_data = r1.json()["data"]
                assert appt1_data["total_price"] == 1850.0
                assert appt1_data["tip_amount"] == 350.0
                assert len(appt1_data["tips"]) == 3

                inv1 = await Invoice.find_one({"appointment_id": appt1_data["id"]})
                assert inv1 is not None
                assert inv1.subtotal == 1500.0
                assert inv1.tip_amount == 350.0
                assert inv1.total_amount == 1850.0
                assert inv1.paid_amount == 1850.0
                assert inv1.remaining_amount == 0.0
                assert len(inv1.tips) == 3

                bill1 = await Bill.find_one({"appointment_id": appt1_data["id"]})
                assert bill1 is not None
                assert bill1.tip_amount == 350.0
                assert bill1.total_amount == 1850.0

                # Inventory decremented only by 1 unit of Serum (20 -> 19), tips have zero inventory effect
                inv_stock = await ProductInventory.find_one(
                    {"salon_id": salon_a_id, "product_id": str(master_prod.id)}
                )
                assert inv_stock is not None and inv_stock.stock_quantity == 19

                # Bill detail & listing endpoints return itemized tips
                bdetail = await ac.get(f"/api/v1/billing/bills/{str(inv1.id)}")
                assert bdetail.status_code == 200
                bd = bdetail.json()["data"]
                assert bd["tip_amount"] == 350.0
                assert len(bd["tips"]) == 3
                assert bd["total_amount"] == 1850.0

                blist = await ac.get(f"/api/v1/billing/bills?salon_id={salon_a_id}")
                assert blist.status_code == 200
                matching_bill = next(b for b in blist.json()["data"]["items"] if b["id"] == str(inv1.id))
                assert matching_bill["tip_amount"] == 350.0
                assert "Rahul Verma" in matching_bill["tips_summary"]
                assert "Amit Sharma" in matching_bill["tips_summary"]

                # Backend PDF contains separate staff tip rows!
                pdf1_url = await pdf_svc.ensure_invoice_pdf_url(inv1)
                assert pdf1_url is not None
                pdf1_filename = pdf1_url.rsplit("/", 1)[-1]
                pdf1_text = _extract_pdf_text(str(pdf_svc.invoice_dir / pdf1_filename))
                assert "Tip - Rahul Verma" in pdf1_text
                assert "Tip - Amit Sharma" in pdf1_text
                assert "1850.00" in pdf1_text or "1,850.00" in pdf1_text

                # Financial separation: rewards total_spent excludes tips (1000 + 1500 = 2500, NOT 2850)
                await customer_1.sync()
                assert customer_1.total_spent == 2500.0

                # SalonEarnings & MyEarnings & Dashboard exclude tips completely
                salon_rep_res = await ac.get("/api/v1/my-earnings/salon/report?period=monthly")
                assert salon_rep_res.status_code == 200, salon_rep_res.text
                rep_summary = salon_rep_res.json()["data"]["summary"]
                # Services: 1000 + 1000 = 2000; Products: 500; Total revenue = 2500 (NOT 2850!)
                assert rep_summary["service_revenue"] == 2000.0
                assert rep_summary["product_revenue"] == 500.0
                assert rep_summary["total_revenue"] == 2500.0
                # Rahul got 10% of 2000 services = 200; Amit got 10% of 500 product = 50 -> total 250 (0 incentive on tips!)
                assert rep_summary["staff_incentives"] == 250.0
                # Product profit excludes tips (500 - 200 buying_cost - 50 staff_incentive = 250)
                assert rep_summary["total_product_profit"] == 250.0

                rahul_sum_res = await ac.get(f"/api/v1/my-earnings/summary?period=monthly&employeeId={str(staff_rahul.id)}")
                assert rahul_sum_res.status_code == 200
                r_s = rahul_sum_res.json()["data"]
                assert r_s["total_service_incentive"] == 200.0
                assert r_s["total_product_incentive"] == 0.0
                assert r_s["month_earnings_to_date"] == 200.0

                amit_sum_res = await ac.get(f"/api/v1/my-earnings/summary?period=monthly&employeeId={str(staff_amit.id)}")
                assert amit_sum_res.status_code == 200
                a_s = amit_sum_res.json()["data"]
                assert a_s["total_service_incentive"] == 0.0
                assert a_s["total_product_incentive"] == 50.0

                dash = await DashboardService().get_dashboard(
                    owner_a, salon_a_id, default_permissions_for_role(owner_a.role)
                )
                kpis_by_label = {k.label: k.value for k in dash.kpis}
                assert "2,500" in kpis_by_label["Today's Revenue"]
                assert "2,500" in kpis_by_label["Monthly Revenue"]
                assert dash.revenue_trend and dash.revenue_trend[-1].value == 2500.0

                # Check date filters & ledger search endpoints
                sum_today = await ac.get(f"/api/v1/billing/tips/summary?salon_id={salon_a_id}&period=today")
                assert sum_today.status_code == 200
                assert sum_today.json()["data"]["total_tips_collected"] == 350.0
                assert sum_today.json()["data"]["transaction_count"] == 3

                sum_yday = await ac.get(f"/api/v1/billing/tips/summary?salon_id={salon_a_id}&period=yesterday")
                assert sum_yday.status_code == 200
                assert sum_yday.json()["data"]["total_tips_collected"] == 0.0

                today_str = datetime.now(timezone.utc).date().isoformat()
                ledger_custom = await ac.get(
                    f"/api/v1/billing/tips/ledger?salon_id={salon_a_id}&period=custom&startDate={today_str}&endDate={today_str}&search=Amit"
                )
                assert ledger_custom.status_code == 200
                assert ledger_custom.json()["data"]["total"] == 1
                assert ledger_custom.json()["data"]["items"][0]["tip_amount"] == 200.0

                # 3. Validation failures: negative tip, 0 tip, cross-salon staff
                r_bad_neg = await ac.post(
                    "/api/v1/appointments/frontdesk",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "start_datetime": datetime.now(timezone.utc).isoformat(),
                        "services": [{
                            "service_id": str(master_svc.id),
                            "salon_service_id": str(salon_svc.id),
                            "staff_id": str(staff_rahul.id),
                            "price": 1000.0,
                        }],
                        "tips": [{"staff_id": str(staff_rahul.id), "amount": -50.0}],
                        "payment_type": "CASH",
                        "payment_status": "PAID",
                        "booking_source": "WALK_IN",
                    },
                )
                assert r_bad_neg.status_code == 422

                r_bad_cross = await ac.post(
                    "/api/v1/appointments/frontdesk",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "start_datetime": datetime.now(timezone.utc).isoformat(),
                        "services": [{
                            "service_id": str(master_svc.id),
                            "salon_service_id": str(salon_svc.id),
                            "staff_id": str(staff_rahul.id),
                            "price": 1000.0,
                        }],
                        "tips": [{"staff_id": str(tips_env["staff_other_salon"].id), "amount": 100.0}],
                        "payment_type": "CASH",
                        "payment_status": "PAID",
                        "booking_source": "WALK_IN",
                    },
                )
                assert r_bad_cross.status_code in (400, 403, 422)
    finally:
        _clear_actor(tokens)


@pytest.mark.asyncio
async def test_partial_payment_allocation_edit_and_consolidated_payouts(tips_env):
    """Tests proportional partial payments, multi-installment completion, edit zero-duplication, FIFO consolidated payout, partial payout, idempotency, and overpay guard."""
    owner_a = tips_env["owner_a"]
    salon_a_id = tips_env["salon_a_id"]
    staff_rahul = tips_env["staff_rahul"]
    staff_amit = tips_env["staff_amit"]
    customer_1 = tips_env["customer_1"]
    salon_svc = tips_env["salon_svc"]
    master_svc = tips_env["master_svc"]

    tokens = _set_actor(owner_a, salon_a_id)
    try:
        with patch("app.services.billing.BillingService._dispatch_billing_whatsapp", new=AsyncMock()):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Tenant-ID": salon_a_id},
            ) as ac:
                # Create Invoice A: Services 1000 + Tip Rahul 200 = 1200; Partial Pay 600 (50%)
                r1 = await ac.post(
                    "/api/v1/appointments/frontdesk",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "start_datetime": datetime.now(timezone.utc).isoformat(),
                        "services": [{
                            "service_id": str(master_svc.id),
                            "salon_service_id": str(salon_svc.id),
                            "staff_id": str(staff_rahul.id),
                            "price": 1000.0,
                        }],
                        "tips": [{"staff_id": str(staff_rahul.id), "amount": 200.0}],
                        "payment_type": "CARD",
                        "payment_status": "PARTIALLY_PAID",
                        "paid_amount": 600.0,
                        "total_amount": 1200.0,
                        "booking_source": "WALK_IN",
                    },
                )
                assert r1.status_code == 201, r1.text
                appt_a = r1.json()["data"]
                inv_a = await Invoice.find_one({"appointment_id": appt_a["id"]})
                assert inv_a is not None

                tip_a = await StaffTip.find_one({"invoice_id": str(inv_a.id), "is_deleted": False})
                assert tip_a is not None
                assert tip_a.tip_amount == 200.0
                # 600 / 1200 = 50% collected -> 100.0 collected & eligible!
                assert tip_a.collected_amount == 100.0
                assert tip_a.remaining_payable == 100.0
                assert tip_a.collection_status == "PARTIALLY_COLLECTED"

                # Overpay check: trying to pay Rahul ₹150 when only ₹100 is collected -> blocked!
                r_over = await ac.post(
                    "/api/v1/billing/tips/payouts",
                    json={
                        "salon_id": salon_a_id,
                        "staff_id": str(staff_rahul.id),
                        "payout_amount": 150.0,
                        "payment_method": "CASH",
                        "payment_date": datetime.now(timezone.utc).isoformat(),
                    },
                )
                assert r_over.status_code in (400, 422)

                # Second partial installment via /appointments/{id}/payment -> complete remaining ₹600
                r_pay2 = await ac.put(
                    f"/api/v1/appointments/{appt_a['id']}/payment",
                    json={"payment_status": "PAID", "payment_type": "UPI"},
                )
                assert r_pay2.status_code == 200, r_pay2.text
                await tip_a.sync()
                assert tip_a.collected_amount == 200.0
                assert tip_a.remaining_payable == 200.0
                assert tip_a.collection_status == "COLLECTED"

                # Edit bill: add Amit ₹300 and change Rahul tip from ₹200 -> ₹250; verify NO duplicate StaffTip records!
                r_edit = await ac.put(
                    f"/api/v1/appointments/{appt_a['id']}",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "start_datetime": datetime.now(timezone.utc).isoformat(),
                        "services": [{
                            "service_id": str(master_svc.id),
                            "salon_service_id": str(salon_svc.id),
                            "staff_id": str(staff_rahul.id),
                            "price": 1000.0,
                        }],
                        "tips": [
                            {"tip_id": str(tip_a.id), "staff_id": str(staff_rahul.id), "amount": 250.0},
                            {"staff_id": str(staff_amit.id), "amount": 300.0},
                        ],
                        "payment_type": "UPI",
                        "payment_status": "PAID",
                        "total_amount": 1550.0,
                        "booking_source": "WALK_IN",
                    },
                )
                assert r_edit.status_code == 200, r_edit.text
                all_inv_a_tips = await StaffTip.find({"invoice_id": str(inv_a.id), "is_deleted": False}).to_list()
                assert len(all_inv_a_tips) == 2
                rahul_tip = next(t for t in all_inv_a_tips if t.staff_id == str(staff_rahul.id))
                amit_tip = next(t for t in all_inv_a_tips if t.staff_id == str(staff_amit.id))
                assert rahul_tip.tip_amount == 250.0
                assert rahul_tip.collected_amount == 250.0
                assert amit_tip.tip_amount == 300.0

                # Create Invoice B (Services 1000 + Rahul Tip 150 = 1150, PAID)
                r2 = await ac.post(
                    "/api/v1/appointments/frontdesk",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "start_datetime": datetime.now(timezone.utc).isoformat(),
                        "services": [{
                            "service_id": str(master_svc.id),
                            "salon_service_id": str(salon_svc.id),
                            "staff_id": str(staff_rahul.id),
                            "price": 1000.0,
                        }],
                        "tips": [{"staff_id": str(staff_rahul.id), "amount": 150.0}],
                        "payment_type": "CASH",
                        "payment_status": "PAID",
                        "booking_source": "WALK_IN",
                    },
                )
                assert r2.status_code == 201

                # Create UNPAID Pending Invoice C (Rahul Tip 500) -> MUST NOT be payable!
                r3 = await ac.post(
                    "/api/v1/appointments/frontdesk",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "start_datetime": datetime.now(timezone.utc).isoformat(),
                        "services": [{
                            "service_id": str(master_svc.id),
                            "salon_service_id": str(salon_svc.id),
                            "staff_id": str(staff_rahul.id),
                            "price": 1000.0,
                        }],
                        "tips": [{"staff_id": str(staff_rahul.id), "amount": 500.0}],
                        "payment_type": "CASH",
                        "payment_status": "PENDING",
                        "booking_source": "WALK_IN",
                    },
                )
                assert r3.status_code == 201

                # Staff summary for Rahul: recorded=250+150+500=900, collected=400, pending=400
                s_res = await ac.get(f"/api/v1/billing/tips/staff-summary?salon_id={salon_a_id}&staff_id={str(staff_rahul.id)}")
                assert s_res.status_code == 200
                r_row = s_res.json()["data"][0]
                assert r_row["total_tips_earned"] == 900.0
                assert r_row["total_tips_collected"] == 400.0
                assert r_row["pending_payout"] == 400.0

                # Partial payout ₹300 to Rahul across consolidated invoices A (250) + B (50) with idempotency key!
                idem_key = "payout-rahul-001"
                p1 = await ac.post(
                    "/api/v1/billing/tips/payouts",
                    json={
                        "salon_id": salon_a_id,
                        "staff_id": str(staff_rahul.id),
                        "payout_amount": 300.0,
                        "payment_method": "UPI",
                        "payment_date": datetime.now(timezone.utc).isoformat(),
                        "transaction_reference": "UTR-300",
                        "idempotency_key": idem_key,
                    },
                )
                assert p1.status_code == 201, p1.text
                p1_data = p1.json()["data"]
                assert p1_data["payout_amount"] == 300.0
                assert len(p1_data["allocations"]) == 2
                assert p1_data["allocations"][0]["allocated_amount"] == 250.0
                assert p1_data["allocations"][1]["allocated_amount"] == 50.0

                # Duplicate submission with same idempotency_key blocked cleanly without creating a 2nd payout!
                p1_dup = await ac.post(
                    "/api/v1/billing/tips/payouts",
                    json={
                        "salon_id": salon_a_id,
                        "staff_id": str(staff_rahul.id),
                        "payout_amount": 300.0,
                        "payment_method": "UPI",
                        "payment_date": datetime.now(timezone.utc).isoformat(),
                        "idempotency_key": idem_key,
                    },
                )
                assert p1_dup.status_code in (400, 409, 422)
                assert await TipPayout.find({"staff_id": str(staff_rahul.id)}).count() == 1

                # Remaining pending payout for Rahul MUST be 100.0 (unpaid ₹500 invoice still ineligible)
                s_res2 = await ac.get(f"/api/v1/billing/tips/staff-summary?salon_id={salon_a_id}&staff_id={str(staff_rahul.id)}")
                r_row2 = s_res2.json()["data"][0]
                assert r_row2["total_tips_paid"] == 300.0
                assert r_row2["pending_payout"] == 100.0

                # Split payment ₹500 Cash + ₹500 UPI on ₹1,000 bill (Services ₹800 + Tip ₹200) -> exact method breakdown & summary
                r_split_inv = await ac.post(
                    "/api/v1/billing/invoices",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "items": [{
                            "item_type": "SERVICE",
                            "item_id": str(master_svc.id),
                            "name": "Hair Spa",
                            "unit_price": 800.0,
                            "quantity": 1,
                            "staff_id": str(staff_rahul.id),
                            "staff_name": "Rahul Verma",
                        }],
                        "tips": [{"staff_id": str(staff_rahul.id), "amount": 200.0}],
                    },
                )
                assert r_split_inv.status_code == 201
                split_inv_id = str(r_split_inv.json().get("id") or r_split_inv.json().get("_id"))
                await ac.post(f"/api/v1/billing/invoices/{split_inv_id}/finalize")
                before_summary = await compute_salon_payment_summary(salon_a_id)
                await ac.post(
                    f"/api/v1/billing/invoices/{split_inv_id}/payments",
                    json={"amount": 500.0, "payment_method": "CASH"},
                )
                await ac.post(
                    f"/api/v1/billing/invoices/{split_inv_id}/payments",
                    json={"amount": 500.0, "payment_method": "UPI"},
                )
                after_summary = await compute_salon_payment_summary(salon_a_id)
                assert round(after_summary.today.cash - before_summary.today.cash, 2) == 500.0
                assert round(after_summary.today.upi - before_summary.today.upi, 2) == 500.0
                split_detail = (await ac.get(f"/api/v1/billing/bills/{split_inv_id}")).json()["data"]
                assert split_detail["is_split_payment"] is True
                assert {b["method"]: b["amount"] for b in split_detail["payment_breakdown"]} == {
                    "CASH": 500.0,
                    "UPI": 500.0,
                }
                split_tip = await StaffTip.find_one({"invoice_id": split_inv_id})
                assert split_tip is not None and split_tip.collected_amount == 200.0
                # Pay out Rahul's split-paid tip cleanly so later tests start predictable
                assert (await ac.post(
                    "/api/v1/billing/tips/payouts",
                    json={
                        "salon_id": salon_a_id,
                        "staff_id": str(staff_rahul.id),
                        "payout_amount": 200.0,
                        "payment_method": "UPI",
                        "payment_date": datetime.now(timezone.utc).isoformat(),
                    },
                )).status_code == 201

                # Complete remaining ₹100 payout; then attempting ₹1 more fails!
                p2 = await ac.post(
                    "/api/v1/billing/tips/payouts",
                    json={
                        "salon_id": salon_a_id,
                        "staff_id": str(staff_rahul.id),
                        "payout_amount": 100.0,
                        "payment_method": "CASH",
                        "payment_date": datetime.now(timezone.utc).isoformat(),
                    },
                )
                assert p2.status_code == 201
                p3_fail = await ac.post(
                    "/api/v1/billing/tips/payouts",
                    json={
                        "salon_id": salon_a_id,
                        "staff_id": str(staff_rahul.id),
                        "payout_amount": 10.0,
                        "payment_method": "CASH",
                        "payment_date": datetime.now(timezone.utc).isoformat(),
                    },
                )
                assert p3_fail.status_code in (400, 422)
    finally:
        _clear_actor(tokens)


@pytest.mark.asyncio
async def test_refund_cancellation_post_payout_recovery_rbac_and_isolation(tips_env):
    """Covers draft lifecycle, cancel, partial & full refunds, post-payout recovery adjustments, adjustment settlement, RBAC, and cross-salon isolation."""
    owner_a = tips_env["owner_a"]
    salon_a_id = tips_env["salon_a_id"]
    salon_b_id = tips_env["salon_b_id"]
    staff_amit = tips_env["staff_amit"]
    staff_priya = tips_env["staff_priya"]
    staff_other_salon = tips_env["staff_other_salon"]
    customer_1 = tips_env["customer_1"]
    master_svc = tips_env["master_svc"]
    salon_svc = tips_env["salon_svc"]

    tokens = _set_actor(owner_a, salon_a_id)
    try:
        with patch("app.services.billing.BillingService._dispatch_billing_whatsapp", new=AsyncMock()):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Tenant-ID": salon_a_id},
            ) as ac:
                # 1. Draft invoice -> update -> finalize -> pay -> partial refund -> full refund after payout!
                d1 = await ac.post(
                    "/api/v1/billing/invoices",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "items": [{
                            "item_type": "SERVICE",
                            "item_id": str(master_svc.id),
                            "name": "Hair Spa",
                            "unit_price": 1000.0,
                            "quantity": 1,
                            "staff_id": str(staff_amit.id),
                            "staff_name": "Amit Sharma",
                        }],
                        "tips": [{"staff_id": str(staff_amit.id), "amount": 200.0}],
                    },
                )
                assert d1.status_code == 201, d1.text
                inv_d = d1.json()
                inv_d_id = str(inv_d.get("id") or inv_d.get("_id"))
                assert inv_d["status"] == "DRAFT"
                assert inv_d["tip_amount"] == 200.0
                assert inv_d["total_amount"] == 1200.0

                # Update draft tips (200 -> 400)
                d_upd = await ac.put(
                    f"/api/v1/billing/invoices/{inv_d_id}/tips",
                    json={"tips": [{"staff_id": str(staff_amit.id), "amount": 400.0}]},
                )
                assert d_upd.status_code == 200
                assert d_upd.json()["data"]["tip_amount"] == 400.0

                fin = await ac.post(f"/api/v1/billing/invoices/{inv_d_id}/finalize")
                assert fin.status_code == 200
                assert fin.json()["total_amount"] == 1400.0

                pay = await ac.post(
                    f"/api/v1/billing/invoices/{inv_d_id}/payments",
                    json={"amount": 1400.0, "payment_method": "CASH"},
                )
                assert pay.status_code == 201
                pay_json = pay.json()
                payment_id = str(pay_json.get("id") or pay_json.get("_id"))

                # Payout ₹400 to Amit BEFORE refund
                p_amit = await ac.post(
                    "/api/v1/billing/tips/payouts",
                    json={
                        "salon_id": salon_a_id,
                        "staff_id": str(staff_amit.id),
                        "payout_amount": 400.0,
                        "payment_method": "CASH",
                        "payment_date": datetime.now(timezone.utc).isoformat(),
                    },
                )
                assert p_amit.status_code == 201

                # Now process a FULL refund of ₹1400 on the invoice -> paid-out ₹400 creates recovery adjustment!
                ref = await ac.post(
                    f"/api/v1/billing/payments/{payment_id}/refund",
                    json={"amount": 1400.0, "reason": "Customer dissatisfied"},
                )
                assert ref.status_code == 200, ref.text

                tip_rec = await StaffTip.find_one({"invoice_id": inv_d_id})
                assert tip_rec is not None
                assert tip_rec.paid_out_amount == 400.0  # payout record NEVER erased!
                assert tip_rec.refunded_amount == 400.0
                assert tip_rec.overpaid_recovery_balance == 400.0
                assert tip_rec.collection_status == "REFUNDED"
                assert tip_rec.payout_status == "RECOVERABLE"

                adj_res = await ac.get(f"/api/v1/billing/tips/adjustments?salon_id={salon_a_id}&staff_id={str(staff_amit.id)}")
                assert adj_res.status_code == 200
                adjs = adj_res.json()["data"]["items"]
                assert len(adjs) == 1
                assert adjs[0]["amount"] == 400.0
                assert adjs[0]["status"] == "OPEN"

                # Suppose Amit earns a new collected tip of ₹500 on another invoice -> payout offset by ₹400 recovery -> net ₹100 payable!
                await ac.post(
                    "/api/v1/appointments/frontdesk",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "start_datetime": datetime.now(timezone.utc).isoformat(),
                        "services": [{
                            "service_id": str(master_svc.id),
                            "salon_service_id": str(salon_svc.id),
                            "staff_id": str(staff_amit.id),
                            "price": 1000.0,
                        }],
                        "tips": [{"staff_id": str(staff_amit.id), "amount": 500.0}],
                        "payment_type": "CASH",
                        "payment_status": "PAID",
                        "booking_source": "WALK_IN",
                    },
                )
                amit_sum = (await ac.get(f"/api/v1/billing/tips/staff-summary?salon_id={salon_a_id}&staff_id={str(staff_amit.id)}")).json()["data"][0]
                assert amit_sum["pending_payout"] == 500.0
                assert amit_sum["recovery_due"] == 400.0
                assert amit_sum["net_eligible_payout"] == 100.0

                p_amit2 = await ac.post(
                    "/api/v1/billing/tips/payouts",
                    json={
                        "salon_id": salon_a_id,
                        "staff_id": str(staff_amit.id),
                        "payout_amount": 100.0,
                        "payment_method": "UPI",
                        "payment_date": datetime.now(timezone.utc).isoformat(),
                    },
                )
                assert p_amit2.status_code == 201
                assert p_amit2.json()["data"]["recovery_deducted"] == 400.0
                assert p_amit2.json()["data"]["payout_amount"] == 100.0

                # Adjustment should now be SETTLED!
                adj_after = await TipAdjustment.find_one({"_id": ObjectId(adjs[0]["id"])})
                assert adj_after is not None and adj_after.status == "SETTLED"

                # 2. Unpaid draft cancellation voids tip record
                d2 = await ac.post(
                    "/api/v1/billing/invoices",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "items": [{
                            "item_type": "SERVICE",
                            "item_id": str(master_svc.id),
                            "name": "Hair Spa",
                            "unit_price": 1000.0,
                            "quantity": 1,
                            "staff_id": str(staff_priya.id),
                            "staff_name": "Priya Nair",
                        }],
                        "tips": [{"staff_id": str(staff_priya.id), "amount": 150.0}],
                    },
                )
                d2_json = d2.json()
                inv2_id = str(d2_json.get("id") or d2_json.get("_id"))
                c2 = await ac.post(
                    f"/api/v1/billing/invoices/{inv2_id}/cancel",
                    json={"reason": "No show"},
                )
                assert c2.status_code == 200
                priya_tip = await StaffTip.find_one({"invoice_id": inv2_id})
                assert priya_tip is not None
                assert priya_tip.is_cancelled is True
                assert priya_tip.collection_status == "CANCELLED"
                assert priya_tip.payout_status == "CANCELLED"

                # 2b. Partial refund proportionally reverses collected tip balance
                p_partial_ref_inv = await ac.post(
                    "/api/v1/billing/invoices",
                    json={
                        "salon_id": salon_a_id,
                        "customer_id": str(customer_1.id),
                        "items": [{
                            "item_type": "SERVICE",
                            "item_id": str(master_svc.id),
                            "name": "Hair Spa",
                            "unit_price": 1000.0,
                            "quantity": 1,
                            "staff_id": str(staff_priya.id),
                            "staff_name": "Priya Nair",
                        }],
                        "tips": [{"staff_id": str(staff_priya.id), "amount": 200.0}],
                    },
                )
                pr_inv_id = str(p_partial_ref_inv.json().get("id") or p_partial_ref_inv.json().get("_id"))
                await ac.post(f"/api/v1/billing/invoices/{pr_inv_id}/finalize")
                pr_pay = await ac.post(
                    f"/api/v1/billing/invoices/{pr_inv_id}/payments",
                    json={"amount": 1200.0, "payment_method": "CARD"},
                )
                pr_pay_id = str(pr_pay.json().get("id") or pr_pay.json().get("_id"))
                pr_ref = await ac.post(
                    f"/api/v1/billing/payments/{pr_pay_id}/refund",
                    json={"amount": 600.0, "reason": "50% partial refund"},
                )
                assert pr_ref.status_code == 200
                priya_partial_tip = await StaffTip.find_one({"invoice_id": pr_inv_id})
                assert priya_partial_tip is not None
                assert priya_partial_tip.collected_amount == 100.0
                assert priya_partial_tip.refunded_amount == 100.0
                assert priya_partial_tip.remaining_payable == 100.0
                assert priya_partial_tip.collection_status == "PARTIALLY_REFUNDED"

                # 3. Employee RBAC & Staff personal /my-earnings/tips endpoint
                _clear_actor(tokens)
                emp_tokens = _set_actor(staff_amit, salon_a_id)
                try:
                    # Employee blocked from paying out tips
                    r_emp_pay = await ac.post(
                        "/api/v1/billing/tips/payouts",
                        json={
                            "salon_id": salon_a_id,
                            "staff_id": str(staff_amit.id),
                            "payout_amount": 50.0,
                            "payment_method": "CASH",
                            "payment_date": datetime.now(timezone.utc).isoformat(),
                        },
                    )
                    assert r_emp_pay.status_code == 403

                    # Employee CAN view their personal tips ledger & payouts via /my-earnings/tips
                    r_my = await ac.get("/api/v1/my-earnings/tips?period=monthly")
                    assert r_my.status_code == 200, r_my.text
                    my_data = r_my.json()["data"]
                    assert my_data["summary"]["total_tips_earned"] == 900.0
                    assert len(my_data["payouts"]["items"]) == 2
                finally:
                    _clear_actor(emp_tokens)

                # 4. Cross-salon isolation: Salon B owner cannot read Salon A ledger/payouts or pay Salon A staff!
                other_tokens = _set_actor(staff_other_salon, salon_b_id, default_permissions_for_role(ROLE_SALON_OWNER))
                other_tokens_role = staff_other_salon
                other_tokens_role.role = ROLE_SALON_OWNER
                try:
                    r_cross_read = await ac.get(
                        f"/api/v1/billing/tips/ledger?salon_id={salon_a_id}",
                        headers={"X-Tenant-ID": salon_b_id},
                    )
                    assert r_cross_read.status_code == 403
                    r_cross_pay = await ac.post(
                        "/api/v1/billing/tips/payouts",
                        headers={"X-Tenant-ID": salon_b_id},
                        json={
                            "salon_id": salon_a_id,
                            "staff_id": str(staff_amit.id),
                            "payout_amount": 10.0,
                            "payment_method": "CASH",
                            "payment_date": datetime.now(timezone.utc).isoformat(),
                        },
                    )
                    assert r_cross_pay.status_code == 403
                finally:
                    _clear_actor(other_tokens)
    finally:
        try:
            _clear_actor(tokens)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_migration_script_idempotent(tips_env):
    """Verify migrate_staff_tips script cleanly backfills tips=[] and tip_amount=0.0 on legacy documents without duplicating."""
    salon_a_id = tips_env["salon_a_id"]
    raw_inv = Invoice.get_pymongo_collection()
    res = await raw_inv.insert_one({
        "tenant_id": salon_a_id,
        "salon_id": salon_a_id,
        "customer_id": str(tips_env["customer_1"].id),
        "invoice_number": "INV-LEGACY-1",
        "items": [],
        "subtotal": 500.0,
        "total_amount": 500.0,
        "is_deleted": False,
    })
    counts1 = await backfill_staff_tips()
    assert counts1["invoices_updated"] >= 1
    migrated = await raw_inv.find_one({"_id": res.inserted_id})
    assert migrated is not None
    assert migrated["tips"] == []
    assert migrated["tip_amount"] == 0.0

    # Re-running migration updates 0 documents (idempotent)
    counts2 = await backfill_staff_tips()
    assert counts2["invoices_updated"] == 0
