"""
End-to-end regression tests for Billing -> History -> Edit Bill.

Covers all 10 required scenarios:
1. Create a new bill via POST /appointments/frontdesk
2. Open an existing bill from Billing History (GET /billing/bills, GET /appointments/list, GET /appointments/{id})
3. Edit an existing bill (COMPLETED and BILLED) via PUT /appointments/{id}
4. Refresh Billing History and verify updated values appear
5. Attempt to create another bill for an already billed appointment -> blocked with "This appointment has already been billed"
6. Edit a bill with existing payment records (method, amount, status, split payments) -> Payment records stay accurate
7. Edit a bill containing products (increase/decrease/remove quantity) -> inventory adjusts accurately
8. Staff incentive calculations recalculate accurately after bill edits
9. Salon-wise data isolation and role permissions (employee blocked, cross-salon/branch blocked, cancelled blocked)
10. Zero duplicate Invoice, Bill, or Payment records generated across edits
"""

from __future__ import annotations

import sys
import types
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from beanie import init_beanie
from bson import ObjectId
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

# Provide lightweight stub for redis.asyncio only when running in environments without redis installed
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

# Stub plan_service / feature_lock only if optional dependencies or Python <3.10 PEP 604 imports fail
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

from app.api.dependencies.auth import PermissionChecker, get_current_user
from app.api.dependencies.rbac import get_merged_permissions
from app.api.v1.endpoints import appointments, billing
from app.auth.module_permission_registry import default_permissions_for_role
from app.auth.rbac_config import ROLE_EMPLOYEE, ROLE_SALON_MANAGER, ROLE_SALON_OWNER
from app.core import tenant_context
from app.core.exceptions import SalonERPException
from app.middleware.tenant import TenantMiddleware
from app.models.appointment import Appointment
from app.models.audit import AuditLog
from app.models.bill import Bill
from app.models.billing import Invoice, Payment
from app.models.brand import Brand
from app.models.customer import Customer
from app.models.idempotency import IdempotencyRecord
from app.models.inventory import InventoryItem, InventoryTransaction, ProductInventory
from app.models.notification import Notification
from app.models.notification_communication import BusinessAlert
from app.models.product import Product
from app.models.salon import Salon
from app.models.salon_product import SalonProduct
from app.models.salon_service import SalonService
from app.models.service import Service
from app.models.staff import Staff
from app.models.tenant import Tenant
from app.models.user import User
from app.services.incentive import IncentiveCalculationService, StaffIncentiveConfig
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
    return test_app


app = _build_test_app()


@pytest.fixture
async def billing_db():
    client = AsyncMongoMockClient()
    db = client["mychair_test_edit_bill_e2e"]
    await init_beanie(
        database=db,
        document_models=[
            Tenant,
            Salon,
            User,
            Staff,
            Customer,
            Service,
            SalonService,
            Brand,
            Product,
            SalonProduct,
            ProductInventory,
            InventoryItem,
            InventoryTransaction,
            Appointment,
            Invoice,
            Bill,
            Payment,
            IdempotencyRecord,
            BusinessAlert,
            Notification,
            AuditLog,
        ],
    )

    salon_id_obj = ObjectId("507f1f77bcf86cd799439012")
    other_salon_id_obj = ObjectId("507f1f77bcf86cd799439099")

    tenant_1 = Tenant(
        id=salon_id_obj,
        name="Luxe Salon",
        slug="luxe-salon",
        owner_email="owner@luxe.com",
    )
    await tenant_1.insert()

    salon_1 = Salon(
        id=salon_id_obj,
        tenant_id=str(salon_id_obj),
        name="Luxe Salon",
        phone="9999999999",
    )
    await salon_1.insert()

    tenant_2 = Tenant(
        id=other_salon_id_obj,
        name="Other Salon",
        slug="other-salon",
        owner_email="owner@other.com",
    )
    await tenant_2.insert()

    staff_1 = User(
        id=ObjectId("507f1f77bcf86cd799439021"),
        tenant_id=str(salon_id_obj),
        email="alice@luxe.com",
        hashed_password="x",
        first_name="Alice",
        last_name="Stylist",
        role=ROLE_EMPLOYEE,
        incentive_base=True,
        service_incentive_percent=10.0,
        product_incentive_percent=5.0,
    )
    await staff_1.insert()

    staff_2 = User(
        id=ObjectId("507f1f77bcf86cd799439022"),
        tenant_id=str(salon_id_obj),
        email="bob@luxe.com",
        hashed_password="x",
        first_name="Bob",
        last_name="Colorist",
        role=ROLE_EMPLOYEE,
        incentive_base=True,
        service_incentive_percent=20.0,
        product_incentive_percent=10.0,
    )
    await staff_2.insert()

    customer = Customer(
        id=ObjectId("507f1f77bcf86cd799439031"),
        tenant_id=str(salon_id_obj),
        first_name="Priya",
        last_name="Sharma",
        phone="+919876543210",
        is_member=False,
    )
    await customer.insert()

    master_svc_1 = Service(
        id=ObjectId("507f1f77bcf86cd799439041"),
        tenant_id=str(salon_id_obj),
        name="Haircut",
        category="Hair",
        price=500.0,
        duration_minutes=30,
        tax_rate=0.0,
    )
    await master_svc_1.insert()

    salon_svc_1 = SalonService(
        id=ObjectId("507f1f77bcf86cd799439042"),
        tenant_id=str(salon_id_obj),
        salon_id=str(salon_id_obj),
        service_id=str(master_svc_1.id),
        price=500.0,
        status="ACTIVE",
    )
    await salon_svc_1.insert()

    master_svc_2 = Service(
        id=ObjectId("507f1f77bcf86cd799439043"),
        tenant_id=str(salon_id_obj),
        name="Hair Spa",
        category="Hair",
        price=800.0,
        duration_minutes=45,
        tax_rate=0.0,
    )
    await master_svc_2.insert()

    salon_svc_2 = SalonService(
        id=ObjectId("507f1f77bcf86cd799439044"),
        tenant_id=str(salon_id_obj),
        salon_id=str(salon_id_obj),
        service_id=str(master_svc_2.id),
        price=800.0,
        status="ACTIVE",
    )
    await salon_svc_2.insert()

    master_prod = Product(
        id=ObjectId("507f1f77bcf86cd799439051"),
        tenant_id=str(salon_id_obj),
        name="Argan Serum",
        price=300.0,
        tax_rate=0.0,
    )
    await master_prod.insert()

    salon_prod = SalonProduct(
        id=ObjectId("507f1f77bcf86cd799439052"),
        tenant_id=str(salon_id_obj),
        salon_id=str(salon_id_obj),
        product_id=str(master_prod.id),
        price=300.0,
        product_type="SELLING",
        status="ACTIVE",
    )
    await salon_prod.insert()

    prod_inv = ProductInventory(
        tenant_id=str(salon_id_obj),
        salon_id=str(salon_id_obj),
        product_id=str(master_prod.id),
        brand_id=None,
        product_name_snapshot="Argan Serum",
        category="Haircare",
        product_type="SELLING",
        stock_quantity=10,
        min_threshold=2,
        buying_price=150.0,
        selling_price=300.0,
        total_value=1500.0,
    )
    await prod_inv.insert()

    # Seed initial stock of 10 units via PURCHASE ledger transaction
    init_tx = InventoryTransaction(
        tenant_id=str(salon_id_obj),
        salon_id=str(salon_id_obj),
        product_id=str(master_prod.id),
        brand_id=None,
        type="PURCHASE",
        transaction_type="PURCHASE",
        quantity=10,
        quantity_change=10,
        price=150.0,
        unit_cost=150.0,
        stock_before=0,
        stock_after=10,
    )
    await init_tx.insert()

    yield {
        "salon_id": str(salon_id_obj),
        "other_salon_id": str(other_salon_id_obj),
        "customer": customer,
        "staff_1": staff_1,
        "staff_2": staff_2,
        "salon_svc_1": salon_svc_1,
        "salon_svc_2": salon_svc_2,
        "salon_prod": salon_prod,
        "master_prod": master_prod,
    }

    app.dependency_overrides.clear()


def _set_actor(role: str, tenant_id: str, user_id: str = "507f1f77bcf86cd799439011", branch_id: str | None = None):
    actor = make_user(role=role, user_id=user_id, tenant_id=tenant_id)
    actor.branch_id = branch_id

    async def _override_user():
        tenant_context.set_tenant_id(tenant_id)
        tenant_context.set_user_id(user_id)
        return actor

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_merged_permissions] = lambda: default_permissions_for_role(role)
    tenant_context.set_tenant_id(tenant_id)
    tenant_context.set_user_id(user_id)
    return actor


@pytest.fixture(autouse=True)
def _bypass_feature_locks_and_side_effects():
    app.dependency_overrides[require_feature_unlocked] = lambda: None
    # Override all require_feature_unlocked / require_any_feature_unlocked deps inside route dependencies
    for route in app.routes:
        if hasattr(route, "dependant"):
            for dep in route.dependant.dependencies:
                if dep.name is None and not isinstance(dep.call, PermissionChecker):
                    app.dependency_overrides[dep.call] = lambda: None

    with patch("app.api.v1.endpoints.appointments.manager.broadcast_to_salon", new=AsyncMock()), \
         patch("app.api.v1.endpoints.appointments.notification_service.create_event_notifications", new=AsyncMock()), \
         patch("app.api.v1.endpoints.appointments.notification_service._tenant_users_for_roles", new=AsyncMock(return_value=[])), \
         patch("app.api.v1.endpoints.appointments.whatsapp_service.send_on_appointment_submit", new=AsyncMock()), \
         patch("app.services.billing.BillingService._dispatch_billing_whatsapp", new=AsyncMock()), \
         patch("app.services.whatsapp.WhatsAppService.latest_status_for_appointment", new=AsyncMock(return_value="pending")), \
         patch("app.services.whatsapp.WhatsAppService.latest_statuses_for_appointments", new=AsyncMock(return_value={})), \
         patch("app.services.whatsapp.WhatsAppService.latest_statuses_for_invoices", new=AsyncMock(return_value={})), \
         patch("app.services.whatsapp.WhatsAppService.latest_status_for_invoice", new=AsyncMock(return_value="pending")), \
         patch("app.services.inventory.InventoryService._create_stock_alert_if_needed", new=AsyncMock()):
        yield


@pytest.mark.asyncio
async def test_e2e_create_open_edit_refresh_payments_inventory_incentives_and_guards(billing_db):
    salon_id = billing_db["salon_id"]
    other_salon_id = billing_db["other_salon_id"]
    customer = billing_db["customer"]
    staff_1 = billing_db["staff_1"]
    staff_2 = billing_db["staff_2"]
    salon_svc_1 = billing_db["salon_svc_1"]
    salon_svc_2 = billing_db["salon_svc_2"]
    salon_prod = billing_db["salon_prod"]
    master_prod = billing_db["master_prod"]

    _set_actor(ROLE_SALON_OWNER, salon_id)
    now_iso = datetime.now(timezone.utc).isoformat()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # ------------------------------------------------------------------
        # 1. Create a new bill (service Rs.500 + 2x Argan Serum @ Rs.300 = Rs.1100)
        # ------------------------------------------------------------------
        create_resp = await client.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [
                    {
                        "salon_product_id": str(salon_prod.id),
                        "staff_id": str(staff_1.id),
                        "price": 300.0,
                        "quantity": 2,
                    }
                ],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 1100.0,
                "booking_source": "WALK_IN",
                "notes": "Initial bill",
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        appt_id = create_resp.json()["data"]["id"]

        inv_after_create = await ProductInventory.find_one(
            {"salon_id": salon_id, "product_id": str(master_prod.id), "is_deleted": False}
        )
        assert inv_after_create is not None
        assert inv_after_create.stock_quantity == 8  # 10 - 2

        assert await Invoice.find({"appointment_id": appt_id, "is_deleted": False}).count() == 1
        assert await Bill.find({"appointment_id": appt_id, "is_deleted": False}).count() == 1
        created_inv = await Invoice.find_one({"appointment_id": appt_id, "is_deleted": False})
        assert created_inv is not None
        assert await Payment.find({"invoice_id": str(created_inv.id), "is_deleted": False}).count() == 1

        # ------------------------------------------------------------------
        # 5. Attempt to create ANOTHER bill for this already billed appointment -> BLOCKED
        # ------------------------------------------------------------------
        dup_resp = await client.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "appointment_id": appt_id,
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 500.0,
                "booking_source": "APPOINTMENT",
            },
        )
        assert dup_resp.status_code in (400, 409), dup_resp.text
        assert "already been billed" in dup_resp.json()["message"].lower()

        # ------------------------------------------------------------------
        # 2. Open existing bill from Billing History
        # ------------------------------------------------------------------
        bills_resp = await client.get(f"/api/v1/billing/bills?salon_id={salon_id}")
        assert bills_resp.status_code == 200
        bill_items = bills_resp.json()["data"]["items"]
        assert len(bill_items) == 1
        assert bill_items[0]["appointment_id"] == appt_id
        assert bill_items[0]["total_amount"] == 1100.0

        detail_resp = await client.get(f"/api/v1/appointments/{appt_id}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["data"]["status"] == "COMPLETED"

        # ------------------------------------------------------------------
        # 3 & 6 & 7. Edit existing bill (change service, price, staff, product qty 2->4, method CASH->UPI)
        # ------------------------------------------------------------------
        # Hair Spa @ Rs.750 (staff_2) + 4x Argan Serum @ Rs.300 (staff_1) = Rs.1950, PARTIALLY_PAID Rs.1000 via UPI
        edit_resp = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_2.id), "staff_id": str(staff_2.id), "price": 750.0}
                ],
                "products": [
                    {
                        "salon_product_id": str(salon_prod.id),
                        "staff_id": str(staff_1.id),
                        "price": 300.0,
                        "quantity": 4,
                    }
                ],
                "payment_type": "UPI",
                "payment_status": "PARTIALLY_PAID",
                "paid_amount": 1000.0,
                "total_amount": 1950.0,
                "booking_source": "WALK_IN",
                "notes": "Updated to Hair Spa + 4 serums",
            },
        )
        assert edit_resp.status_code == 200, edit_resp.text
        edited_data = edit_resp.json()["data"]
        assert edited_data["total_price"] == 1950.0
        assert edited_data["payment_type"] == "UPI"
        assert edited_data["payment_status"] == "PARTIALLY_PAID"
        assert edited_data["paid_amount"] == 1000.0
        assert edited_data["notes"] == "Updated to Hair Spa + 4 serums"

        # Inventory: was 8 (after 2 sold), increased qty by +2 -> 6 remaining
        inv_after_increase = await ProductInventory.find_one(
            {"salon_id": salon_id, "product_id": str(master_prod.id), "is_deleted": False}
        )
        assert inv_after_increase.stock_quantity == 6

        # 10. Verify zero duplicate invoices, bills, or payment records
        assert await Invoice.find({"appointment_id": appt_id, "is_deleted": False}).count() == 1
        assert await Bill.find({"appointment_id": appt_id, "is_deleted": False}).count() == 1
        payments_after_edit_1 = await Payment.find(
            {"invoice_id": str(created_inv.id), "is_deleted": False}
        ).to_list()
        assert len(payments_after_edit_1) == 1
        assert payments_after_edit_1[0].amount == 1000.0
        assert payments_after_edit_1[0].payment_method == "UPI"

        # ------------------------------------------------------------------
        # 4. Refresh Billing History -> updated values appear accurately
        # ------------------------------------------------------------------
        refreshed_bills = await client.get(f"/api/v1/billing/bills?salon_id={salon_id}")
        assert refreshed_bills.status_code == 200
        refreshed_item = refreshed_bills.json()["data"]["items"][0]
        assert refreshed_item["id"] == str(created_inv.id)
        assert refreshed_item["total_amount"] == 1950.0
        assert refreshed_item["paid_amount"] == 1000.0
        assert refreshed_item["remaining_amount"] == 950.0
        assert refreshed_item["payment_status"] == "PARTIALLY_PAID"
        assert refreshed_item["payment_method"] == "UPI"
        assert refreshed_item["payment_methods"] == ["UPI"]
        assert refreshed_item["payment_breakdown"] == [{"method": "UPI", "amount": 1000.0}]

        # ------------------------------------------------------------------
        # 8. Verify staff incentives recalculate accurately after bill edit
        # ------------------------------------------------------------------
        updated_inv = await Invoice.get(created_inv.id)
        staff_cfgs = {
            str(staff_1.id): StaffIncentiveConfig(
                incentive_base=True, service_incentive_percent=10.0, product_incentive_percent=5.0
            ),
            str(staff_2.id): StaffIncentiveConfig(
                incentive_base=True, service_incentive_percent=20.0, product_incentive_percent=10.0
            ),
        }
        inc_summary = IncentiveCalculationService.calculate_invoice_incentives(
            invoice=updated_inv,
            staff_configs=staff_cfgs,
            appointment_status="COMPLETED",
            payments=payments_after_edit_1,
        )
        # Collected ratio = 1000 / 1950.
        # Service (staff_2, 20%): 750 * (1000/1950) * 0.20 = 76.92
        # Product (staff_1, 5%): 1200 * (1000/1950) * 0.05 = 30.77
        assert inc_summary.is_eligible is True
        assert inc_summary.lines[0].staff_id == str(staff_2.id)
        assert inc_summary.lines[1].staff_id == str(staff_1.id)
        assert inc_summary.total_service_incentive == round(round(750.0 * (1000.0 / 1950.0), 2) * 0.20, 2)
        assert inc_summary.total_product_incentive == round(round(1200.0 * (1000.0 / 1950.0), 2) * 0.05, 2)

        # ------------------------------------------------------------------
        # Edit again: decrease product qty 4 -> 1 and mark PAID via CARD
        # ------------------------------------------------------------------
        edit_resp_2 = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_2.id), "staff_id": str(staff_2.id), "price": 750.0}
                ],
                "products": [
                    {
                        "salon_product_id": str(salon_prod.id),
                        "staff_id": str(staff_1.id),
                        "price": 300.0,
                        "quantity": 1,
                    }
                ],
                "payment_type": "CARD",
                "payment_status": "PAID",
                "total_amount": 1050.0,
                "booking_source": "WALK_IN",
            },
        )
        assert edit_resp_2.status_code == 200, edit_resp_2.text
        inv_after_decrease = await ProductInventory.find_one(
            {"salon_id": salon_id, "product_id": str(master_prod.id), "is_deleted": False}
        )
        assert inv_after_decrease.stock_quantity == 9  # 10 - 1
        payments_after_edit_2 = await Payment.find(
            {"invoice_id": str(created_inv.id), "is_deleted": False}
        ).to_list()
        assert len(payments_after_edit_2) == 1
        assert payments_after_edit_2[0].amount == 1050.0
        assert payments_after_edit_2[0].payment_method == "CARD"

        # ------------------------------------------------------------------
        # 9. Verify permissions & salon-wise data isolation
        # ------------------------------------------------------------------
        # (a) Employee cannot edit bill
        _set_actor(ROLE_EMPLOYEE, salon_id, user_id=str(staff_1.id))
        emp_resp = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_2.id), "staff_id": str(staff_2.id), "price": 750.0}
                ],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 750.0,
            },
        )
        assert emp_resp.status_code == 403

        # (b) User from another salon cannot edit this salon's bill
        _set_actor(ROLE_SALON_OWNER, other_salon_id, user_id="507f1f77bcf86cd799439088")
        cross_resp = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": other_salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_2.id), "staff_id": str(staff_2.id), "price": 750.0}
                ],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 750.0,
            },
        )
        assert cross_resp.status_code in (403, 404)

        # (c) Manager from same salon CAN edit bill (even if status is BILLED)
        appt_doc = await Appointment.get(appt_id)
        appt_doc.status = "BILLED"
        await appt_doc.save()

        _set_actor(ROLE_SALON_MANAGER, salon_id, user_id="507f1f77bcf86cd799439077", branch_id=salon_id)
        mgr_resp = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_2.id), "staff_id": str(staff_2.id), "price": 800.0}
                ],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 800.0,
            },
        )
        assert mgr_resp.status_code == 200, mgr_resp.text
        inv_after_prod_removed = await ProductInventory.find_one(
            {"salon_id": salon_id, "product_id": str(master_prod.id), "is_deleted": False}
        )
        assert inv_after_prod_removed.stock_quantity == 10  # All sold products restored

        # (d) Cancelled appointment remains blocked from editing
        appt_doc.status = "CANCELLED"
        await appt_doc.save()
        cancelled_resp = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_2.id), "staff_id": str(staff_2.id), "price": 800.0}
                ],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 800.0,
            },
        )
        assert cancelled_resp.status_code in (400, 409)
        assert "cancelled" in cancelled_resp.json()["message"].lower()


@pytest.mark.asyncio
async def test_e2e_split_payments_and_pending_transitions_on_bill_edit(billing_db):
    """Verify split payments stay intact and PAID <-> PENDING transitions keep Payment ledger accurate without duplicates."""
    salon_id = billing_db["salon_id"]
    customer = billing_db["customer"]
    staff_1 = billing_db["staff_1"]
    salon_svc_1 = billing_db["salon_svc_1"]

    _set_actor(ROLE_SALON_OWNER, salon_id)
    now_iso = datetime.now(timezone.utc).isoformat()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Create a PARTIALLY_PAID bill (Rs.200 CASH out of Rs.500)
        create_resp = await client.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PARTIALLY_PAID",
                "paid_amount": 200.0,
                "total_amount": 500.0,
                "booking_source": "WALK_IN",
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        appt_id = create_resp.json()["data"]["id"]
        inv = await Invoice.find_one({"appointment_id": appt_id, "is_deleted": False})
        assert inv is not None

        # 2. Pay remaining Rs.300 via UPI -> creates split payment (200 CASH + 300 UPI)
        pay_resp = await client.put(
            f"/api/v1/appointments/{appt_id}/payment",
            json={"payment_status": "PAID", "payment_type": "UPI"},
        )
        assert pay_resp.status_code == 200, pay_resp.text
        payments = await Payment.find({"invoice_id": str(inv.id), "is_deleted": False}).to_list()
        assert len(payments) == 2

        # 3. Edit bill notes without changing total/paid -> split payment breakdown preserved
        edit_notes_resp = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 500.0,
                "notes": "Updated notes only",
            },
        )
        assert edit_notes_resp.status_code == 200, edit_notes_resp.text
        payments_after_notes = await Payment.find({"invoice_id": str(inv.id), "is_deleted": False}).to_list()
        assert len(payments_after_notes) == 2
        assert {p.payment_method for p in payments_after_notes} == {"CASH", "UPI"}

        # 4. Edit bill to PENDING -> all unrefunded payments soft-deleted, paid=0
        edit_pending_resp = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PENDING",
                "total_amount": 500.0,
            },
        )
        assert edit_pending_resp.status_code == 200, edit_pending_resp.text
        assert await Payment.find({"invoice_id": str(inv.id), "is_deleted": False}).count() == 0

        # 5. Edit bill back to PAID via UPI -> single UPI payment of Rs.500 created
        edit_paid_resp = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [],
                "payment_type": "UPI",
                "payment_status": "PAID",
                "total_amount": 500.0,
            },
        )
        assert edit_paid_resp.status_code == 200, edit_paid_resp.text
        final_payments = await Payment.find({"invoice_id": str(inv.id), "is_deleted": False}).to_list()
        assert len(final_payments) == 1
        assert final_payments[0].amount == 500.0
        assert final_payments[0].payment_method == "UPI"

        # Verify appointments list (History & Bills) also reflects updated state
        list_resp = await client.get(f"/api/v1/appointments/list?salon_id={salon_id}&status=Completed")
        assert list_resp.status_code == 200, list_resp.text
        list_items = list_resp.json()["data"]["items"]
        assert len(list_items) == 1
        assert list_items[0]["payment_status"] == "PAID"
        assert list_items[0]["payment_methods"] == ["UPI"]

        # 6. Repeated save with only notes changed -> payment_history paid_at and Payment record not overwritten
        appt_before_repeat = await Appointment.get(appt_id)
        bill_before_repeat = await Bill.find_one({"appointment_id": appt_id, "is_deleted": False})
        pmt_before_repeat = await Payment.find_one({"invoice_id": str(inv.id), "is_deleted": False})
        orig_appt_paid_at = appt_before_repeat.payment_history[0].paid_at
        orig_bill_paid_at = bill_before_repeat.payment_history[0].paid_at
        orig_pmt_updated_at = pmt_before_repeat.updated_at

        repeat_resp = await client.put(
            f"/api/v1/appointments/{appt_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [],
                "payment_type": "UPI",
                "payment_status": "PAID",
                "total_amount": 500.0,
                "notes": "Repeated save notes only",
            },
        )
        assert repeat_resp.status_code == 200, repeat_resp.text
        appt_after_repeat = await Appointment.get(appt_id)
        bill_after_repeat = await Bill.find_one({"appointment_id": appt_id, "is_deleted": False})
        pmt_after_repeat = await Payment.find_one({"invoice_id": str(inv.id), "is_deleted": False})
        assert appt_after_repeat.payment_history[0].paid_at == orig_appt_paid_at
        assert bill_after_repeat.payment_history[0].paid_at == orig_bill_paid_at
        assert pmt_after_repeat.updated_at == orig_pmt_updated_at

        # 7. Dashboard payment summary reflects edited UPI Rs.500 (not stale CASH)
        from app.services.payment_summary import compute_salon_payment_summary
        dash_summary = await compute_salon_payment_summary(salon_id)
        assert dash_summary.today.upi == 500.0
        assert dash_summary.today.cash == 0.0
        assert dash_summary.today.total == 500.0


@pytest.mark.asyncio
async def test_e2e_refund_protection_brand_inventory_and_upcoming_billing_regression(billing_db):
    """
    Verify:
    - Partial refund protection during bill edit
    - Brand-matched product inventory idempotency on repeated saves
    - Upcoming Bookings -> Open in Billing flow + duplicate billing prevention
    - Transaction failure propagates to optional_mongo_transaction for rollback
    """
    salon_id = billing_db["salon_id"]
    customer = billing_db["customer"]
    staff_1 = billing_db["staff_1"]
    salon_svc_1 = billing_db["salon_svc_1"]
    salon_prod = billing_db["salon_prod"]
    master_prod = billing_db["master_prod"]

    # Add a branded product + inventory to verify brand-specific matching
    brand = Brand(
        id=ObjectId("507f1f77bcf86cd799439061"),
        tenant_id=salon_id,
        name="Moroccanoil",
    )
    await brand.insert()
    branded_salon_prod = SalonProduct(
        id=ObjectId("507f1f77bcf86cd799439062"),
        tenant_id=salon_id,
        salon_id=salon_id,
        product_id=str(master_prod.id),
        brand_id=str(brand.id),
        price=400.0,
        product_type="SELLING",
        status="ACTIVE",
    )
    await branded_salon_prod.insert()
    branded_inv = ProductInventory(
        tenant_id=salon_id,
        salon_id=salon_id,
        product_id=str(master_prod.id),
        brand_id=str(brand.id),
        product_name_snapshot="Argan Serum",
        brand_name_snapshot="Moroccanoil",
        category="Haircare",
        product_type="SELLING",
        stock_quantity=5,
        min_threshold=1,
        buying_price=200.0,
        selling_price=400.0,
        total_value=1000.0,
    )
    await branded_inv.insert()
    await InventoryTransaction(
        tenant_id=salon_id,
        salon_id=salon_id,
        product_id=str(master_prod.id),
        brand_id=str(brand.id),
        type="PURCHASE",
        transaction_type="PURCHASE",
        quantity=5,
        quantity_change=5,
        price=200.0,
        unit_cost=200.0,
        stock_before=0,
        stock_after=5,
    ).insert()

    _set_actor(ROLE_SALON_OWNER, salon_id)
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()

    # Create an upcoming CONFIRMED appointment
    upcoming_appt = Appointment(
        tenant_id=salon_id,
        salon_id=salon_id,
        customer_id=str(customer.id),
        customer_name="Priya Sharma",
        customer_phone="+919876543210",
        staff_id=str(staff_1.id),
        start_datetime=now_dt,
        end_datetime=now_dt,
        status="CONFIRMED",
        booking_source="QUICK_REGISTER",
    )
    await upcoming_appt.insert()
    upcoming_id = str(upcoming_appt.id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Open upcoming appointment in Billing and submit
        bill_upcoming = await client.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "appointment_id": upcoming_id,
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [
                    {
                        "salon_product_id": str(branded_salon_prod.id),
                        "staff_id": str(staff_1.id),
                        "price": 400.0,
                        "quantity": 1,
                    }
                ],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 900.0,
                "booking_source": "APPOINTMENT",
            },
        )
        assert bill_upcoming.status_code == 201, bill_upcoming.text

        # Second attempt to bill the same upcoming appointment -> BLOCKED
        dup_upcoming = await client.post(
            "/api/v1/appointments/frontdesk",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "appointment_id": upcoming_id,
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 500.0,
                "booking_source": "APPOINTMENT",
            },
        )
        assert dup_upcoming.status_code in (400, 409)
        assert "already been billed" in dup_upcoming.json()["message"].lower()

        # Check branded inventory was not altered until edit (note: existing appointment bill path uses update_invoice_from_appointment;
        # now edit branded product quantity 1 -> 2 and verify repeated identical save produces 0 extra stock txs)
        branded_before = await ProductInventory.find_one(
            {"salon_id": salon_id, "product_id": str(master_prod.id), "brand_id": str(brand.id), "is_deleted": False}
        )
        start_branded_qty = branded_before.stock_quantity

        edit_brand_resp = await client.put(
            f"/api/v1/appointments/{upcoming_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [
                    {
                        "salon_product_id": str(branded_salon_prod.id),
                        "staff_id": str(staff_1.id),
                        "price": 400.0,
                        "quantity": 2,
                    }
                ],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 1300.0,
            },
        )
        assert edit_brand_resp.status_code == 200, edit_brand_resp.text
        branded_after = await ProductInventory.find_one(
            {"salon_id": salon_id, "product_id": str(master_prod.id), "brand_id": str(brand.id), "is_deleted": False}
        )
        assert branded_after.stock_quantity == start_branded_qty - 1
        # Unbranded inventory remained untouched (10)
        unbranded_inv = await ProductInventory.find_one(
            {"salon_id": salon_id, "product_id": str(master_prod.id), "brand_id": None, "is_deleted": False}
        )
        assert unbranded_inv.stock_quantity == 10

        tx_count_before = await InventoryTransaction.find(
            {"salon_id": salon_id, "product_id": str(master_prod.id), "brand_id": str(brand.id), "is_deleted": False}
        ).count()

        # Repeated save with unchanged product quantity -> zero new inventory transactions
        repeat_brand_resp = await client.put(
            f"/api/v1/appointments/{upcoming_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [
                    {
                        "salon_product_id": str(branded_salon_prod.id),
                        "staff_id": str(staff_1.id),
                        "price": 400.0,
                        "quantity": 2,
                    }
                ],
                "payment_type": "CASH",
                "payment_status": "PAID",
                "total_amount": 1300.0,
                "notes": "No quantity change",
            },
        )
        assert repeat_brand_resp.status_code == 200
        tx_count_after = await InventoryTransaction.find(
            {"salon_id": salon_id, "product_id": str(master_prod.id), "brand_id": str(brand.id), "is_deleted": False}
        ).count()
        assert tx_count_after == tx_count_before

        # 2. Refund protection: record partial refund of Rs.300 on the Payment (1300 -> net 1000)
        inv = await Invoice.find_one({"appointment_id": upcoming_id, "is_deleted": False})
        pmt = await Payment.find_one({"invoice_id": str(inv.id), "is_deleted": False})
        from app.services.billing import BillingService
        await BillingService().record_refund(str(pmt.id), 300.0, "Partial service adjustment")

        # Attempting to edit bill to PENDING (paid=0 < net non-refunded 1000) must fail
        reduce_below_refund = await client.put(
            f"/api/v1/appointments/{upcoming_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [
                    {
                        "salon_product_id": str(branded_salon_prod.id),
                        "staff_id": str(staff_1.id),
                        "price": 400.0,
                        "quantity": 2,
                    }
                ],
                "payment_type": "CASH",
                "payment_status": "PENDING",
                "total_amount": 1300.0,
            },
        )
        assert reduce_below_refund.status_code in (400, 409)
        assert "refund" in reduce_below_refund.json()["message"].lower()

        # Editing notes while keeping PARTIALLY_PAID Rs.1000 succeeds and preserves refunded payment
        valid_partial_edit = await client.put(
            f"/api/v1/appointments/{upcoming_id}",
            json={
                "salon_id": salon_id,
                "customer_id": str(customer.id),
                "start_datetime": now_iso,
                "services": [
                    {"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 500.0}
                ],
                "products": [
                    {
                        "salon_product_id": str(branded_salon_prod.id),
                        "staff_id": str(staff_1.id),
                        "price": 400.0,
                        "quantity": 2,
                    }
                ],
                "payment_type": "CASH",
                "payment_status": "PARTIALLY_PAID",
                "paid_amount": 1000.0,
                "total_amount": 1300.0,
                "notes": "Note updated after partial refund",
            },
        )
        assert valid_partial_edit.status_code == 200, valid_partial_edit.text
        pmt_after_valid = await Payment.get(pmt.id)
        assert pmt_after_valid.refunded_amount == 300.0
        assert pmt_after_valid.amount == 1300.0

        # 3. Verify transaction failure propagates out of optional_mongo_transaction for rollback
        from contextlib import asynccontextmanager
        tx_state = {"aborted": False}

        @asynccontextmanager
        async def _fake_failing_tx():
            try:
                yield None
            except Exception:
                tx_state["aborted"] = True
                raise

        with patch("app.services.appointment.optional_mongo_transaction", new=_fake_failing_tx), \
             patch.object(
                 appointments.appointment_service.bill_service,
                 "update_bill_from_appointment",
                 new=AsyncMock(side_effect=RuntimeError("Simulated DB failure")),
             ):
            with pytest.raises(RuntimeError, match="Simulated DB failure"):
                await appointments.appointment_service.update_frontdesk_appointment(
                    appointment_id=upcoming_id,
                    salon_id=salon_id,
                    customer_id=str(customer.id),
                    start_datetime=now_dt,
                    services=[{"salon_service_id": str(salon_svc_1.id), "staff_id": str(staff_1.id), "price": 1000.0}],
                    products=[],
                    payment_type="CASH",
                    payment_status="PAID",
                    paid_amount=None,
                    total_amount=1000.0,
                )
        assert tx_state["aborted"] is True


