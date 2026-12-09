"""
Regression and workflow tests for Appointments -> Upcoming Bookings -> Open in Billing.

Covers:
1. Appointment detail & today register enrichment (customer membership, services, prices, staff_user_id, salon_service_id)
2. Multi-service appointments with different assigned staff
3. Supported active appointment statuses (SCHEDULED, BOOKED, CONFIRMED, CHECKED_IN, IN_PROGRESS)
4. Duplicate billing / cancelled appointment guards in create_frontdesk_appointment
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from beanie import PydanticObjectId

from app.api.v1.endpoints.appointments import (
    _appointment_response,
    get_today_appointments,
)
from app.auth.rbac_config import ROLE_SALON_MANAGER
from app.core.exceptions import ImmutableResourceException
from app.models.appointment import Appointment, ProductSnapshot, ServiceSnapshot
from app.models.customer import Customer
from app.models.salon_service import SalonService
from app.models.staff import Staff
from app.models.user import User
from app.services.appointment import AppointmentService


def _make_mock_customer(
    cust_id: str,
    first_name: str = "Priya",
    last_name: str = "Sharma",
    phone: str = "+919876543210",
    is_member: bool = True,
):
    cust = MagicMock(spec=Customer)
    cust.id = PydanticObjectId(cust_id)
    cust.first_name = first_name
    cust.last_name = last_name
    cust.full_name = f"{first_name} {last_name}".strip()
    cust.phone = phone
    cust.email = "priya@example.com"
    cust.gender = "FEMALE"
    cust.is_member = is_member
    return cust


def _make_mock_user(user_id: str, first_name: str, last_name: str):
    user = MagicMock(spec=User)
    user.id = PydanticObjectId(user_id)
    user.first_name = first_name
    user.last_name = last_name
    user.email = f"{first_name.lower()}@salon.com"
    return user


@pytest.mark.asyncio
async def test_appointment_response_enriches_member_services_and_distinct_staff():
    cust_id = "507f1f77bcf86cd799439011"
    salon_id = "507f1f77bcf86cd799439012"
    staff_doc_id = "507f1f77bcf86cd799439013"
    user_1_id = "507f1f77bcf86cd799439014"
    user_2_id = "507f1f77bcf86cd799439015"
    master_svc_1 = "507f1f77bcf86cd799439016"
    master_svc_2 = "507f1f77bcf86cd799439017"
    salon_svc_1 = "507f1f77bcf86cd799439018"
    salon_svc_2 = "507f1f77bcf86cd799439019"

    now = datetime(2026, 12, 3, 10, 30, 0, tzinfo=timezone.utc)
    appt = MagicMock(spec=Appointment)
    appt.id = PydanticObjectId("507f1f77bcf86cd799439020")
    appt.salon_id = salon_id
    appt.customer_id = cust_id
    appt.staff_id = staff_doc_id
    appt.customer_name = "Stale Snapshot Name"
    appt.customer_phone = "0000000000"
    appt.appointment_date = "2026-12-03"
    appt.appointment_time = "16:00"
    appt.start_datetime = now
    appt.end_datetime = now + timedelta(hours=1)
    appt.total_price = 1100.0
    appt.status = "CONFIRMED"
    appt.notes = "Prefers warm water"
    appt.booking_source = "RECEPTIONIST"
    appt.payment_type = None
    appt.payment_status = "PENDING"
    appt.paid_amount = 0.0
    svc_1 = MagicMock(
        spec=ServiceSnapshot,
        service_id=master_svc_1,
        price=400.0,
        duration_minutes=30,
        tax_rate=18.0,
        pricing_type="MEMBER",
        staff_id=staff_doc_id,
        staff_name=None,
    )
    svc_1.name = "Haircut"
    svc_2 = MagicMock(
        spec=ServiceSnapshot,
        service_id=master_svc_2,
        price=700.0,
        duration_minutes=45,
        tax_rate=18.0,
        pricing_type="NORMAL",
        staff_id=user_2_id,
        staff_name="Bob Stylist",
    )
    svc_2.name = "Hair Spa"
    appt.services = [svc_1, svc_2]
    appt.products = []

    customer = _make_mock_customer(cust_id, is_member=True)
    user_1 = _make_mock_user(user_1_id, "Alice", "Stylist")
    user_2 = _make_mock_user(user_2_id, "Bob", "Stylist")

    staff_doc = MagicMock(spec=Staff)
    staff_doc.id = PydanticObjectId(staff_doc_id)
    staff_doc.user_id = user_1_id

    ss_1 = MagicMock(spec=SalonService)
    ss_1.id = PydanticObjectId(salon_svc_1)
    ss_1.salon_id = salon_id
    ss_1.service_id = master_svc_1

    ss_2 = MagicMock(spec=SalonService)
    ss_2.id = PydanticObjectId(salon_svc_2)
    ss_2.salon_id = salon_id
    ss_2.service_id = master_svc_2

    async def fake_user_find_list(query):
        ids = {str(x) for x in query.get("_id", {}).get("$in", [])}
        res = []
        if user_1_id in ids:
            res.append(user_1)
        if user_2_id in ids:
            res.append(user_2)
        return res

    with patch("app.api.v1.endpoints.appointments.Customer.find_one", new=AsyncMock(return_value=customer)), \
         patch("app.api.v1.endpoints.appointments.User.find") as mock_user_find, \
         patch("app.api.v1.endpoints.appointments.Staff.find") as mock_staff_find, \
         patch("app.api.v1.endpoints.appointments.SalonService.find") as mock_ss_find, \
         patch("app.api.v1.endpoints.appointments.whatsapp_service.latest_status_for_appointment", new=AsyncMock(return_value="pending")):

        mock_user_find.return_value.to_list = AsyncMock(
            side_effect=lambda: [user_2] if mock_user_find.call_count == 1 else [user_1]
        )
        mock_staff_find.return_value.to_list = AsyncMock(return_value=[staff_doc])
        mock_ss_find.return_value.to_list = AsyncMock(return_value=[ss_1, ss_2])

        data = await _appointment_response(appt)

    assert data["id"] == str(appt.id)
    assert data["customer_id"] == cust_id
    assert data["customer_name"] == "Priya Sharma"
    assert data["customer_phone"] == "+919876543210"
    assert data["customer_is_member"] is True
    assert data["staff_user_id"] == user_1_id
    assert data["staff_name"] == "Alice Stylist"
    assert len(data["services"]) == 2
    assert data["services"][0]["salon_service_id"] == salon_svc_1
    assert data["services"][0]["staff_user_id"] == user_1_id
    assert data["services"][0]["staff_name"] == "Alice Stylist"
    assert data["services"][0]["price"] == 400.0
    assert data["services"][1]["salon_service_id"] == salon_svc_2
    assert data["services"][1]["staff_user_id"] == user_2_id
    assert data["services"][1]["staff_name"] == "Bob Stylist"
    assert data["services"][1]["price"] == 700.0


@pytest.mark.asyncio
async def test_get_today_appointments_enriches_upcoming_statuses_and_services():
    salon_id = "507f1f77bcf86cd799439012"
    cust_id = "507f1f77bcf86cd799439011"
    user_1_id = "507f1f77bcf86cd799439014"
    master_svc_1 = "507f1f77bcf86cd799439016"
    salon_svc_1 = "507f1f77bcf86cd799439018"

    now = datetime(2026, 12, 3, 10, 0, 0, tzinfo=timezone.utc)
    booked_appt = MagicMock(spec=Appointment)
    booked_appt.id = PydanticObjectId("507f1f77bcf86cd799439021")
    booked_appt.salon_id = salon_id
    booked_appt.customer_id = cust_id
    booked_appt.staff_id = user_1_id
    booked_appt.customer_name = None  # Like create_appointment()
    booked_appt.customer_phone = None
    booked_appt.appointment_date = "2026-12-03"
    booked_appt.appointment_time = "15:30"
    booked_appt.type = "Appointment"
    booked_appt.status = "CHECKED_IN"
    booked_appt.start_datetime = now
    booked_appt.end_datetime = now + timedelta(minutes=30)
    booked_appt.total_price = 500.0
    booked_appt.notes = "Checked in"
    booked_appt.booking_source = "RECEPTIONIST"
    booked_appt.payment_type = None
    booked_appt.payment_status = "PENDING"
    booked_appt.paid_amount = 0.0
    booked_svc = MagicMock(
        spec=ServiceSnapshot,
        service_id=master_svc_1,
        price=500.0,
        duration_minutes=30,
        tax_rate=0.0,
        pricing_type="NORMAL",
        staff_id=user_1_id,
        staff_name="Alice Stylist",
    )
    booked_svc.name = "Haircut"
    booked_appt.services = [booked_svc]
    booked_appt.products = []

    completed_appt = MagicMock(spec=Appointment)
    completed_appt.id = PydanticObjectId("507f1f77bcf86cd799439022")
    completed_appt.type = "Appointment"
    completed_appt.status = "COMPLETED"
    completed_appt.start_datetime = now

    customer = _make_mock_customer(cust_id, is_member=True)
    user_1 = _make_mock_user(user_1_id, "Alice", "Stylist")
    ss_1 = MagicMock(spec=SalonService)
    ss_1.id = PydanticObjectId(salon_svc_1)
    ss_1.salon_id = salon_id
    ss_1.service_id = master_svc_1

    actor = MagicMock(role=ROLE_SALON_MANAGER, tenant_id="tenant-1")

    with patch("app.api.v1.endpoints.appointments.Appointment.find") as mock_appt_find, \
         patch("app.api.v1.endpoints.appointments.Customer.find") as mock_cust_find, \
         patch("app.api.v1.endpoints.appointments.User.find") as mock_user_find, \
         patch("app.api.v1.endpoints.appointments.SalonService.find") as mock_ss_find:

        mock_appt_find.return_value.sort.return_value.to_list = AsyncMock(
            return_value=[booked_appt, completed_appt]
        )
        mock_cust_find.return_value.to_list = AsyncMock(return_value=[customer])
        mock_user_find.return_value.to_list = AsyncMock(return_value=[user_1])
        mock_ss_find.return_value.to_list = AsyncMock(return_value=[ss_1])

        res = await get_today_appointments(
            salon_id=salon_id,
            search=None,
            date="2026-12-03",
            current_user=actor,
        )

    import json
    body = json.loads(res.body.decode())
    assert body["success"] is True
    items = body["data"]["items"]
    assert len(items) == 1
    assert items[0]["id"] == str(booked_appt.id)
    assert items[0]["customer_name"] == "Priya Sharma"
    assert items[0]["customer_phone"] == "+919876543210"
    assert items[0]["customer_is_member"] is True
    assert items[0]["staff_user_id"] == user_1_id
    assert len(items[0]["services"]) == 1
    assert items[0]["services"][0]["salon_service_id"] == salon_svc_1


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_status", ["COMPLETED", "BILLED", "CANCELLED"])
async def test_create_frontdesk_appointment_rejects_already_billed_or_cancelled(blocked_status):
    svc = AppointmentService()
    cust_id = "507f1f77bcf86cd799439011"
    salon_id = "507f1f77bcf86cd799439012"
    staff_id = "507f1f77bcf86cd799439014"
    ss_id = "507f1f77bcf86cd799439018"
    master_svc_id = "507f1f77bcf86cd799439016"
    appt_id = "507f1f77bcf86cd799439099"

    customer = _make_mock_customer(cust_id, is_member=False)
    salon_svc = MagicMock(spec=SalonService)
    salon_svc.id = PydanticObjectId(ss_id)
    salon_svc.service_id = master_svc_id
    salon_svc.price = 300.0
    salon_svc.member_price = None

    master_svc = MagicMock()
    master_svc.id = PydanticObjectId(master_svc_id)
    master_svc.name = "Haircut"
    master_svc.price = 300.0
    master_svc.duration_minutes = 30
    master_svc.tax_rate = 0.0

    staff_user = _make_mock_user(staff_id, "Alice", "Stylist")

    existing_appt = MagicMock(spec=Appointment)
    existing_appt.id = PydanticObjectId(appt_id)
    existing_appt.salon_id = salon_id
    existing_appt.tenant_id = None
    existing_appt.status = blocked_status

    with patch("app.services.appointment.Customer.find_one", new=AsyncMock(return_value=customer)), \
         patch("app.services.appointment.SalonService.find_one", new=AsyncMock(return_value=salon_svc)), \
         patch("app.services.appointment.Service.find_one", new=AsyncMock(return_value=master_svc)), \
         patch("app.services.appointment.User.find_one", new=AsyncMock(return_value=staff_user)), \
         patch.object(svc.appointment_repo, "get", new=AsyncMock(return_value=existing_appt)):

        with pytest.raises(ImmutableResourceException):
            await svc.create_frontdesk_appointment(
                salon_id=salon_id,
                customer_id=cust_id,
                start_datetime=datetime(2026, 12, 3, 10, 0, 0, tzinfo=timezone.utc),
                services=[{"salon_service_id": ss_id, "staff_id": staff_id, "price": 300.0}],
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=None,
                total_amount=300.0,
                booking_source="APPOINTMENT",
                appointment_id=appt_id,
            )
