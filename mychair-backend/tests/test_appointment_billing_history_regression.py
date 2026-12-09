"""
Comprehensive Regression Test Suite for Appointment-Originated Billing History Consistency.

Covers all 10 mandatory requirements:
1. Normal billing creates a record visible in history (/billing/bills, /appointments/list, client history).
2. Appointment-originated billing (Appointments -> Upcoming Bookings -> Open in Billing -> Complete Billing)
   creates a record visible in the exact same history.
3. Both records have compatible billing structures (Invoice, Bill, Payment, status, finalized_at, items, staff, payment_breakdown).
4. Appointment-originated bill appears in history after successful payment (including cross-month scheduled dates,
   pre-existing DRAFT invoices, and Super Admin 'system' context).
5. Failed payment / persistence failure does not create an incorrectly completed bill or leave the appointment COMPLETED.
6. Repeated submissions (same idempotency_key replay, concurrent submissions, different-key retries) do not create duplicates.
7. Appointment status remains synchronized (excluded from Upcoming Bookings, marked COMPLETED, payment_status synced).
8. Dashboard totals and staff earnings/incentives remain accurate.
9. Split-payment records remain accurate across history, details, and payment summary.
10. Existing billing edit functionality continues working on appointment-originated bills.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import sys
import types
from typing import Any, Dict
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from beanie import init_beanie
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient
import pytest

from app.core import tenant_context
from app.core.exceptions import (
    IdempotencyConflictException,
    ImmutableResourceException,
    ResourceNotFoundException,
    TenantAccessDeniedException,
)
from app.db.connection import BEANIE_MODELS
from app.models.appointment import Appointment, ServiceSnapshot
from app.models.bill import Bill
from app.models.billing import Invoice, Payment
from app.models.customer import Customer
from app.models.inventory import InventoryTransaction, ProductInventory
from app.models.product import Product
from app.models.salon import Salon
from app.models.salon_product import SalonProduct
from app.models.salon_service import SalonService
from app.models.service import Service
from app.models.tenant import Tenant
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.billing import BillingService
from app.services.my_earnings import MyEarningsService
from app.services.payment_summary import compute_salon_payment_summary
from app.services.salon_earnings import SalonEarningsService
from tests.conftest import make_user


def _import_endpoints():
    try:
        from app.api.v1.endpoints.appointments import (
            get_appointment_by_id,
            get_today_appointments,
            list_appointments,
        )
        from app.api.v1.endpoints.billing import get_bill_detail, list_bills
        from app.api.v1.endpoints.customers import get_customer
        from app.services.dashboard_service import DashboardService
        return list_bills, get_bill_detail, list_appointments, get_today_appointments, get_appointment_by_id, get_customer, DashboardService
    except (ModuleNotFoundError, TypeError):
        if "app.api.dependencies.feature_lock" not in sys.modules:
            fl = types.ModuleType("app.api.dependencies.feature_lock")
            fl.require_feature_unlocked = lambda *a, **kw: (lambda: None)
            fl.require_any_feature_unlocked = lambda *a, **kw: (lambda: None)
            sys.modules["app.api.dependencies.feature_lock"] = fl

        if "app.services.subscription_service" not in sys.modules:
            ss = types.ModuleType("app.services.subscription_service")

            class _StubSubscriptionService:
                async def get_dashboard_stats(self) -> Dict[str, Any]:
                    return {}

            ss.SubscriptionService = _StubSubscriptionService
            sys.modules["app.services.subscription_service"] = ss

        from app.api.v1.endpoints.appointments import (
            get_appointment_by_id,
            get_today_appointments,
            list_appointments,
        )
        from app.api.v1.endpoints.billing import get_bill_detail, list_bills
        from app.api.v1.endpoints.customers import get_customer
        from app.services.dashboard_service import DashboardService
        return list_bills, get_bill_detail, list_appointments, get_today_appointments, get_appointment_by_id, get_customer, DashboardService


(
    list_bills,
    get_bill_detail,
    list_appointments,
    get_today_appointments,
    get_appointment_by_id,
    get_customer,
    DashboardService,
) = _import_endpoints()


async def _init_mock_db() -> None:
    client = AsyncMongoMockClient()
    db_name = f"mychair_appt_bill_hist_{ObjectId()}"
    await init_beanie(database=client[db_name], document_models=BEANIE_MODELS)


def _json(res: Any) -> Dict[str, Any]:
    if hasattr(res, "body"):
        return json.loads(res.body.decode("utf-8"))
    return res


async def _setup_fixtures() -> Dict[str, Any]:
    tenant_oid = ObjectId()
    tid = str(tenant_oid)
    tenant = Tenant(
        id=tenant_oid,
        name="Glamour Studio",
        slug=f"glamour-{tid[-6:]}",
        owner_email="owner@glamour.com",
        timezone="Asia/Kolkata",
        currency="INR",
    )
    await tenant.insert()

    salon = Salon(
        tenant_id=tid,
        name="Glamour Main Branch",
        phone="9876543210",
        timezone="Asia/Kolkata",
    )
    await salon.insert()

    owner = User(
        tenant_id=tid,
        role="salon_owner",
        email="owner@glamour.com",
        hashed_password="x",
        first_name="Vikram",
        last_name="Owner",
        is_active=True,
    )
    await owner.insert()

    stylist = User(
        tenant_id=tid,
        role="employee",
        email="asha@glamour.com",
        hashed_password="x",
        first_name="Asha",
        last_name="Stylist",
        is_active=True,
        incentive_base=True,
        service_incentive_percent=10.0,
        product_incentive_percent=5.0,
    )
    await stylist.insert()

    customer = Customer(
        tenant_id=tid,
        first_name="Meera",
        last_name="Kapoor",
        phone="9876500123",
    )
    await customer.insert()

    svc = Service(
        tenant_id=tid,
        name="Signature Haircut",
        category="Hair",
        price=1000.0,
        duration_minutes=45,
        tax_rate=0.0,
    )
    await svc.insert()

    salon_svc = SalonService(
        tenant_id=tid,
        salon_id=tid,
        service_id=str(svc.id),
        price=1000.0,
        status="ACTIVE",
    )
    await salon_svc.insert()

    prod = Product(
        tenant_id=tid,
        name="Argan Serum",
        category="Haircare",
        price=500.0,
        tax_rate=0.0,
    )
    await prod.insert()

    salon_prod = SalonProduct(
        tenant_id=tid,
        salon_id=tid,
        product_id=str(prod.id),
        price=500.0,
        status="ACTIVE",
    )
    await salon_prod.insert()

    inv_item = ProductInventory(
        tenant_id=tid,
        salon_id=tid,
        product_id=str(prod.id),
        product_name_snapshot="Argan Serum",
        stock_quantity=10,
        buying_price=200.0,
    )
    await inv_item.insert()
    await InventoryTransaction(
        tenant_id=tid,
        salon_id=tid,
        product_id=str(prod.id),
        transaction_type="STOCK_IN",
        type="PURCHASE",
        quantity=10,
        quantity_change=10,
        unit_cost=200.0,
    ).insert()

    return {
        "tenant_id": tid,
        "owner": owner,
        "stylist": stylist,
        "customer": customer,
        "service": svc,
        "salon_service": salon_svc,
        "product": prod,
        "salon_product": salon_prod,
        "inventory": inv_item,
    }


async def _call_list_appointments(**kwargs: Any) -> Dict[str, Any]:
    defaults: Dict[str, Any] = {
        "page": 1,
        "limit": 20,
        "search": None,
        "status_filter": "Completed",
        "payment_status": None,
        "payment_method": None,
        "sort_by": "start_datetime",
        "sort_order": "desc",
        "date_from": None,
        "date_to": None,
        "month": None,
        "year": None,
    }
    defaults.update(kwargs)
    return _json(await list_appointments(**defaults))


def test_normal_and_appointment_billing_produce_compatible_history_records() -> None:
    """
    Tests 1, 2, 3, 4, 7, 8, 9:
    - Normal billing & Appointment-originated billing (from Upcoming Bookings) both create
      canonical Invoice, Bill, Payment records visible in /billing/bills, /appointments/list,
      client billing history, bill details, dashboard totals, and staff earnings.
    - Inventory is deducted for both paths.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        ssvc = env["salon_service"]
        sprod = env["salon_product"]

        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))

        appt_svc = AppointmentService()
        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc.astimezone(ZoneInfo("Asia/Kolkata"))
        today_str = now_ist.strftime("%Y-%m-%d")

        try:
            # 1) Normal walk-in billing
            walkin_appt = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                booking_source="WALK_IN",
                idempotency_key="walkin-key-1",
                send_whatsapp=False,
            )

            # 2) Create an Upcoming Booking (Quick Appointment) -> Open in Billing -> Complete Billing with split + product
            upcoming_appt = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Meera Kapoor",
                customer_phone="9876500123",
                appointment_date=today_str,
                appointment_time="15:30",
                type="Appointment",
                start_datetime=now_utc,
                end_datetime=now_utc + timedelta(minutes=30),
                status="SCHEDULED",
                booking_source="QUICK_REGISTER",
                payment_status="PENDING",
            )
            await upcoming_appt.insert()

            # Confirm it appears in Upcoming Bookings before billing
            with patch(
                "app.api.v1.endpoints.appointments.whatsapp_service.latest_status_for_appointment",
                new=AsyncMock(return_value="pending"),
            ):
                today_before = _json(
                    await get_today_appointments(
                        salon_id=tid,
                        search=None,
                        date=today_str,
                        current_user=owner,
                    )
                )
            assert any(item["id"] == str(upcoming_appt.id) for item in today_before["data"]["items"])

            # Complete Billing from Open in Billing (with service + product + split payment)
            billed_appt = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[{"salon_product_id": str(sprod.id), "staff_id": str(stylist.id), "price": 500.0, "quantity": 1}],
                payment_type="SPLIT",
                payment_status="PAID",
                paid_amount=1500.0,
                total_amount=1500.0,
                payments=[
                    {"method": "CASH", "amount": 600.0},
                    {"method": "UPI", "amount": 900.0},
                ],
                booking_source="APPOINTMENT",
                appointment_id=str(upcoming_appt.id),
                idempotency_key="appt-key-1",
                send_whatsapp=False,
            )

            # Appointment status & payment synced; removed from Upcoming Bookings
            assert str(billed_appt.id) == str(upcoming_appt.id)
            assert billed_appt.status == "COMPLETED"
            assert billed_appt.payment_status == "PAID"
            assert billed_appt.payment_type == "SPLIT"
            assert billed_appt.paid_amount == pytest.approx(1500.0)

            today_after = _json(
                await get_today_appointments(
                    salon_id=tid,
                    search=None,
                    date=today_str,
                    current_user=owner,
                )
            )
            assert all(item["id"] != str(upcoming_appt.id) for item in today_after["data"]["items"])

            # Verify product inventory was deducted for appointment-originated billing
            inv_after = await ProductInventory.get(env["inventory"].id)
            assert inv_after.stock_quantity == 9

            # 3) Compare persisted Invoice records — both must have identical canonical structure
            walkin_inv = await Invoice.find_one({"appointment_id": str(walkin_appt.id), "is_deleted": False})
            appt_inv = await Invoice.find_one({"appointment_id": str(billed_appt.id), "is_deleted": False})
            assert walkin_inv is not None
            assert appt_inv is not None
            assert walkin_inv.status == "FINALIZED"
            assert appt_inv.status == "FINALIZED"
            assert appt_inv.finalized_at is not None
            assert appt_inv.tenant_id == tid
            assert appt_inv.salon_id == tid
            assert appt_inv.appointment_id == str(upcoming_appt.id)
            assert appt_inv.total_amount == pytest.approx(1500.0)
            assert appt_inv.paid_amount == pytest.approx(1500.0)
            assert appt_inv.payment_method == "SPLIT"

            # Verify Payment ledger has idempotency_key set on appointment-originated split payments
            appt_pmts = await Payment.find({"invoice_id": str(appt_inv.id), "is_deleted": False}).to_list()
            assert len(appt_pmts) == 2
            assert {p.payment_method: p.amount for p in appt_pmts} == {"CASH": 600.0, "UPI": 900.0}
            assert all(p.idempotency_key and p.idempotency_key.startswith("appt-key-1:") for p in appt_pmts)

            # 4) Both visible in Billing -> History (/billing/bills)
            with patch(
                "app.api.v1.endpoints.billing.whatsapp_service.latest_statuses_for_invoices",
                new=AsyncMock(return_value={}),
            ):
                bills_res = _json(
                    await list_bills(
                        salon_id=tid,
                        month=now_ist.month,
                        year=now_ist.year,
                        current_user=owner,
                    )
                )
            assert bills_res["data"]["total"] == 2
            bill_items = bills_res["data"]["items"]
            appt_bill_row = next((b for b in bill_items if b["appointment_id"] == str(upcoming_appt.id)), None)
            assert appt_bill_row is not None
            assert appt_bill_row["is_split_payment"] is True
            assert appt_bill_row["payment_methods"] == ["CASH", "UPI"]
            assert appt_bill_row["total_amount"] == pytest.approx(1500.0)
            assert appt_bill_row["paid_amount"] == pytest.approx(1500.0)

            # Bill detail accessible with services, products, staff, payment methods
            with patch(
                "app.api.v1.endpoints.billing.whatsapp_service.latest_status_for_invoice",
                new=AsyncMock(return_value="pending"),
            ):
                detail_res = _json(await get_bill_detail(bill_id=str(appt_inv.id), current_user=owner))
            assert detail_res["data"]["appointment_id"] == str(upcoming_appt.id)
            assert len(detail_res["data"]["services"]) == 1
            assert len(detail_res["data"]["products"]) == 1
            assert detail_res["data"]["services"][0]["staff_id"] == str(stylist.id)
            assert detail_res["data"]["products"][0]["staff_id"] == str(stylist.id)
            assert detail_res["data"]["payment_breakdown"] == [
                {"method": "CASH", "amount": 600.0},
                {"method": "UPI", "amount": 900.0},
            ]

            # Both visible in Billing -> History & Bills (/appointments/list)
            with patch(
                "app.api.v1.endpoints.appointments.whatsapp_service.latest_statuses_for_appointments",
                new=AsyncMock(return_value={}),
            ):
                appts_res = await _call_list_appointments(
                    salon_id=tid,
                    status_filter="Completed",
                    month=now_ist.month,
                    year=now_ist.year,
                    current_user=owner,
                )
            returned_appt_ids = {r["id"] for r in appts_res["data"]["items"]}
            assert str(walkin_appt.id) in returned_appt_ids
            assert str(upcoming_appt.id) in returned_appt_ids

            # Client billing history includes both bills
            cust_res = _json(await get_customer(customer_id=str(customer.id), current_user=owner))
            cust_inv_ids = {b["id"] for b in cust_res["data"]["billing_history"]}
            assert str(walkin_inv.id) in cust_inv_ids
            assert str(appt_inv.id) in cust_inv_ids

            # 8 & 9) Dashboard, payment summary, salon earnings & staff incentives reconcile exactly (1000 + 1500 = 2500)
            dash = await DashboardService().get_dashboard(owner, tid, {})
            kpi_map = {k.key: k.value for k in dash.kpis}
            assert "2,500" in kpi_map["today_revenue"]
            assert "2,500" in kpi_map["monthly_revenue"]

            pay_sum = await compute_salon_payment_summary(tid)
            assert pay_sum.today.cash == pytest.approx(1600.0)  # 1000 walkin + 600 appt
            assert pay_sum.today.upi == pytest.approx(900.0)
            assert pay_sum.today.total == pytest.approx(2500.0)

            my_earn = await MyEarningsService().get_summary(stylist, period="month")
            # Services: 1000 + 1000 = 2000 @ 10% = 200; Product: 500 @ 5% = 25 -> 225 incentive
            assert my_earn.month_service_value == pytest.approx(2000.0)
            assert my_earn.month_product_value == pytest.approx(500.0)
            assert my_earn.month_incentives_to_date == pytest.approx(225.0)

            salon_earn = await SalonEarningsService().get_report(owner, period="month")
            assert salon_earn.summary.total_revenue == pytest.approx(2500.0)
            assert salon_earn.summary.invoice_count == 2
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_cross_month_and_draft_invoice_and_super_admin_system_context() -> None:
    """
    Tests 4 & edge cases:
    - An upcoming appointment scheduled in the previous month and billed this month
      appears in THIS month's Billing -> History (/appointments/list AND /billing/bills).
    - A pre-existing DRAFT invoice linked to an appointment is finalized on Complete Billing.
    - Billing under Super Admin 'system' tenant context still persists valid tenant_id and
      remains visible in both /billing/bills and /appointments/list.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        ssvc = env["salon_service"]

        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc.astimezone(ZoneInfo("Asia/Kolkata"))
        prev_month_utc = (
            datetime(now_ist.year, now_ist.month, 1, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
            .astimezone(timezone.utc)
            - timedelta(days=3)
        )

        # Simulate Super Admin acting with 'system' tenant context (no X-Tenant-ID)
        super_admin = make_user("super_admin", user_id=str(ObjectId()), tenant_id="system")
        tenant_context.set_tenant_id("system")
        tenant_context.set_user_id(str(super_admin.id))

        appt_svc = AppointmentService()
        billing_svc = BillingService()

        try:
            # Cross-month scheduled appointment with a pre-existing DRAFT invoice
            cross_appt = Appointment(
                tenant_id=None,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Meera Kapoor",
                customer_phone="9876500123",
                appointment_date=prev_month_utc.strftime("%Y-%m-%d"),
                appointment_time="14:00",
                type="Appointment",
                start_datetime=prev_month_utc,
                end_datetime=prev_month_utc + timedelta(minutes=30),
                status="SCHEDULED",
                booking_source="RECEPTIONIST",
                payment_status="PENDING",
            )
            await cross_appt.insert()

            draft_inv = await billing_svc.create_draft_invoice(
                salon_id=tid,
                customer_id=str(customer.id),
                appointment_id=str(cross_appt.id),
                items_payload=[
                    {
                        "item_type": "SERVICE",
                        "item_id": str(env["service"].id),
                        "name": "Signature Haircut",
                        "quantity": 1,
                        "unit_price": 1000.0,
                    }
                ],
            )
            await draft_inv.set({"created_at": prev_month_utc})
            assert draft_inv.status == "DRAFT"

            billed = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=prev_month_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="UPI",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                booking_source="APPOINTMENT",
                appointment_id=str(cross_appt.id),
                idempotency_key="cross-month-key-1",
                send_whatsapp=False,
            )
            assert billed.status == "COMPLETED"
            assert billed.tenant_id == tid

            final_inv = await Invoice.find_one({"appointment_id": str(cross_appt.id), "is_deleted": False})
            assert final_inv is not None
            assert final_inv.status == "FINALIZED"
            assert final_inv.finalized_at is not None
            assert final_inv.tenant_id == tid
            assert final_inv.tenant_id != "system"

            # Super admin ('system' context) queries /billing/bills and /appointments/list
            with patch(
                "app.api.v1.endpoints.billing.whatsapp_service.latest_statuses_for_invoices",
                new=AsyncMock(return_value={}),
            ):
                sa_bills = _json(
                    await list_bills(
                        salon_id=tid,
                        month=now_ist.month,
                        year=now_ist.year,
                        current_user=super_admin,
                    )
                )
            assert sa_bills["data"]["total"] == 1
            assert sa_bills["data"]["items"][0]["appointment_id"] == str(cross_appt.id)

            # Switch to salon owner tenant context — must ALSO see it in BOTH /billing/bills & /appointments/list
            tenant_context.set_tenant_id(tid)
            tenant_context.set_user_id(str(owner.id))

            with patch(
                "app.api.v1.endpoints.billing.whatsapp_service.latest_statuses_for_invoices",
                new=AsyncMock(return_value={}),
            ):
                owner_bills = _json(
                    await list_bills(
                        salon_id=tid,
                        month=now_ist.month,
                        year=now_ist.year,
                        current_user=owner,
                    )
                )
            assert owner_bills["data"]["total"] == 1

            with patch(
                "app.api.v1.endpoints.appointments.whatsapp_service.latest_statuses_for_appointments",
                new=AsyncMock(return_value={}),
            ):
                owner_appts = await _call_list_appointments(
                    salon_id=tid,
                    status_filter="Completed",
                    month=now_ist.month,
                    year=now_ist.year,
                    current_user=owner,
                )
            assert {r["id"] for r in owner_appts["data"]["items"]} == {str(cross_appt.id)}
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_failed_payment_and_persistence_error_leave_no_completed_bill() -> None:
    """
    Test 5:
    - Invalid payment allocation raises ImmutableResourceException and leaves appointment SCHEDULED with 0 bills.
    - Simulated invoice persistence failure rolls back appointment status & bill in standalone mode.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        ssvc = env["salon_service"]

        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        now_utc = datetime.now(timezone.utc)

        try:
            appt = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Meera Kapoor",
                customer_phone="9876500123",
                appointment_date=now_utc.strftime("%Y-%m-%d"),
                appointment_time="16:00",
                type="Appointment",
                start_datetime=now_utc,
                end_datetime=now_utc + timedelta(minutes=30),
                status="SCHEDULED",
                booking_source="QUICK_REGISTER",
                payment_status="PENDING",
            )
            await appt.insert()

            # Case A: invalid split payment amount (< total for PAID)
            with pytest.raises(ImmutableResourceException):
                await appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(customer.id),
                    start_datetime=now_utc,
                    services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                    products=[],
                    payment_type="SPLIT",
                    payment_status="PAID",
                    paid_amount=800.0,
                    total_amount=1000.0,
                    payments=[{"method": "CASH", "amount": 400.0}, {"method": "UPI", "amount": 400.0}],
                    booking_source="APPOINTMENT",
                    appointment_id=str(appt.id),
                    idempotency_key="fail-key-1",
                )

            refreshed = await Appointment.get(appt.id)
            assert refreshed.status == "SCHEDULED"
            assert await Invoice.find({"appointment_id": str(appt.id), "is_deleted": False}).count() == 0
            assert await Bill.find({"appointment_id": str(appt.id), "is_deleted": False}).count() == 0

            # Case B: invoice persistence failure rolls back appointment and bill
            with patch.object(
                appt_svc.billing_service,
                "create_invoice_from_appointment",
                new=AsyncMock(side_effect=RuntimeError("Simulated DB failure")),
            ):
                with pytest.raises(RuntimeError, match="Simulated DB failure"):
                    await appt_svc.create_frontdesk_appointment(
                        salon_id=tid,
                        customer_id=str(customer.id),
                        start_datetime=now_utc,
                        services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                        products=[],
                        payment_type="CASH",
                        payment_status="PAID",
                        paid_amount=1000.0,
                        total_amount=1000.0,
                        booking_source="APPOINTMENT",
                        appointment_id=str(appt.id),
                        idempotency_key="fail-key-2",
                    )

            refreshed_after_err = await Appointment.get(appt.id)
            assert refreshed_after_err.status == "SCHEDULED"
            assert await Invoice.find({"appointment_id": str(appt.id), "is_deleted": False}).count() == 0
            assert await Bill.find({"appointment_id": str(appt.id), "is_deleted": False}).count() == 0

            # Subsequent valid retry succeeds cleanly
            recovered = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                booking_source="APPOINTMENT",
                appointment_id=str(appt.id),
                idempotency_key="recover-key-1",
            )
            assert recovered.status == "COMPLETED"
            assert await Invoice.find({"appointment_id": str(appt.id), "is_deleted": False}).count() == 1
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_repeated_and_concurrent_submissions_prevent_duplicate_bills() -> None:
    """
    Test 6:
    - Replay with the same idempotency_key returns the same Appointment and creates only 1 Invoice/Bill/Payment.
    - Replay with a DIFFERENT idempotency_key for the same appointment_id raises ImmutableResourceException.
    - Concurrent submissions on the same appointment_id never create duplicate bills.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        ssvc = env["salon_service"]

        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        now_utc = datetime.now(timezone.utc)

        try:
            appt1 = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Meera Kapoor",
                customer_phone="9876500123",
                appointment_date=now_utc.strftime("%Y-%m-%d"),
                appointment_time="17:00",
                type="Appointment",
                start_datetime=now_utc,
                end_datetime=now_utc + timedelta(minutes=30),
                status="SCHEDULED",
                booking_source="QUICK_REGISTER",
                payment_status="PENDING",
            )
            await appt1.insert()

            # Concurrent submission with same key
            res = await asyncio.gather(
                appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(customer.id),
                    start_datetime=now_utc,
                    services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                    products=[],
                    payment_type="CASH",
                    payment_status="PAID",
                    paid_amount=1000.0,
                    total_amount=1000.0,
                    booking_source="APPOINTMENT",
                    appointment_id=str(appt1.id),
                    idempotency_key="dup-key-1",
                ),
                appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(customer.id),
                    start_datetime=now_utc,
                    services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                    products=[],
                    payment_type="CASH",
                    payment_status="PAID",
                    paid_amount=1000.0,
                    total_amount=1000.0,
                    booking_source="APPOINTMENT",
                    appointment_id=str(appt1.id),
                    idempotency_key="dup-key-1",
                ),
                return_exceptions=True,
            )
            ok_appts = [r for r in res if isinstance(r, Appointment)]
            errs = [r for r in res if isinstance(r, Exception)]
            assert len(ok_appts) >= 1
            assert all(isinstance(e, IdempotencyConflictException) for e in errs)

            # Sequential retry with same key succeeds idempotently
            replayed = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                booking_source="APPOINTMENT",
                appointment_id=str(appt1.id),
                idempotency_key="dup-key-1",
            )
            assert str(replayed.id) == str(appt1.id)

            # Different key on already-billed appointment_id is rejected
            with pytest.raises(ImmutableResourceException):
                await appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(customer.id),
                    start_datetime=now_utc,
                    services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                    products=[],
                    payment_type="CASH",
                    payment_status="PAID",
                    paid_amount=1000.0,
                    total_amount=1000.0,
                    booking_source="APPOINTMENT",
                    appointment_id=str(appt1.id),
                    idempotency_key="dup-key-different",
                )

            assert await Invoice.find({"appointment_id": str(appt1.id), "is_deleted": False}).count() == 1
            assert await Bill.find({"appointment_id": str(appt1.id), "is_deleted": False}).count() == 1
            inv = await Invoice.find_one({"appointment_id": str(appt1.id), "is_deleted": False})
            assert await Payment.find({"invoice_id": str(inv.id), "is_deleted": False}).count() == 1
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_edit_appointment_originated_bill_updates_history_and_totals() -> None:
    """
    Test 10:
    - Existing billing edit flow (update_frontdesk_appointment & get_appointment_by_id via Invoice ID or Appointment ID)
      continues working cleanly on appointment-originated bills without duplicating records.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        ssvc = env["salon_service"]

        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc.astimezone(ZoneInfo("Asia/Kolkata"))

        try:
            upcoming_appt = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Meera Kapoor",
                customer_phone="9876500123",
                appointment_date=now_ist.strftime("%Y-%m-%d"),
                appointment_time="18:00",
                type="Appointment",
                start_datetime=now_utc,
                end_datetime=now_utc + timedelta(minutes=30),
                status="SCHEDULED",
                booking_source="QUICK_REGISTER",
                payment_status="PENDING",
            )
            await upcoming_appt.insert()

            await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                booking_source="APPOINTMENT",
                appointment_id=str(upcoming_appt.id),
                idempotency_key="edit-orig-key-1",
            )

            inv = await Invoice.find_one({"appointment_id": str(upcoming_appt.id), "is_deleted": False})
            assert inv is not None

            # Verify get_appointment_by_id resolves via BOTH appointment_id and invoice_id
            with patch(
                "app.api.v1.endpoints.appointments.whatsapp_service.latest_status_for_appointment",
                new=AsyncMock(return_value="pending"),
            ):
                by_appt = _json(await get_appointment_by_id(id=str(upcoming_appt.id), current_user=owner))
                by_inv = _json(await get_appointment_by_id(id=str(inv.id), current_user=owner))
            assert by_appt["data"]["id"] == str(upcoming_appt.id)
            assert by_inv["data"]["id"] == str(upcoming_appt.id)

            # Edit bill to change price to 1200 and split Cash 500 + Card 700
            edited = await appt_svc.update_frontdesk_appointment(
                appointment_id=str(upcoming_appt.id),
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1200.0}],
                products=[],
                payment_type="SPLIT",
                payment_status="PAID",
                paid_amount=1200.0,
                total_amount=1200.0,
                payments=[{"method": "CASH", "amount": 500.0}, {"method": "CARD", "amount": 700.0}],
                booking_source="APPOINTMENT",
            )
            assert edited.total_price == pytest.approx(1200.0)
            assert edited.payment_type == "SPLIT"

            assert await Invoice.find({"appointment_id": str(upcoming_appt.id), "is_deleted": False}).count() == 1
            assert await Bill.find({"appointment_id": str(upcoming_appt.id), "is_deleted": False}).count() == 1

            with patch(
                "app.api.v1.endpoints.billing.whatsapp_service.latest_statuses_for_invoices",
                new=AsyncMock(return_value={}),
            ):
                bills_res = _json(
                    await list_bills(
                        salon_id=tid,
                        month=now_ist.month,
                        year=now_ist.year,
                        current_user=owner,
                    )
                )
            assert bills_res["data"]["total"] == 1
            assert bills_res["data"]["items"][0]["total_amount"] == pytest.approx(1200.0)
            assert bills_res["data"]["items"][0]["payment_methods"] == ["CASH", "CARD"]
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_tenant_and_branch_isolation_on_frontdesk_appointment_billing() -> None:
    """
    Safety Correction 1:
    - Cross-tenant appointment ID is rejected cleanly.
    - Cross-branch appointment ID within the same tenant is rejected and never reassigned.
    - Unauthorized salon_id is rejected even without appointment_id.
    - Legacy appointments with tenant_id=None or 'system' in ANOTHER salon cannot bypass isolation.
    - Legitimate legacy appointments (tenant_id=None or 'system') inside the SAME salon succeed and heal tenant_id.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        ssvc = env["salon_service"]

        # Create a second branch under Tenant A and a second isolated Tenant B
        branch_2 = Salon(
            tenant_id=tid,
            name="Aura West Branch",
            phone="9999911112",
            timezone="Asia/Kolkata",
        )
        await branch_2.insert()
        b2_id = str(branch_2.id)

        other_tid = str(ObjectId())
        await Tenant(
            id=ObjectId(other_tid),
            name="Rival Salon",
            slug="rival-salon",
            owner_email="rival@salon.com",
            timezone="Asia/Kolkata",
            currency="INR",
        ).insert()
        rival_salon = Salon(
            id=ObjectId(other_tid),
            tenant_id=other_tid,
            name="Rival Main",
            phone="8888877777",
            timezone="Asia/Kolkata",
        )
        await rival_salon.insert()

        rival_appt = Appointment(
            tenant_id=other_tid,
            salon_id=other_tid,
            customer_id=str(customer.id),
            customer_name="Rival Client",
            customer_phone="9000011111",
            appointment_date="2026-12-08",
            appointment_time="11:00",
            type="Appointment",
            start_datetime=datetime.now(timezone.utc),
            end_datetime=datetime.now(timezone.utc) + timedelta(minutes=30),
            status="SCHEDULED",
            payment_status="PENDING",
        )
        await rival_appt.insert()

        branch2_appt = Appointment(
            tenant_id=tid,
            salon_id=b2_id,
            customer_id=str(customer.id),
            customer_name="Branch 2 Client",
            customer_phone="9876500123",
            appointment_date="2026-12-08",
            appointment_time="12:00",
            type="Appointment",
            start_datetime=datetime.now(timezone.utc),
            end_datetime=datetime.now(timezone.utc) + timedelta(minutes=30),
            status="SCHEDULED",
            payment_status="PENDING",
        )
        await branch2_appt.insert()

        legacy_other_none = Appointment(
            tenant_id=None,
            salon_id=other_tid,
            customer_id=str(customer.id),
            customer_name="Legacy Other None",
            customer_phone="9000011112",
            appointment_date="2026-12-08",
            appointment_time="13:00",
            type="Appointment",
            start_datetime=datetime.now(timezone.utc),
            end_datetime=datetime.now(timezone.utc) + timedelta(minutes=30),
            status="SCHEDULED",
            payment_status="PENDING",
        )
        await legacy_other_none.insert()
        # Explicitly clear auto-tagged tenant_id to simulate legacy un-tenanted row
        await Appointment.find({"_id": legacy_other_none.id}).update({"$set": {"tenant_id": None}})

        legacy_other_sys = Appointment(
            tenant_id="system",
            salon_id=other_tid,
            customer_id=str(customer.id),
            customer_name="Legacy Other Sys",
            customer_phone="9000011113",
            appointment_date="2026-12-08",
            appointment_time="13:30",
            type="Appointment",
            start_datetime=datetime.now(timezone.utc),
            end_datetime=datetime.now(timezone.utc) + timedelta(minutes=30),
            status="SCHEDULED",
            payment_status="PENDING",
        )
        await legacy_other_sys.insert()

        legacy_own_none = Appointment(
            tenant_id=None,
            salon_id=tid,
            customer_id=str(customer.id),
            customer_name="Legacy Own None",
            customer_phone="9876500123",
            appointment_date="2026-12-08",
            appointment_time="14:00",
            type="Appointment",
            start_datetime=datetime.now(timezone.utc),
            end_datetime=datetime.now(timezone.utc) + timedelta(minutes=30),
            status="SCHEDULED",
            payment_status="PENDING",
        )
        await legacy_own_none.insert()
        await Appointment.find({"_id": legacy_own_none.id}).update({"$set": {"tenant_id": None}})

        legacy_own_sys = Appointment(
            tenant_id="system",
            salon_id=tid,
            customer_id=str(customer.id),
            customer_name="Legacy Own Sys",
            customer_phone="9876500123",
            appointment_date="2026-12-08",
            appointment_time="14:30",
            type="Appointment",
            start_datetime=datetime.now(timezone.utc),
            end_datetime=datetime.now(timezone.utc) + timedelta(minutes=30),
            status="SCHEDULED",
            payment_status="PENDING",
        )
        await legacy_own_sys.insert()

        valid_own = Appointment(
            tenant_id=tid,
            salon_id=tid,
            customer_id=str(customer.id),
            customer_name="Valid Own",
            customer_phone="9876500123",
            appointment_date="2026-12-08",
            appointment_time="15:00",
            type="Appointment",
            start_datetime=datetime.now(timezone.utc),
            end_datetime=datetime.now(timezone.utc) + timedelta(minutes=30),
            status="SCHEDULED",
            payment_status="PENDING",
        )
        await valid_own.insert()

        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        now_utc = datetime.now(timezone.utc)
        svc_payload = [{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}]

        try:
            # 1) Cross-tenant appointment ID rejected
            with pytest.raises(TenantAccessDeniedException):
                await appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(customer.id),
                    start_datetime=now_utc,
                    services=svc_payload,
                    products=[],
                    payment_type="CASH",
                    payment_status="PAID",
                    paid_amount=1000.0,
                    total_amount=1000.0,
                    appointment_id=str(rival_appt.id),
                    idempotency_key="iso-rival-1",
                )

            # 2) Cross-branch appointment ID within same tenant rejected & not reassigned
            with pytest.raises(TenantAccessDeniedException):
                await appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(customer.id),
                    start_datetime=now_utc,
                    services=svc_payload,
                    products=[],
                    payment_type="CASH",
                    payment_status="PAID",
                    paid_amount=1000.0,
                    total_amount=1000.0,
                    appointment_id=str(branch2_appt.id),
                    idempotency_key="iso-branch2-1",
                )
            branch2_after = await Appointment.get(branch2_appt.id)
            assert branch2_after.salon_id == b2_id
            assert branch2_after.status == "SCHEDULED"

            # 3) Unauthorized target salon_id belonging to another tenant rejected
            with pytest.raises(TenantAccessDeniedException):
                await appt_svc.create_frontdesk_appointment(
                    salon_id=other_tid,
                    customer_id=str(customer.id),
                    start_datetime=now_utc,
                    services=svc_payload,
                    products=[],
                    payment_type="CASH",
                    payment_status="PAID",
                    paid_amount=1000.0,
                    total_amount=1000.0,
                    idempotency_key="iso-other-salon-1",
                )

            # 4) Cross-tenant legacy tenant_id=None and 'system' rejected
            for bad_id, k in [(legacy_other_none.id, "iso-leg-none"), (legacy_other_sys.id, "iso-leg-sys")]:
                with pytest.raises(TenantAccessDeniedException):
                    await appt_svc.create_frontdesk_appointment(
                        salon_id=tid,
                        customer_id=str(customer.id),
                        start_datetime=now_utc,
                        services=svc_payload,
                        products=[],
                        payment_type="CASH",
                        payment_status="PAID",
                        paid_amount=1000.0,
                        total_amount=1000.0,
                        appointment_id=str(bad_id),
                        idempotency_key=k,
                    )

            # 5) Legitimate legacy appointments inside the SAME salon succeed & heal tenant_id
            billed_leg_none = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=svc_payload,
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                appointment_id=str(legacy_own_none.id),
                idempotency_key="iso-own-none-ok",
            )
            assert billed_leg_none.status == "COMPLETED"
            assert billed_leg_none.tenant_id == tid

            billed_leg_sys = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=svc_payload,
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                appointment_id=str(legacy_own_sys.id),
                idempotency_key="iso-own-sys-ok",
            )
            assert billed_leg_sys.status == "COMPLETED"
            assert billed_leg_sys.tenant_id == tid

            # 6) Valid appointment billing within correct salon succeeds
            billed_valid = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=svc_payload,
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                appointment_id=str(valid_own.id),
                idempotency_key="iso-valid-ok",
            )
            assert billed_valid.status == "COMPLETED"
            assert billed_valid.salon_id == tid
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_voided_invoice_rebilling_preserves_voided_history_and_blocks_duplicates() -> None:
    """
    Safety Correction 2:
    - A historical VOIDED invoice linked to an unbilled appointment does NOT block re-billing.
    - Re-billing creates a new FINALIZED invoice while preserving the historical VOIDED invoice unchanged.
    - Once the new active invoice exists, duplicate submissions are blocked.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        ssvc = env["salon_service"]
        sprod = env["salon_product"]

        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc.astimezone(ZoneInfo("Asia/Kolkata"))

        try:
            appt = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Void Rebill Client",
                customer_phone="9876500123",
                appointment_date=now_ist.strftime("%Y-%m-%d"),
                appointment_time="16:00",
                type="Appointment",
                start_datetime=now_utc,
                end_datetime=now_utc + timedelta(minutes=30),
                status="SCHEDULED",
                payment_status="PENDING",
            )
            await appt.insert()

            old_void_inv = Invoice(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                appointment_id=str(appt.id),
                invoice_number="INV-OLD-VOID-1",
                status="VOIDED",
                payment_status="PENDING",
                total_amount=750.0,
                paid_amount=0.0,
                remaining_amount=750.0,
            )
            await old_void_inv.insert()

            billed = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[{"salon_product_id": str(sprod.id), "staff_id": str(stylist.id), "price": 500.0, "quantity": 1}],
                payment_type="UPI",
                payment_status="PAID",
                paid_amount=1500.0,
                total_amount=1500.0,
                booking_source="APPOINTMENT",
                appointment_id=str(appt.id),
                idempotency_key="void-rebill-1",
            )
            assert billed.status == "COMPLETED"

            # Historical VOIDED invoice remains untouched; new FINALIZED invoice exists
            old_reloaded = await Invoice.get(old_void_inv.id)
            assert old_reloaded.status == "VOIDED"
            assert old_reloaded.total_amount == pytest.approx(750.0)

            active_invs = await Invoice.find(
                {"appointment_id": str(appt.id), "status": {"$ne": "VOIDED"}, "is_deleted": False}
            ).to_list()
            assert len(active_invs) == 1
            assert active_invs[0].status == "FINALIZED"
            assert active_invs[0].total_amount == pytest.approx(1500.0)
            assert str(active_invs[0].id) != str(old_void_inv.id)

            # Inventory deducted exactly once
            inv_after = await ProductInventory.get(env["inventory"].id)
            assert inv_after.stock_quantity == 9

            # Second submission with different key is blocked
            with pytest.raises(ImmutableResourceException):
                await appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(customer.id),
                    start_datetime=now_utc,
                    services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                    products=[],
                    payment_type="UPI",
                    payment_status="PAID",
                    paid_amount=1000.0,
                    total_amount=1000.0,
                    booking_source="APPOINTMENT",
                    appointment_id=str(appt.id),
                    idempotency_key="void-rebill-dup-2",
                )
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_standalone_rollback_reverses_partial_inventory_payments_and_preserves_draft() -> None:
    """
    Safety Corrections 3 & 5:
    - Failure inside create_invoice_from_appointment reverses only that attempt's inventory & payments,
      while preserving other successful transactions' stock deductions.
    - Failure after invoice finalization restores a pre-existing DRAFT invoice back to DRAFT,
      reverses stock & new payments, restores appointment SCHEDULED state, and allows clean retry
      with Payment.idempotency_key forwarded.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        ssvc = env["salon_service"]
        sprod = env["salon_product"]

        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc.astimezone(ZoneInfo("Asia/Kolkata"))

        try:
            # Successful baseline bill consuming 1 unit of stock (10 -> 9)
            ok_walkin = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[{"salon_product_id": str(sprod.id), "staff_id": str(stylist.id), "price": 500.0, "quantity": 1}],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1500.0,
                total_amount=1500.0,
                idempotency_key="rollback-baseline-1",
            )
            inv_mid = await ProductInventory.get(env["inventory"].id)
            assert inv_mid.stock_quantity == 9

            # Case A: Fail partway through deduct_sold_product on 2nd product deduction (after Payment & 1st deduction committed)
            appt_a = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Rollback Mid Fail",
                customer_phone="9876500123",
                appointment_date=now_ist.strftime("%Y-%m-%d"),
                appointment_time="17:00",
                type="Appointment",
                start_datetime=now_utc,
                end_datetime=now_utc + timedelta(minutes=30),
                status="SCHEDULED",
                payment_status="PENDING",
            )
            await appt_a.insert()

            real_deduct = appt_svc.billing_service.inventory_service.deduct_sold_product
            call_count = {"n": 0}

            async def _fail_second_deduct(*args: Any, **kwargs: Any) -> Any:
                call_count["n"] += 1
                if call_count["n"] >= 2:
                    raise RuntimeError("Simulated mid-inventory crash")
                return await real_deduct(*args, **kwargs)

            with patch.object(
                appt_svc.billing_service.inventory_service,
                "deduct_sold_product",
                side_effect=_fail_second_deduct,
            ):
                with pytest.raises(RuntimeError, match="Simulated mid-inventory crash"):
                    await appt_svc.create_frontdesk_appointment(
                        salon_id=tid,
                        customer_id=str(customer.id),
                        start_datetime=now_utc,
                        services=[],
                        products=[
                            {"salon_product_id": str(sprod.id), "staff_id": str(stylist.id), "price": 500.0, "quantity": 2},
                            {"salon_product_id": str(sprod.id), "staff_id": str(stylist.id), "price": 500.0, "quantity": 1},
                        ],
                        payment_type="CASH",
                        payment_status="PAID",
                        paid_amount=1500.0,
                        total_amount=1500.0,
                        booking_source="APPOINTMENT",
                        appointment_id=str(appt_a.id),
                        idempotency_key="rollback-mid-fail-1",
                    )

            # Appointment restored, failed invoice/payment/bill cleaned up, stock back at 9 (not 7 and baseline intact)
            appt_a_after = await Appointment.get(appt_a.id)
            assert appt_a_after.status == "SCHEDULED"
            assert appt_a_after.payment_status == "PENDING"
            assert await Invoice.find({"appointment_id": str(appt_a.id), "is_deleted": False}).count() == 0
            assert await Bill.find({"appointment_id": str(appt_a.id), "is_deleted": False}).count() == 0
            assert await Payment.find({"salon_id": tid, "is_deleted": False}).count() == 1  # only baseline walkin
            inv_after_a = await ProductInventory.get(env["inventory"].id)
            assert inv_after_a.stock_quantity == 9

            # Case B: Pre-existing DRAFT invoice; fail AFTER create_invoice_from_appointment returns (complete_idempotency_lock raises)
            appt_b = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Draft Rollback Client",
                customer_phone="9876500123",
                appointment_date=now_ist.strftime("%Y-%m-%d"),
                appointment_time="17:30",
                type="Appointment",
                start_datetime=now_utc,
                end_datetime=now_utc + timedelta(minutes=30),
                status="SCHEDULED",
                payment_status="PENDING",
            )
            await appt_b.insert()

            draft_inv = Invoice(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                appointment_id=str(appt_b.id),
                invoice_number="INV-DRAFT-RB-1",
                status="DRAFT",
                payment_status="PENDING",
                total_amount=500.0,
                paid_amount=0.0,
                remaining_amount=500.0,
                finalized_at=None,
            )
            await draft_inv.insert()

            with patch(
                "app.services.appointment.complete_idempotency_lock",
                new=AsyncMock(side_effect=RuntimeError("Simulated lock commit failure")),
            ):
                with pytest.raises(RuntimeError, match="Simulated lock commit failure"):
                    await appt_svc.create_frontdesk_appointment(
                        salon_id=tid,
                        customer_id=str(customer.id),
                        start_datetime=now_utc,
                        services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                        products=[{"salon_product_id": str(sprod.id), "staff_id": str(stylist.id), "price": 500.0, "quantity": 2}],
                        payment_type="UPI",
                        payment_status="PAID",
                        paid_amount=2000.0,
                        total_amount=2000.0,
                        booking_source="APPOINTMENT",
                        appointment_id=str(appt_b.id),
                        idempotency_key="rollback-draft-fail-1",
                    )

            # Pre-existing DRAFT invoice preserved in DRAFT status; stock still 9; no active new Payment rows
            draft_reloaded = await Invoice.get(draft_inv.id)
            assert draft_reloaded.status == "DRAFT"
            assert draft_reloaded.finalized_at is None
            assert draft_reloaded.paid_amount == pytest.approx(0.0)
            assert await Payment.find({"invoice_id": str(draft_inv.id), "is_deleted": False}).count() == 0
            appt_b_after = await Appointment.get(appt_b.id)
            assert appt_b_after.status == "SCHEDULED"
            assert (await ProductInventory.get(env["inventory"].id)).stock_quantity == 9

            # Retrying succeeds cleanly, deducts stock once (9 -> 7), and forwards idempotency_key to Payment
            retried = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(customer.id),
                start_datetime=now_utc,
                services=[{"salon_service_id": str(ssvc.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[{"salon_product_id": str(sprod.id), "staff_id": str(stylist.id), "price": 500.0, "quantity": 2}],
                payment_type="UPI",
                payment_status="PAID",
                paid_amount=2000.0,
                total_amount=2000.0,
                booking_source="APPOINTMENT",
                appointment_id=str(appt_b.id),
                idempotency_key="rollback-draft-retry-ok",
            )
            assert retried.status == "COMPLETED"
            assert (await ProductInventory.get(env["inventory"].id)).stock_quantity == 7
            pmts_b = await Payment.find({"invoice_id": str(draft_inv.id), "is_deleted": False}).to_list()
            assert len(pmts_b) == 1
            assert pmts_b[0].idempotency_key == "rollback-draft-retry-ok:1"
            assert pmts_b[0].amount == pytest.approx(2000.0)

            # Baseline walkin still untouched
            assert (await Appointment.get(ok_walkin.id)).status == "COMPLETED"
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_appointments_list_excludes_draft_voided_and_sorts_mixed_naive_aware_datetimes() -> None:
    """
    Safety Correction 4:
    - DRAFT invoices created in the current month for a next-month appointment are excluded.
    - VOIDED invoices in the current month are excluded.
    - FINALIZED invoices in the current month for a prior-month scheduled appointment are included once.
    - Mixed naive and timezone-aware datetimes sort cleanly without TypeError.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]

        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc.astimezone(ZoneInfo("Asia/Kolkata"))
        cur_month, cur_year = now_ist.month, now_ist.year

        prev_month_aware = datetime(cur_year, cur_month, 1, tzinfo=timezone.utc) - timedelta(days=5)
        next_month_aware = (
            datetime(cur_year + 1, 1, 5, tzinfo=timezone.utc)
            if cur_month == 12
            else datetime(cur_year, cur_month + 1, 5, tzinfo=timezone.utc)
        )
        cur_month_naive = now_utc.replace(tzinfo=None)

        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))

        try:
            # 1) Current-month completed appointment with naive start_datetime
            appt_cur_naive = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Naive Cur Client",
                customer_phone="9876500123",
                appointment_date=now_ist.strftime("%Y-%m-%d"),
                appointment_time="10:00",
                type="Appointment",
                start_datetime=cur_month_naive,
                end_datetime=cur_month_naive + timedelta(minutes=30),
                services=[ServiceSnapshot(service_id=str(env["service"].id), name="Haircut", price=1000.0, duration_minutes=30, tax_rate=0.0, staff_id=str(stylist.id), staff_name="Stylist")],
                status="COMPLETED",
                payment_status="PAID",
                paid_amount=1000.0,
                total_price=1000.0,
            )
            await appt_cur_naive.insert()

            # 2) Cross-month COMPLETED appointment (prev month scheduled, finalized THIS month)
            appt_final_cross = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Cross Final Client",
                customer_phone="9876500123",
                appointment_date=prev_month_aware.strftime("%Y-%m-%d"),
                appointment_time="11:00",
                type="Appointment",
                start_datetime=prev_month_aware,
                end_datetime=prev_month_aware + timedelta(minutes=30),
                services=[ServiceSnapshot(service_id=str(env["service"].id), name="Haircut", price=1000.0, duration_minutes=30, tax_rate=0.0, staff_id=str(stylist.id), staff_name="Stylist")],
                status="COMPLETED",
                payment_status="PAID",
                paid_amount=1000.0,
                total_price=1000.0,
            )
            await appt_final_cross.insert()
            await Invoice(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                appointment_id=str(appt_final_cross.id),
                invoice_number="INV-WIN-FINAL-1",
                status="FINALIZED",
                payment_status="PAID",
                total_amount=1000.0,
                paid_amount=1000.0,
                finalized_at=now_utc,
            ).insert()

            # 3) Next-month SCHEDULED appointment with a DRAFT invoice created THIS month -> MUST be excluded
            appt_draft_future = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Future Draft Client",
                customer_phone="9876500123",
                appointment_date=next_month_aware.strftime("%Y-%m-%d"),
                appointment_time="12:00",
                type="Appointment",
                start_datetime=next_month_aware,
                end_datetime=next_month_aware + timedelta(minutes=30),
                status="SCHEDULED",
                payment_status="PENDING",
            )
            await appt_draft_future.insert()
            await Invoice(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                appointment_id=str(appt_draft_future.id),
                invoice_number="INV-WIN-DRAFT-1",
                status="DRAFT",
                payment_status="PENDING",
                total_amount=1000.0,
                finalized_at=None,
            ).insert()

            # 4) Prior-month COMPLETED appointment with ONLY a VOIDED invoice created THIS month -> MUST be excluded
            appt_void_prev = Appointment(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                customer_name="Prev Void Client",
                customer_phone="9876500123",
                appointment_date=prev_month_aware.strftime("%Y-%m-%d"),
                appointment_time="13:00",
                type="Appointment",
                start_datetime=prev_month_aware,
                end_datetime=prev_month_aware + timedelta(minutes=30),
                status="COMPLETED",
                payment_status="PENDING",
            )
            await appt_void_prev.insert()
            await Invoice(
                tenant_id=tid,
                salon_id=tid,
                customer_id=str(customer.id),
                appointment_id=str(appt_void_prev.id),
                invoice_number="INV-WIN-VOID-1",
                status="VOIDED",
                payment_status="PENDING",
                total_amount=1000.0,
                finalized_at=now_utc,
            ).insert()

            with patch(
                "app.api.v1.endpoints.appointments.whatsapp_service.latest_statuses_for_appointments",
                new=AsyncMock(return_value={}),
            ):
                res_all = await _call_list_appointments(
                    salon_id=tid,
                    status_filter=None,
                    month=cur_month,
                    year=cur_year,
                    sort_by="start_datetime",
                    sort_order="desc",
                    current_user=owner,
                )

            returned_ids = [row["id"] for row in res_all["data"]["items"]]
            assert str(appt_cur_naive.id) in returned_ids
            assert str(appt_final_cross.id) in returned_ids
            assert str(appt_draft_future.id) not in returned_ids
            assert str(appt_void_prev.id) not in returned_ids
            assert len(returned_ids) == len(set(returned_ids))  # no duplicates
            # Verify sorted descending with mixed naive/aware datetimes: current-month naive precedes prev-month aware
            assert returned_ids.index(str(appt_cur_naive.id)) < returned_ids.index(str(appt_final_cross.id))
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())
