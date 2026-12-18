"""
Comprehensive verification suite for Application-Wide IST Standardization
and Billing Creation Timestamp fixes.
"""

from __future__ import annotations

import inspect
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from beanie import PydanticObjectId, init_beanie
from bson import ObjectId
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

from app.api.v1.endpoints.appointments import (
    create_client as create_appointment_client,
    list_appointments,
)
from app.api.v1.endpoints.billing import _invoice_to_dict, get_bill_detail
from app.api.v1.endpoints.customer_analytics import _month_bounds
from app.api.v1.endpoints.customers import (
    CustomerMembershipRenew,
    CustomerUpdate,
    _membership_record_dict,
    renew_customer_membership,
    update_customer,
)
from app.core import tenant_context
import app.db.connection as db_connection
from app.db.connection import BEANIE_MODELS
from app.models.appointment import Appointment, ServiceSnapshot
from app.models.bill import Bill
from app.models.billing import Invoice
from app.models.customer import Customer
from app.models.customer_membership import CustomerMembership
from app.models.inventory import InventoryTransaction
from app.models.salon import Salon
from app.models.service import Service
from app.models.salon_service import SalonService
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.appointment import CustomerQuickCreate
from app.services.appointment import AppointmentService
from app.services.billing import BillingService
from app.services.customer_membership import get_effective_membership_status
from app.services.dashboard_service import DashboardService
from app.services.inventory import InventoryService
from app.utils.timezone import (
    KOLKATA_TZ,
    format_ist_date,
    format_ist_datetime,
    format_ist_time,
    ist_day_bounds_utc,
    ist_day_range_utc,
    ist_month_bounds_utc,
    make_aware,
    now_utc,
    optional_to_utc_iso,
    parse_ist_date_bound,
    resolve_business_tz,
)


def _init_mock_db():
    client = AsyncMongoMockClient()
    return client, client["test_mychair_ist"]


def test_centralized_timezone_helpers_and_midnight_boundaries():
    assert resolve_business_tz(None) == KOLKATA_TZ
    assert resolve_business_tz("UTC") == KOLKATA_TZ
    assert resolve_business_tz("Asia/Kolkata") == KOLKATA_TZ

    # 2026-12-16T10:30:00Z == 16-12-2026 04:00 PM IST
    utc_dt = datetime(2026, 12, 16, 10, 30, 0, tzinfo=timezone.utc)
    naive_utc_dt = datetime(2026, 12, 16, 10, 30, 0)
    assert format_ist_date(utc_dt) == "16-12-2026"
    assert format_ist_time(utc_dt) == "04:00 PM"
    assert format_ist_datetime(utc_dt) == "16-12-2026 04:00 PM"
    assert format_ist_datetime(naive_utc_dt) == "16-12-2026 04:00 PM"

    # Aware ISO-8601 output preserved even for naive Mongo UTC values
    assert optional_to_utc_iso(naive_utc_dt) == "2026-12-16T10:30:00+00:00"
    assert optional_to_utc_iso(None) is None

    # Midnight IST day boundary check: 2026-12-16 IST = [2026-12-15 18:30 UTC, 2026-12-16 18:30 UTC)
    day_start, day_end = ist_day_bounds_utc("2026-12-16")
    assert day_start == datetime(2026, 12, 15, 18, 30, 0, tzinfo=timezone.utc)
    assert day_end == datetime(2026, 12, 16, 18, 30, 0, tzinfo=timezone.utc)

    just_before_midnight_ist = datetime(2026, 12, 16, 18, 29, 0, tzinfo=timezone.utc)  # 23:59 IST Dec 16
    just_after_midnight_ist = datetime(2026, 12, 16, 18, 31, 0, tzinfo=timezone.utc)   # 00:01 IST Dec 17
    assert day_start <= just_before_midnight_ist < day_end
    assert not (day_start <= just_after_midnight_ist < day_end)

    start_range, end_range = ist_day_range_utc("2026-12-16")
    assert start_range == day_start
    assert end_range == datetime(2026, 12, 16, 18, 29, 59, 999999, tzinfo=timezone.utc)

    assert parse_ist_date_bound("2026-12-16", end_of_day=False) == day_start
    assert parse_ist_date_bound("2026-12-16", end_of_day=True) == end_range

    m_start, m_end = ist_month_bounds_utc(2026, 12)
    assert m_start == datetime(2026, 11, 30, 18, 30, 0, tzinfo=timezone.utc)
    assert m_end == datetime(2026, 12, 31, 18, 30, 0, tzinfo=timezone.utc)


def test_dashboard_and_customer_analytics_use_ist():
    # 18:45 UTC on Dec 16 is 00:15 AM IST on Dec 17
    dt_utc = datetime(2026, 12, 16, 18, 45, 0, tzinfo=timezone.utc)
    assert DashboardService._format_time(dt_utc) == "12:15 AM"

    # 10:30 naive UTC is 04:00 PM IST
    dt_naive = datetime(2026, 12, 16, 10, 30, 0)
    assert DashboardService._format_time(dt_naive) == "04:00 PM"

    # _month_bounds anchors to Asia/Kolkata midnight, not UTC midnight
    m_start, m_end = _month_bounds(datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc), 0)
    assert m_start == datetime(2026, 11, 30, 18, 30, 0, tzinfo=timezone.utc)
    assert m_end == datetime(2026, 12, 31, 18, 30, 0, tzinfo=timezone.utc)


def test_motor_connection_enforces_tz_aware_true():
    src = inspect.getsource(db_connection)
    assert "tz_aware=True" in src


@pytest.mark.asyncio
async def test_billing_creation_timestamp_consistency_and_separation_from_appointment_time():
    _, db = _init_mock_db()
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    salon_id = str(ObjectId())
    tenant_context.set_tenant_id(salon_id)

    try:
        salon = Salon(
            id=ObjectId(salon_id),
            tenant_id=salon_id,
            name="IST Glow Salon",
            phone="9999999999",
            timezone="Asia/Kolkata",
        )
        await salon.insert()
        await Tenant(
            id=ObjectId(salon_id),
            name="IST Glow Salon",
            slug="ist-glow-salon",
            owner_email="owner@example.com",
            timezone="Asia/Kolkata",
            currency="INR",
        ).insert()

        owner = User(
            tenant_id=salon_id,
            salon_id=salon_id,
            branch_id=salon_id,
            first_name="Owner",
            last_name="One",
            email="owner@example.com",
            hashed_password="x",
            role="salon_owner",
            is_active=True,
        )
        await owner.insert()

        staff = User(
            tenant_id=salon_id,
            salon_id=salon_id,
            branch_id=salon_id,
            first_name="Stylist",
            last_name="A",
            email="stylist@example.com",
            hashed_password="x",
            role="employee",
            is_active=True,
        )
        await staff.insert()

        customer = Customer(
            tenant_id=salon_id,
            salon_id=salon_id,
            first_name="Aarav",
            last_name="Sharma",
            phone="9876543210",
        )
        await customer.insert()

        svc = Service(
            tenant_id=salon_id,
            name="Haircut",
            category="Hair",
            price=500.0,
            duration_minutes=30,
        )
        await svc.insert()
        salon_svc = SalonService(
            tenant_id=salon_id,
            salon_id=salon_id,
            service_id=str(svc.id),
            name="Haircut",
            price=500.0,
            duration_minutes=30,
        )
        await salon_svc.insert()

        # Appointment was scheduled for 3 days ago at 10:00 AM IST (04:30 UTC)
        scheduled_utc = datetime(2026, 12, 10, 4, 30, 0, tzinfo=timezone.utc)
        appt = Appointment(
            tenant_id=salon_id,
            salon_id=salon_id,
            customer_id=str(customer.id),
            customer_name="Aarav Sharma",
            customer_phone="9876543210",
            staff_id=str(staff.id),
            appointment_date="2026-12-10",
            appointment_time="10:00 AM",
            start_datetime=scheduled_utc,
            end_datetime=scheduled_utc + timedelta(minutes=30),
            services=[
                ServiceSnapshot(
                    service_id=str(svc.id),
                    salon_service_id=str(salon_svc.id),
                    name="Haircut",
                    price=500.0,
                    tax_rate=0.0,
                    duration_minutes=30,
                    staff_id=str(staff.id),
                    staff_name="Stylist A",
                )
            ],
            total_price=500.0,
            status="BOOKED",
        )
        await appt.insert()

        before_bill = now_utc() - timedelta(seconds=2)
        billing_service = BillingService()
        invoice = await billing_service.create_invoice_from_appointment(
            appointment_id=str(appt.id),
            salon_id=salon_id,
            salon_name="IST Glow Salon",
            salon_phone="9999999999",
            salon_address="MG Road",
            customer_id=str(customer.id),
            customer_name="Aarav Sharma",
            customer_phone="9876543210",
            services=[
                {
                    "service_id": str(svc.id),
                    "salon_service_id": str(salon_svc.id),
                    "name": "Haircut",
                    "price": 500.0,
                    "tax_rate": 0.0,
                    "discount": 0.0,
                    "staff_id": str(staff.id),
                    "staff_name": "Stylist A",
                }
            ],
            products=[],
            payment_method="CASH",
            payment_status="PAID",
            total_amount=500.0,
            paid_amount=500.0,
        )
        after_bill = now_utc() + timedelta(seconds=2)

        # 1. Invoice creation timestamp is backend current UTC instant, NOT Dec 10 scheduled time
        inv_created_aware = make_aware(invoice.created_at)
        assert before_bill <= inv_created_aware <= after_bill
        assert abs((inv_created_aware - scheduled_utc).total_seconds()) > 3600

        # 2. Reload persisted invoice (simulating page refresh) & serialize with TZ info
        persisted_invoice = await Invoice.get(invoice.id)
        assert persisted_invoice is not None
        serialized_bill = _invoice_to_dict(persisted_invoice)
        assert serialized_bill["created_at"] is not None
        parsed_created = datetime.fromisoformat(serialized_bill["created_at"])
        assert parsed_created.tzinfo is not None
        assert abs((parsed_created - inv_created_aware).total_seconds()) < 0.002
        assert serialized_bill["finalized_at"] is not None
        parsed_finalized = datetime.fromisoformat(serialized_bill["finalized_at"])
        assert parsed_finalized.tzinfo is not None

        # 3. Appointment history & /appointments/list expose same billing creation timestamp
        #    while keeping start_datetime untouched
        history_item = await AppointmentService().build_history_response(appt, customer=customer)
        assert history_item["billing_details"]["created_at"] == serialized_bill["created_at"]
        assert history_item["billing_details"]["finalized_at"] == serialized_bill["finalized_at"]

        list_resp = await list_appointments(
            salon_id=salon_id,
            salon_id_camel=None,
            branch_id=None,
            branch_id_camel=None,
            page=1,
            limit=20,
            search=None,
            status_filter=None,
            payment_status=None,
            payment_method=None,
            sort_by="start_datetime",
            sort_order="desc",
            date_from=None,
            date_to=None,
            month=None,
            year=None,
            current_user=owner,
        )
        list_payload = json.loads(list_resp.body)
        assert list_payload.get("success") is True or list_payload.get("status") == "success"
        rows = list_payload["data"]["items"]
        assert len(rows) == 1
        row = rows[0]
        assert row["billing_created_at"] == serialized_bill["created_at"]
        assert row["invoice_created_at"] == serialized_bill["created_at"]
        # Scheduled appointment start_datetime stays Dec 10, distinct from bill creation time
        assert datetime.fromisoformat(row["start_datetime"]) == scheduled_utc

        # 4. get_bill_detail matches serialized_bill created_at and returns TZ-aware payment_date
        detail_resp = await get_bill_detail(bill_id=str(invoice.id), current_user=owner)
        detail_payload = detail_resp if isinstance(detail_resp, dict) else json.loads(detail_resp.body)
        bill_data = detail_payload.get("data") if isinstance(detail_payload, dict) and "data" in detail_payload else detail_payload
        assert bill_data["created_at"] == serialized_bill["created_at"]
        for p in bill_data["payments"]:
            assert datetime.fromisoformat(p["payment_date"]).tzinfo is not None
    finally:
        tenant_context.set_tenant_id(None)


@pytest.mark.asyncio
async def test_inventory_reports_and_trends_use_ist_midnight_boundaries():
    _, db = _init_mock_db()
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    salon_id = str(ObjectId())
    # 2026-12-16 00:15 AM IST == 2026-12-15 18:45:00 UTC
    early_morning_ist_utc = datetime(2026, 12, 15, 18, 45, 0, tzinfo=timezone.utc)
    tx = InventoryTransaction(
        tenant_id=salon_id,
        salon_id=salon_id,
        product_id="prod-1",
        brand_id=None,
        product_name_snapshot="Shampoo",
        type="SALE",
        quantity=3,
        quantity_change=-3,
        created_at=early_morning_ist_utc,
        updated_at=early_morning_ist_utc,
    )
    await tx.insert()
    # BaseTenantDocument.before_insert overwrites created_at with now_utc(), so backfill historical UTC timestamp explicitly
    tx.created_at = early_morning_ist_utc
    await tx.save()

    svc = InventoryService()
    report_dec16 = await svc.reports(salon_id=salon_id, start_date="2026-12-16", end_date="2026-12-16")
    assert len(report_dec16.transactions) == 1

    report_dec15 = await svc.reports(salon_id=salon_id, start_date="2026-12-15", end_date="2026-12-15")
    assert len(report_dec15.transactions) == 0


@pytest.mark.asyncio
async def test_customers_membership_handles_naive_and_aware_utc_datetimes():
    _, db = _init_mock_db()
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    salon_id = str(ObjectId())
    tenant_context.set_tenant_id(salon_id)
    try:
        owner = User(
            tenant_id=salon_id,
            salon_id=salon_id,
            branch_id=salon_id,
            first_name="Owner",
            last_name="One",
            email="owner_mem@example.com",
            hashed_password="x",
            role="salon_owner",
            is_active=True,
        )
        await owner.insert()

        naive_past = (now_utc() - timedelta(days=5)).replace(tzinfo=None)
        aware_future = now_utc() + timedelta(days=30)

        # 1. _membership_record_dict safely evaluates naive past and aware future end dates
        expired_rec = CustomerMembership.model_construct(
            id=ObjectId(),
            customer_id="cust-1",
            membership_type="Gold",
            membership_start_date=naive_past - timedelta(days=30),
            membership_end_date=naive_past,
            duration_number=1,
            duration_unit="Months",
            status="ACTIVE",
            tenant_id=salon_id,
        )
        assert _membership_record_dict(expired_rec)["status"] == "EXPIRED"

        active_rec = CustomerMembership.model_construct(
            id=ObjectId(),
            customer_id="cust-1",
            membership_type="Gold",
            membership_start_date=now_utc() - timedelta(days=1),
            membership_end_date=aware_future,
            duration_number=1,
            duration_unit="Months",
            status="ACTIVE",
            tenant_id=salon_id,
        )
        assert _membership_record_dict(active_rec)["status"] == "ACTIVE"

        # 2. update_customer with pre-existing naive membership_end_date (is_member=True, no duration change)
        naive_future = (now_utc() + timedelta(days=20)).replace(tzinfo=None)
        cust = Customer(
            tenant_id=salon_id,
            salon_id=salon_id,
            first_name="Riya",
            last_name="Verma",
            phone="9876500001",
            is_member=True,
            membership_status="ACTIVE",
            membership_start_date=(now_utc() - timedelta(days=10)).replace(tzinfo=None),
            membership_end_date=naive_future,
        )
        await cust.insert()

        update_resp = await update_customer(
            customer_id=str(cust.id),
            payload=CustomerUpdate(is_member=True),
            current_user=owner,
        )
        update_data = json.loads(update_resp.body)
        assert update_data["data"]["membership_status"] == "ACTIVE"

        # 3. renew_customer_membership expires ACTIVE CustomerMembership rows with naive past dates
        stale_rec = CustomerMembership(
            customer_id=str(cust.id),
            membership_type="Standard Membership",
            membership_start_date=naive_past - timedelta(days=30),
            membership_end_date=naive_past,
            duration_number=1,
            duration_unit="Months",
            status="ACTIVE",
            tenant_id=salon_id,
        )
        await stale_rec.insert()

        cust.membership_end_date = naive_past
        await cust.save()

        await renew_customer_membership(
            customer_id=str(cust.id),
            payload=CustomerMembershipRenew(duration_number=1, duration_unit="Months"),
            current_user=owner,
        )
        reloaded_stale = await CustomerMembership.get(stale_rec.id)
        assert reloaded_stale is not None
        assert reloaded_stale.status == "EXPIRED"
    finally:
        tenant_context.set_tenant_id(None)


@pytest.mark.asyncio
async def test_create_appointment_client_membership_expiry_uses_ist_day_end_utc():
    _, db = _init_mock_db()
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    salon_id = str(ObjectId())
    tenant_context.set_tenant_id(salon_id)
    try:
        owner = User(
            tenant_id=salon_id,
            salon_id=salon_id,
            branch_id=salon_id,
            first_name="Owner",
            last_name="Appt",
            email="owner_appt@example.com",
            hashed_password="x",
            role="salon_owner",
            is_active=True,
        )
        await owner.insert()

        # Future IST calendar date: end of 2027-01-15 IST == 2027-01-15T18:29:59.999999+00:00
        resp_date_only = await create_appointment_client(
            payload=CustomerQuickCreate(
                name="Karan Mehta",
                phone="9876511111",
                is_member=True,
                membership_duration_number=1,
                membership_duration_unit="Months",
                membership_end_date="2027-01-15",
            ),
            current_user=owner,
        )
        payload_1 = json.loads(resp_date_only.body)
        cust_1 = await Customer.get(PydanticObjectId(payload_1["data"]["id"]))
        assert cust_1 is not None and cust_1.membership_end_date is not None
        assert make_aware(cust_1.membership_end_date) == datetime(
            2027, 1, 15, 18, 29, 59, 999000, tzinfo=timezone.utc
        ) or abs(
            (
                make_aware(cust_1.membership_end_date)
                - datetime(2027, 1, 15, 18, 29, 59, 999999, tzinfo=timezone.utc)
            ).total_seconds()
        ) < 0.002
        # Verify boundary behavior at 23:55 IST (18:25 UTC) vs 00:05 IST next day (18:35 UTC)
        assert (
            get_effective_membership_status(
                cust_1, current_time=datetime(2027, 1, 15, 18, 25, 0, tzinfo=timezone.utc)
            )
            == "ACTIVE"
        )
        assert (
            get_effective_membership_status(
                cust_1, current_time=datetime(2027, 1, 15, 18, 35, 0, tzinfo=timezone.utc)
            )
            == "EXPIRED"
        )

        # Explicit UTC instant 2027-01-15T18:45:00Z is 2027-01-16 00:15 AM IST -> ends end of 2027-01-16 IST
        resp_ist_cross = await create_appointment_client(
            payload=CustomerQuickCreate(
                name="Meera Joshi",
                phone="9876522222",
                is_member=True,
                membership_duration_number=1,
                membership_duration_unit="Months",
                membership_end_date="2027-01-15T18:45:00Z",
            ),
            current_user=owner,
        )
        payload_2 = json.loads(resp_ist_cross.body)
        cust_2 = await Customer.get(PydanticObjectId(payload_2["data"]["id"]))
        assert cust_2 is not None and cust_2.membership_end_date is not None
        assert (
            abs(
                (
                    make_aware(cust_2.membership_end_date)
                    - datetime(2027, 1, 16, 18, 29, 59, 999999, tzinfo=timezone.utc)
                ).total_seconds()
            )
            < 0.002
        )
    finally:
        tenant_context.set_tenant_id(None)


@pytest.mark.asyncio
async def test_list_appointments_sorts_billed_history_by_billing_created_at_preserving_schedule_sort():
    _, db = _init_mock_db()
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    salon_id = str(ObjectId())
    tenant_context.set_tenant_id(salon_id)
    try:
        owner = User(
            tenant_id=salon_id,
            salon_id=salon_id,
            branch_id=salon_id,
            first_name="Owner",
            last_name="Sort",
            email="owner_sort@example.com",
            hashed_password="x",
            role="salon_owner",
            is_active=True,
        )
        await owner.insert()

        staff = User(
            tenant_id=salon_id,
            salon_id=salon_id,
            branch_id=salon_id,
            first_name="Staff",
            last_name="One",
            email="staff_sort@example.com",
            hashed_password="x",
            role="employee",
            is_active=True,
        )
        await staff.insert()

        cust = Customer(
            tenant_id=salon_id,
            salon_id=salon_id,
            first_name="Neha",
            last_name="Kapoor",
            phone="9876533333",
        )
        await cust.insert()

        # Appt A: scheduled earlier (Dec 5), billed LATER (Dec 16)
        appt_a_sched = datetime(2026, 12, 5, 4, 30, 0, tzinfo=timezone.utc)
        appt_a = Appointment(
            tenant_id=salon_id,
            salon_id=salon_id,
            customer_id=str(cust.id),
            customer_name="Neha Kapoor",
            customer_phone="9876533333",
            staff_id=str(staff.id),
            appointment_date="2026-12-05",
            appointment_time="10:00 AM",
            start_datetime=appt_a_sched,
            end_datetime=appt_a_sched + timedelta(minutes=30),
            services=[
                ServiceSnapshot(
                    service_id="svc-1",
                    salon_service_id="ssvc-1",
                    name="Facial",
                    price=1000.0,
                    tax_rate=0.0,
                    duration_minutes=30,
                    staff_id=str(staff.id),
                    staff_name="Staff One",
                )
            ],
            total_price=1000.0,
            status="COMPLETED",
            payment_status="PAID",
            paid_amount=1000.0,
        )
        await appt_a.insert()

        # Appt B: scheduled later (Dec 12), billed EARLIER (Dec 14)
        appt_b_sched = datetime(2026, 12, 12, 4, 30, 0, tzinfo=timezone.utc)
        appt_b = Appointment(
            tenant_id=salon_id,
            salon_id=salon_id,
            customer_id=str(cust.id),
            customer_name="Neha Kapoor",
            customer_phone="9876533333",
            staff_id=str(staff.id),
            appointment_date="2026-12-12",
            appointment_time="10:00 AM",
            start_datetime=appt_b_sched,
            end_datetime=appt_b_sched + timedelta(minutes=30),
            services=[
                ServiceSnapshot(
                    service_id="svc-1",
                    salon_service_id="ssvc-1",
                    name="Haircut",
                    price=500.0,
                    tax_rate=0.0,
                    duration_minutes=30,
                    staff_id=str(staff.id),
                    staff_name="Staff One",
                )
            ],
            total_price=500.0,
            status="COMPLETED",
            payment_status="PAID",
            paid_amount=500.0,
        )
        await appt_b.insert()

        inv_a = Invoice(
            tenant_id=salon_id,
            salon_id=salon_id,
            appointment_id=str(appt_a.id),
            customer_id=str(cust.id),
            customer_name="Neha Kapoor",
            customer_phone="9876533333",
            invoice_number="INV-LATER-BILL",
            status="FINALIZED",
            payment_status="PAID",
            payment_method="CASH",
            subtotal=1000.0,
            total_amount=1000.0,
            paid_amount=1000.0,
            remaining_amount=0.0,
        )
        await inv_a.insert()
        inv_a.created_at = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)
        inv_a.finalized_at = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)
        await inv_a.save()

        inv_b = Invoice(
            tenant_id=salon_id,
            salon_id=salon_id,
            appointment_id=str(appt_b.id),
            customer_id=str(cust.id),
            customer_name="Neha Kapoor",
            customer_phone="9876533333",
            invoice_number="INV-EARLIER-BILL",
            status="FINALIZED",
            payment_status="PAID",
            payment_method="CASH",
            subtotal=500.0,
            total_amount=500.0,
            paid_amount=500.0,
            remaining_amount=0.0,
        )
        await inv_b.insert()
        inv_b.created_at = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)
        inv_b.finalized_at = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)
        await inv_b.save()

        # History & Bills view sorts by billing_created_at desc -> Appt A (billed Dec 16) comes FIRST
        history_resp = await list_appointments(
            salon_id=salon_id,
            salon_id_camel=None,
            branch_id=None,
            branch_id_camel=None,
            page=1,
            limit=20,
            search=None,
            status_filter="Completed",
            payment_status=None,
            payment_method=None,
            sort_by="billing_created_at",
            sort_order="desc",
            date_from=None,
            date_to=None,
            month=12,
            year=2026,
            current_user=owner,
        )
        history_rows = json.loads(history_resp.body)["data"]["items"]
        assert [r["bill_reference"] for r in history_rows] == ["INV-LATER-BILL", "INV-EARLIER-BILL"]

        # Scheduling sort (start_datetime desc) preserves scheduled appointment order -> Appt B (Dec 12) comes FIRST
        sched_resp = await list_appointments(
            salon_id=salon_id,
            salon_id_camel=None,
            branch_id=None,
            branch_id_camel=None,
            page=1,
            limit=20,
            search=None,
            status_filter="Completed",
            payment_status=None,
            payment_method=None,
            sort_by="start_datetime",
            sort_order="desc",
            date_from=None,
            date_to=None,
            month=12,
            year=2026,
            current_user=owner,
        )
        sched_rows = json.loads(sched_resp.body)["data"]["items"]
        assert [r["bill_reference"] for r in sched_rows] == ["INV-EARLIER-BILL", "INV-LATER-BILL"]
    finally:
        tenant_context.set_tenant_id(None)


@pytest.mark.asyncio
async def test_notifications_date_filtering_complete_ist_day_and_month_boundaries():
    _, db = _init_mock_db()
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    from app.models.notification import Notification
    from app.services.notifications import notification_service

    salon_id = str(ObjectId())
    tenant_context.set_tenant_id(salon_id)
    try:
        owner = User(
            tenant_id=salon_id,
            salon_id=salon_id,
            branch_id=salon_id,
            first_name="Notif",
            last_name="Owner",
            email="notif_owner@example.com",
            hashed_password="x",
            role="salon_owner",
            is_active=True,
        )
        await owner.insert()

        async def _seed_notif(title: str, created_at_utc: datetime) -> None:
            doc = Notification(
                tenant_id=salon_id,
                salon_id=salon_id,
                recipient_id=str(owner.id),
                recipient_role="salon_owner",
                title=title,
                body=title,
                notification_type="IN_APP",
                category="SYSTEM",
            )
            await doc.insert()
            doc.created_at = created_at_utc
            await doc.save()

        # Nov 30, 23:59:59 IST == 2026-11-30 18:29:59 UTC
        await _seed_notif("nov-30-end", datetime(2026, 11, 30, 18, 29, 59, tzinfo=timezone.utc))
        # Dec 1, 00:00:00 IST == 2026-11-30 18:30:00 UTC
        await _seed_notif("dec-01-start", datetime(2026, 11, 30, 18, 30, 0, tzinfo=timezone.utc))
        # Dec 18, 00:00:00 IST == 2026-12-17 18:30:00 UTC
        await _seed_notif("dec-18-start", datetime(2026, 12, 17, 18, 30, 0, tzinfo=timezone.utc))
        # Dec 18, 23:59:59 IST == 2026-12-18 18:29:59 UTC
        await _seed_notif("dec-18-end", datetime(2026, 12, 18, 18, 29, 59, tzinfo=timezone.utc))
        # Dec 19, 00:00:00 IST == 2026-12-18 18:30:00 UTC
        await _seed_notif("dec-19-start", datetime(2026, 12, 18, 18, 30, 0, tzinfo=timezone.utc))
        # Dec 31, 23:59:59 IST == 2026-12-31 18:29:59 UTC
        await _seed_notif("dec-31-end", datetime(2026, 12, 31, 18, 29, 59, tzinfo=timezone.utc))
        # Jan 1, 00:00:00 IST == 2026-12-31 18:30:00 UTC
        await _seed_notif("jan-01-start", datetime(2026, 12, 31, 18, 30, 0, tzinfo=timezone.utc))

        # Complete single IST day (date-only strings)
        dec18_res = await notification_service.list_notifications(
            owner,
            page=1,
            limit=50,
            notification_type=None,
            category=None,
            unread_only=False,
            date_from="2026-12-18",
            date_to="2026-12-18",
            salon_id=salon_id,
        )
        assert {item["title"] for item in dec18_res["items"]} == {"dec-18-start", "dec-18-end"}

        # Frontend-converted UTC ISO bounds across month boundary (01 Dec - 31 Dec IST)
        month_res = await notification_service.list_notifications(
            owner,
            page=1,
            limit=50,
            notification_type=None,
            category=None,
            unread_only=False,
            date_from="2026-11-30T18:30:00.000Z",
            date_to="2026-12-31T18:29:59.999Z",
            salon_id=salon_id,
        )
        assert {item["title"] for item in month_res["items"]} == {
            "dec-01-start",
            "dec-18-start",
            "dec-18-end",
            "dec-19-start",
            "dec-31-end",
        }
    finally:
        tenant_context.set_tenant_id(None)


@pytest.mark.asyncio
async def test_scheduled_communication_campaign_stores_utc_and_executes_at_exact_ist_time(monkeypatch):
    _, db = _init_mock_db()
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    from app.schemas.notifications import CampaignCreateRequest
    from app.services import notifications as notif_module
    from app.services.notifications import notification_service

    salon_id = str(ObjectId())
    tenant_context.set_tenant_id(salon_id)
    try:
        owner = User(
            tenant_id=salon_id,
            salon_id=salon_id,
            branch_id=salon_id,
            first_name="Camp",
            last_name="Owner",
            email="camp_owner@example.com",
            hashed_password="x",
            role="salon_owner",
            is_active=True,
        )
        await owner.insert()

        sent_ids: list[str] = []

        async def _fake_send_campaign(_self, _sender, campaign_id: str):
            sent_ids.append(campaign_id)
            return None

        monkeypatch.setattr(notif_module.NotificationService, "send_campaign", _fake_send_campaign)

        # 18 Dec 2026, 3:30 PM IST -> 2026-12-18 10:00:00 UTC
        req_afternoon = CampaignCreateRequest(
            name="Afternoon Promo",
            communication_type="EMAIL",
            audience="ALL_CUSTOMERS",
            subject="Hi",
            body="Save 20%",
            send_now=False,
            scheduled_for="2026-12-18T15:30",
        )
        assert make_aware(req_afternoon.scheduled_for) == datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)

        camp_afternoon = await notification_service.create_campaign(owner, req_afternoon.model_dump())
        assert make_aware(camp_afternoon.scheduled_for) == datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)
        assert camp_afternoon.status == "SCHEDULED"

        # 19 Dec 2026, 12:05 AM IST -> 2026-12-18 18:35:00 UTC (IST midnight crossing)
        camp_midnight = await notification_service.create_campaign(
            owner,
            CampaignCreateRequest(
                name="Midnight Promo",
                communication_type="EMAIL",
                audience="ALL_CUSTOMERS",
                body="Midnight Offer",
                send_now=False,
                scheduled_for="2026-12-19T00:05",
            ).model_dump(),
        )
        assert make_aware(camp_midnight.scheduled_for) == datetime(2026, 12, 18, 18, 35, 0, tzinfo=timezone.utc)

        # Before 3:30 PM IST (09:59:59 UTC): neither runs
        monkeypatch.setattr(notif_module, "now_utc", lambda: datetime(2026, 12, 18, 9, 59, 59, tzinfo=timezone.utc))
        assert await notification_service.send_due_scheduled_campaigns() == 0
        assert sent_ids == []

        # At exact 3:30 PM IST (10:00:00 UTC): only afternoon campaign runs
        monkeypatch.setattr(notif_module, "now_utc", lambda: datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc))
        assert await notification_service.send_due_scheduled_campaigns() == 1
        assert sent_ids == [str(camp_afternoon.id)]
    finally:
        tenant_context.set_tenant_id(None)


@pytest.mark.asyncio
async def test_customer_create_membership_dates_and_status_respect_ist_and_historical_validity():
    _, db = _init_mock_db()
    await init_beanie(database=db, document_models=BEANIE_MODELS)

    from app.api.v1.endpoints.customers import CustomerCreate, create_customer

    salon_id = str(ObjectId())
    tenant_context.set_tenant_id(salon_id)
    try:
        owner = User(
            tenant_id=salon_id,
            salon_id=salon_id,
            branch_id=salon_id,
            first_name="Cust",
            last_name="Owner",
            email="cust_owner@example.com",
            hashed_password="x",
            role="salon_owner",
            is_active=True,
        )
        await owner.insert()

        # 1. Historical start date (expired period) -> EXPIRED status + IST start bound + DOB preserved
        hist_resp = await create_customer(
            payload=CustomerCreate(
                first_name="Old",
                last_name="Member",
                phone="9876599901",
                dob="1995-05-10",
                is_member=True,
                membership_start_date="2024-01-15",
                membership_duration_number=1,
                membership_duration_unit="Years",
            ),
            current_user=owner,
        )
        hist_data = json.loads(hist_resp.body)["data"]
        assert hist_data["dob"].startswith("1995-05-10")
        assert hist_data["membership_status"] == "EXPIRED"
        assert hist_data["is_member"] is False
        assert format_ist_date(datetime.fromisoformat(hist_data["membership_start_date"])) == "15-01-2024"
        assert format_ist_date(datetime.fromisoformat(hist_data["membership_end_date"])) == "14-01-2025"

        hist_rec = await CustomerMembership.find_one({"customer_id": hist_data["id"]})
        assert hist_rec is not None
        assert hist_rec.status == "EXPIRED"

        # 2. Current/active membership starting today in IST -> ACTIVE status + UTC start/end bounds
        today_ist = datetime.now(KOLKATA_TZ).date()
        curr_resp = await create_customer(
            payload=CustomerCreate(
                first_name="Active",
                last_name="Member",
                phone="9876599902",
                is_member=True,
                membership_start_date=today_ist.isoformat(),
                membership_duration_number=1,
                membership_duration_unit="Years",
            ),
            current_user=owner,
        )
        curr_data = json.loads(curr_resp.body)["data"]
        assert curr_data["membership_status"] == "ACTIVE"
        assert curr_data["is_member"] is True
        expected_start, _ = ist_day_range_utc(today_ist, tz=KOLKATA_TZ)
        assert abs((datetime.fromisoformat(curr_data["membership_start_date"]) - expected_start).total_seconds()) < 1
    finally:
        tenant_context.set_tenant_id(None)


def test_api_timestamp_serialization_is_utc_aware_for_priority4_services():
    from types import SimpleNamespace
    from app.api.v1.endpoints.reward_settings import _segment_dict
    from app.models.plan_config import PlanConfig
    from app.models.reward_settings import RewardSegment
    from app.models.subscription import BillingHistoryEntry, Subscription
    from app.services.subscription_service import SubscriptionService

    naive_dt = datetime(2026, 12, 18, 10, 0, 0)

    seg = RewardSegment.model_construct(
        id=ObjectId(), min_bill_amount=500.0, reward_points=10, created_at=naive_dt
    )
    seg_out = _segment_dict(seg)
    assert seg_out["created_at"] == "2026-12-18T10:00:00+00:00"

    sub_svc = SubscriptionService()
    sub = Subscription.model_construct(
        id=ObjectId(),
        tenant_id="t1",
        salon_id="s1",
        plan_name="PRO",
        status="ACTIVE",
        amount=999.0,
        currency="INR",
        start_date=naive_dt,
        end_date=naive_dt + timedelta(days=30),
        total_days=30,
        created_at=naive_dt,
        updated_at=naive_dt,
        billing_history=[BillingHistoryEntry(date=naive_dt, action="CREATED", plan_name="PRO", amount=999.0)],
    )
    sub_out = sub_svc._serialize_subscription(sub, "Salon", "owner@example.com")
    for key in ("start_date", "end_date", "created_at", "updated_at"):
        assert sub_out[key].endswith("+00:00")

