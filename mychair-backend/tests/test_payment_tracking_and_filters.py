"""
End-to-end verification tests for:
1. Canonical payment method breakdown & split payment handling (payment_summary + BillingService)
2. Dashboard Today & Monthly Cash/UPI/Other/Total collection accuracy & IST timezone boundaries
3. Billing -> History filters (both /billing/bills and /appointments/list), pagination, search & reconciliation
4. Cancelled bills/appointments, refunds, failed/reversed payments, and no double-counting
5. Role-based access (Manager & Salon Owner vs Employee & revoked permissions) & multi-salon isolation
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import sys
import types
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

from beanie import init_beanie
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient
import pytest

from app.core import tenant_context
from app.db.connection import BEANIE_MODELS
from app.models.appointment import Appointment, PaymentHistoryEntry, ProductSnapshot, ServiceSnapshot
from app.models.bill import Bill
from app.models.billing import Invoice, InvoiceItem, Payment
from app.models.customer import Customer
from app.models.salon import Salon
from app.models.service import Service
from app.models.tenant import Tenant
from app.models.user_permission import PermissionRecord
from app.services.billing import BillingService
from app.services.permission_service import PermissionService
from app.services.payment_summary import (
    collected_amount_for_filter,
    compute_salon_payment_summary,
    matches_payment_method_filter,
    resolve_payment_breakdown,
)
from tests.conftest import make_user


def _import_dashboard_and_endpoints():
    """
    Import DashboardService and FastAPI endpoints cleanly in CI (Python 3.11+ with Redis),
    and fall back on local Python 3.9 without Redis by stubbing only unrelated gatekeeper
    leaf dependencies (feature_lock / subscription_service) that use runtime PEP 604 or Redis.
    """
    using_stubs = False
    try:
        from app.api.v1.endpoints.appointments import list_appointments
        from app.api.v1.endpoints.billing import get_bill_detail, list_bills
        from app.services.dashboard_service import DashboardService
    except (ModuleNotFoundError, TypeError):
        using_stubs = True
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

        from app.api.v1.endpoints.appointments import list_appointments
        from app.api.v1.endpoints.billing import get_bill_detail, list_bills
        from app.services.dashboard_service import DashboardService

    return DashboardService, list_bills, get_bill_detail, list_appointments, using_stubs


DashboardService, list_bills, get_bill_detail, list_appointments, _USING_LEAF_STUBS = (
    _import_dashboard_and_endpoints()
)


async def _init_mock_db() -> None:
    client = AsyncMongoMockClient()
    db_name = f"mychair_payment_test_{ObjectId()}"
    await init_beanie(database=client[db_name], document_models=BEANIE_MODELS)


def _oid() -> str:
    return str(ObjectId())


def _json(resp: Any) -> Dict[str, Any]:
    if isinstance(resp, dict):
        return resp
    return json.loads(resp.body.decode("utf-8"))


async def _call_list_appointments(
    *,
    salon_id: str,
    current_user: Any,
    status_filter: str = "Completed",
    payment_method: str | None = None,
    payment_status: str | None = None,
    search: str | None = None,
    page: int = 1,
    limit: int = 20,
    month: int | None = None,
    year: int | None = None,
) -> Dict[str, Any]:
    return _json(
        await list_appointments(
            salon_id=salon_id,
            page=page,
            limit=limit,
            search=search,
            status_filter=status_filter,
            payment_status=payment_status,
            payment_method=payment_method,
            sort_by="start_datetime",
            sort_order="desc",
            date_from=None,
            date_to=None,
            month=month,
            year=year,
            current_user=current_user,
        )
    )


def test_single_cash_upi_split_and_refund_via_billing_service() -> None:
    async def _run() -> None:
        await _init_mock_db()
        salon_a = _oid()
        customer_id = _oid()
        await Salon(
            id=ObjectId(salon_a),
            tenant_id=salon_a,
            name="Studio Glow",
            timezone="Asia/Kolkata",
        ).insert()

        billing = BillingService()
        tenant_context.set_tenant_id(salon_a)
        try:
            # 1. Cash-only bill: Rs. 1,500
            inv_cash = await billing.create_invoice_from_appointment(
                appointment_id=_oid(),
                salon_id=salon_a,
                salon_name="Studio Glow",
                salon_phone="9876543210",
                salon_address="MG Road",
                customer_id=customer_id,
                customer_name="Riya",
                customer_phone="9000000011",
                services=[{"service_id": _oid(), "name": "Haircut", "quantity": 1, "price": 1500.0}],
                products=[],
                payment_method="cash",
                payment_status="PAID",
                paid_amount=1500.0,
                total_amount=1500.0,
                send_whatsapp=False,
            )

            # 2. UPI-only bill: Rs. 2,200
            inv_upi = await billing.create_invoice_from_appointment(
                appointment_id=_oid(),
                salon_id=salon_a,
                salon_name="Studio Glow",
                salon_phone="9876543210",
                salon_address="MG Road",
                customer_id=customer_id,
                customer_name="Aarav",
                customer_phone="9000000012",
                services=[{"service_id": _oid(), "name": "Coloring", "quantity": 1, "price": 2200.0}],
                products=[],
                payment_method="upi",
                payment_status="PAID",
                paid_amount=2200.0,
                total_amount=2200.0,
                send_whatsapp=False,
            )

            # 3. Split Cash + UPI bill: Rs. 400 Cash initially + Rs. 600 UPI installment
            inv_split = await billing.create_invoice_from_appointment(
                appointment_id=_oid(),
                salon_id=salon_a,
                salon_name="Studio Glow",
                salon_phone="9876543210",
                salon_address="MG Road",
                customer_id=customer_id,
                customer_name="Neha",
                customer_phone="9000000013",
                services=[{"service_id": _oid(), "name": "Keratin", "quantity": 1, "price": 1000.0}],
                products=[],
                payment_method="CASH",
                payment_status="PARTIALLY_PAID",
                paid_amount=400.0,
                total_amount=1000.0,
                send_whatsapp=False,
            )
            upi_split_payment = await billing.record_payment(
                invoice_id=str(inv_split.id),
                amount=600.0,
                payment_method="upi",
                transaction_reference="UPI-TXN-88",
            )

            # 4. Card bill ("Other" bucket): Rs. 500
            await billing.create_invoice_from_appointment(
                appointment_id=_oid(),
                salon_id=salon_a,
                salon_name="Studio Glow",
                salon_phone="9876543210",
                salon_address="MG Road",
                customer_id=customer_id,
                customer_name="Kabir",
                customer_phone="9000000014",
                services=[],
                products=[{"product_id": _oid(), "name": "Serum", "quantity": 1, "price": 500.0}],
                payment_method="CARD",
                payment_status="PAID",
                paid_amount=500.0,
                total_amount=500.0,
                send_whatsapp=False,
            )

            summary = await compute_salon_payment_summary(salon_a)
            assert summary.currency == "INR"
            assert summary.today.cash == pytest.approx(1900.0)   # 1500 + 400
            assert summary.today.upi == pytest.approx(2800.0)    # 2200 + 600
            assert summary.today.card == pytest.approx(500.0)    # Card 500
            assert summary.today.other == pytest.approx(0.0)
            assert summary.today.total == pytest.approx(5200.0)
            assert summary.today.transaction_count == 5
            assert summary.monthly.cash == summary.today.cash
            assert summary.monthly.upi == summary.today.upi
            assert summary.monthly.card == summary.today.card
            assert summary.monthly.other == summary.today.other
            assert summary.monthly.total == summary.today.total

            # 5. Partial refund of Rs. 200 on split UPI payment (600 -> 400 net)
            await billing.record_refund(
                payment_id=str(upi_split_payment.id),
                amount=200.0,
                reason="Partial adjustment",
            )
            after_partial = await compute_salon_payment_summary(salon_a)
            assert after_partial.today.cash == pytest.approx(1900.0)
            assert after_partial.today.upi == pytest.approx(2600.0)
            assert after_partial.today.total == pytest.approx(5000.0)

            # Verify split breakdown on split invoice reflects remaining net amounts + refund
            split_payments = await Payment.find(
                {"invoice_id": str(inv_split.id), "is_deleted": False}
            ).to_list()
            breakdown = resolve_payment_breakdown(
                split_payments,
                fallback_method=inv_split.payment_method,
                fallback_paid=float(inv_split.paid_amount or 0.0),
                payment_status=inv_split.payment_status,
            )
            assert breakdown["is_split_payment"] is True
            assert breakdown["payment_methods"] == ["CASH", "UPI"]
            assert breakdown["refunded_amount"] == pytest.approx(200.0)
            assert breakdown["net_paid_amount"] == pytest.approx(800.0)
            assert collected_amount_for_filter(breakdown, "CASH") == pytest.approx(400.0)
            assert collected_amount_for_filter(breakdown, "UPI") == pytest.approx(400.0)
            assert matches_payment_method_filter(breakdown, "SPLIT") is True
            assert matches_payment_method_filter(breakdown, "CASH") is True
            assert matches_payment_method_filter(breakdown, "UPI") is True
            assert matches_payment_method_filter(breakdown, "CARD") is False

            # 6. Full refund on Cash invoice (1500 -> 0 net, status=REFUNDED) must not fall back
            cash_payment = await Payment.find_one({"invoice_id": str(inv_cash.id)})
            assert cash_payment is not None
            await billing.record_refund(payment_id=str(cash_payment.id), amount=1500.0, reason="Full refund")
            after_full = await compute_salon_payment_summary(salon_a)
            assert after_full.today.cash == pytest.approx(400.0)
            assert after_full.today.upi == pytest.approx(2600.0)
            assert after_full.today.card == pytest.approx(500.0)
            assert after_full.today.other == pytest.approx(0.0)
            assert after_full.today.total == pytest.approx(3500.0)
            assert after_full.today.transaction_count == 4
            assert inv_upi.id is not None
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_dates_ist_boundaries_cancelled_deleted_failed_legacy_and_isolation() -> None:
    async def _run() -> None:
        await _init_mock_db()
        salon_a = _oid()
        salon_b = _oid()

        # Salon A defaults to UTC in DB doc -> resolver must apply Asia/Kolkata (IST, +05:30).
        await Tenant(id=ObjectId(salon_a), name="Salon A", slug=f"salon-a-{salon_a}", owner_name="Owner A", owner_email="ownera@example.com", timezone="UTC").insert()
        await Salon(id=ObjectId(salon_a), tenant_id=salon_a, name="Salon A", timezone="UTC").insert()
        await Salon(id=ObjectId(salon_b), tenant_id=salon_b, name="Salon B", timezone="Asia/Kolkata").insert()

        # Test moment: 2026-12-03T19:00:00Z == 2026-12-04 00:30:00 IST (early morning Dec 4 IST!)
        now_utc_test = datetime(2026, 12, 3, 19, 0, 0, tzinfo=timezone.utc)

        # (1) Payment at 2026-12-03T18:45:00Z == 2026-12-04 00:15 IST -> TODAY (Dec 4 IST)
        appt_today = Appointment(
            tenant_id=salon_a,
            salon_id=salon_a,
            customer_id=_oid(),
            start_datetime=datetime(2026, 12, 3, 18, 45, tzinfo=timezone.utc),
            end_datetime=datetime(2026, 12, 3, 19, 15, tzinfo=timezone.utc),
            status="COMPLETED",
            payment_type="CASH",
            payment_status="PAID",
            paid_amount=1000.0,
            total_price=1000.0,
        )
        await appt_today.insert()
        inv_today = Invoice(
            tenant_id=salon_a,
            salon_id=salon_a,
            customer_id=appt_today.customer_id,
            appointment_id=str(appt_today.id),
            invoice_number="INV-TODAY",
            status="PAID",
            payment_method="CASH",
            payment_status="PAID",
            total_amount=1000.0,
            paid_amount=1000.0,
            created_at=datetime(2026, 12, 3, 18, 45, tzinfo=timezone.utc),
        )
        await inv_today.insert()
        await inv_today.set({"created_at": datetime(2026, 12, 3, 18, 45, tzinfo=timezone.utc)})
        await Payment(
            tenant_id=salon_a,
            salon_id=salon_a,
            invoice_id=str(inv_today.id),
            amount=1000.0,
            payment_method="CASH",
            status="SUCCESSFUL",
            payment_date=datetime(2026, 12, 3, 18, 45, tzinfo=timezone.utc),
        ).insert()

        # (2) Payment at 2026-12-03T18:15:00Z == 2026-12-03 23:45 IST -> YESTERDAY IST, SAME MONTH (Dec)
        inv_prev_day = Invoice(
            tenant_id=salon_a,
            salon_id=salon_a,
            customer_id=_oid(),
            invoice_number="INV-YESTERDAY",
            status="PAID",
            payment_method="UPI",
            payment_status="PAID",
            total_amount=2500.0,
            paid_amount=2500.0,
            created_at=datetime(2026, 12, 3, 18, 15, tzinfo=timezone.utc),
        )
        await inv_prev_day.insert()
        await inv_prev_day.set({"created_at": datetime(2026, 12, 3, 18, 15, tzinfo=timezone.utc)})
        await Payment(
            tenant_id=salon_a,
            salon_id=salon_a,
            invoice_id=str(inv_prev_day.id),
            amount=2500.0,
            payment_method="UPI",
            status="SUCCESSFUL",
            payment_date=datetime(2026, 12, 3, 18, 15, tzinfo=timezone.utc),
        ).insert()

        # (3) Payment on 2026-11-25 (previous month) -> excluded from Today & December Monthly
        inv_prev_month = Invoice(
            tenant_id=salon_a,
            salon_id=salon_a,
            customer_id=_oid(),
            invoice_number="INV-NOV",
            status="PAID",
            payment_method="CASH",
            payment_status="PAID",
            total_amount=4000.0,
            paid_amount=4000.0,
            created_at=datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc),
        )
        await inv_prev_month.insert()
        await inv_prev_month.set({"created_at": datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)})
        await Payment(
            tenant_id=salon_a,
            salon_id=salon_a,
            invoice_id=str(inv_prev_month.id),
            amount=4000.0,
            payment_method="CASH",
            status="SUCCESSFUL",
            payment_date=datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc),
        ).insert()

        # (4) Cancelled Appointment -> Payment MUST be excluded even if Payment status == SUCCESSFUL
        appt_cancelled = Appointment(
            tenant_id=salon_a,
            salon_id=salon_a,
            customer_id=_oid(),
            start_datetime=now_utc_test,
            end_datetime=now_utc_test + timedelta(minutes=30),
            status="CANCELLED",
            payment_type="CASH",
            payment_status="PAID",
            paid_amount=900.0,
            total_price=900.0,
        )
        await appt_cancelled.insert()
        inv_cancelled_appt = Invoice(
            tenant_id=salon_a,
            salon_id=salon_a,
            customer_id=appt_cancelled.customer_id,
            appointment_id=str(appt_cancelled.id),
            invoice_number="INV-CANCELLED-APPT",
            status="PAID",
            payment_method="CASH",
            payment_status="PAID",
            total_amount=900.0,
            paid_amount=900.0,
            created_at=now_utc_test,
        )
        await inv_cancelled_appt.insert()
        await Payment(
            tenant_id=salon_a,
            salon_id=salon_a,
            invoice_id=str(inv_cancelled_appt.id),
            amount=900.0,
            payment_method="CASH",
            status="SUCCESSFUL",
            payment_date=now_utc_test,
        ).insert()

        # (5) Voided Invoice -> Payment MUST be excluded
        inv_voided = Invoice(
            tenant_id=salon_a,
            salon_id=salon_a,
            customer_id=_oid(),
            invoice_number="INV-VOIDED",
            status="VOIDED",
            payment_method="UPI",
            payment_status="PAID",
            total_amount=1200.0,
            paid_amount=1200.0,
            created_at=now_utc_test,
        )
        await inv_voided.insert()
        await Payment(
            tenant_id=salon_a,
            salon_id=salon_a,
            invoice_id=str(inv_voided.id),
            amount=1200.0,
            payment_method="UPI",
            status="SUCCESSFUL",
            payment_date=now_utc_test,
        ).insert()

        # (6) Failed, Reversed, Soft-Deleted Payments -> excluded
        for bad_status, deleted in [("FAILED", False), ("REVERSED", False), ("SUCCESSFUL", True)]:
            await Payment(
                tenant_id=salon_a,
                salon_id=salon_a,
                invoice_id=str(inv_today.id),
                amount=777.0,
                payment_method="UPI",
                status=bad_status,
                is_deleted=deleted,
                payment_date=now_utc_test,
            ).insert()

        # (7) Legacy paid Invoice with zero Payment docs (split via payment_history on Bill) -> fallback counts once
        legacy_appt_id = _oid()
        inv_legacy = Invoice(
            tenant_id=salon_a,
            salon_id=salon_a,
            customer_id=_oid(),
            appointment_id=legacy_appt_id,
            invoice_number="INV-LEGACY",
            status="PAID",
            payment_method="UPI",  # Overwritten last method on invoice
            payment_status="PAID",
            total_amount=800.0,
            paid_amount=800.0,
            finalized_at=datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc),
            created_at=datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc),
        )
        await inv_legacy.insert()
        await Bill(
            tenant_id=salon_a,
            salon_id=salon_a,
            appointment_id=legacy_appt_id,
            customer_id=inv_legacy.customer_id,
            bill_number="BILL-LEGACY",
            total_amount=800.0,
            paid_amount=800.0,
            payment_status="PAID",
            payment_history=[
                PaymentHistoryEntry(
                    installment_number=1,
                    status_before="PENDING",
                    status_after="PARTIALLY_PAID",
                    note="Cash installment",
                    amount=300.0,
                    payment_method="CASH",
                    paid_at=datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc),
                ),
                PaymentHistoryEntry(
                    installment_number=2,
                    status_before="PARTIALLY_PAID",
                    status_after="PAID",
                    note="UPI settlement",
                    amount=500.0,
                    payment_method="UPI",
                    paid_at=datetime(2026, 12, 2, 10, 5, tzinfo=timezone.utc),
                ),
            ],
        ).insert()

        # (8) Other salon data (Salon B, including tenant_id=None legacy payment with salon_id=salon_b)
        await Payment(
            tenant_id=None,
            salon_id=salon_b,
            invoice_id=_oid(),
            amount=9999.0,
            payment_method="CASH",
            status="SUCCESSFUL",
            payment_date=now_utc_test,
        ).insert()

        summary_a = await compute_salon_payment_summary(salon_a, now=now_utc_test)
        assert summary_a.today_date == "2026-12-04"
        assert summary_a.month_label == "December 2026"
        assert summary_a.today.cash == pytest.approx(1000.0)
        assert summary_a.today.upi == pytest.approx(0.0)
        assert summary_a.today.other == pytest.approx(0.0)
        assert summary_a.today.total == pytest.approx(1000.0)
        assert summary_a.today.transaction_count == 1

        # Monthly = inv_today (1000 CASH) + inv_prev_day (2500 UPI) + legacy (300 CASH + 500 UPI)
        assert summary_a.monthly.cash == pytest.approx(1300.0)
        assert summary_a.monthly.upi == pytest.approx(3000.0)
        assert summary_a.monthly.other == pytest.approx(0.0)
        assert summary_a.monthly.total == pytest.approx(4300.0)

        # Salon B only sees its own Rs. 9,999 payment
        summary_b = await compute_salon_payment_summary(salon_b, now=now_utc_test)
        assert summary_b.today.cash == pytest.approx(9999.0)
        assert summary_b.today.total == pytest.approx(9999.0)
        assert summary_b.monthly.total == pytest.approx(9999.0)

    asyncio.run(_run())


def test_billing_history_endpoints_filters_pagination_and_reconciliation() -> None:
    async def _run() -> None:
        await _init_mock_db()
        salon_id = _oid()
        other_salon_id = _oid()
        owner = make_user("salon_owner", tenant_id=salon_id)

        await Tenant(id=ObjectId(salon_id), name="My Salon", slug=f"my-salon-{salon_id}", owner_name="Owner", owner_email="owner@example.com", timezone="Asia/Kolkata").insert()
        await Salon(id=ObjectId(salon_id), tenant_id=salon_id, name="My Salon", timezone="Asia/Kolkata").insert()

        cust1 = Customer(tenant_id=salon_id, salon_id=salon_id, first_name="Ananya", last_name="Sharma", full_name="Ananya Sharma", phone="9000000001")
        cust2 = Customer(tenant_id=salon_id, salon_id=salon_id, first_name="Vikram", last_name="Rao", full_name="Vikram Rao", phone="9000000002")
        cust3 = Customer(tenant_id=salon_id, salon_id=salon_id, first_name="Meera", last_name="Iyer", full_name="Meera Iyer", phone="9000000003")
        cust4 = Customer(tenant_id=salon_id, salon_id=salon_id, first_name="Dev", last_name="Kapoor", full_name="Dev Kapoor", phone="9000000004")
        await cust1.insert()
        await cust2.insert()
        await cust3.insert()
        await cust4.insert()

        svc1 = Service(tenant_id=salon_id, salon_id=salon_id, name="Cut & Blowdry", category="Hair", duration_minutes=30, price=500.0)
        svc2 = Service(tenant_id=salon_id, salon_id=salon_id, name="Hair Spa", category="Hair", duration_minutes=45, price=700.0)
        await svc1.insert()
        await svc2.insert()

        now = datetime.now(timezone.utc)
        staff1_id, staff2_id = _oid(), _oid()

        # Appointment 1: Cash-only (Rs. 1,000)
        appt_cash = Appointment(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust1.id),
            start_datetime=now - timedelta(hours=3), end_datetime=now - timedelta(hours=2),
            status="COMPLETED", payment_type="CASH", payment_status="PAID",
            paid_amount=1000.0, total_price=1000.0,
            services=[ServiceSnapshot(service_id=str(svc1.id), name="Cut", staff_id=staff1_id, staff_name="Staff A", price=1000.0, duration_minutes=30, tax_rate=0.0)],
        )
        await appt_cash.insert()
        inv_cash = Invoice(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust1.id),
            customer_name=cust1.full_name, customer_phone=cust1.phone,
            appointment_id=str(appt_cash.id), invoice_number="INV-101",
            status="PAID", payment_method="CASH", payment_status="PAID",
            total_amount=1000.0, paid_amount=1000.0, created_at=now - timedelta(hours=3),
        )
        await inv_cash.insert()
        await Payment(
            tenant_id=salon_id, salon_id=salon_id, invoice_id=str(inv_cash.id),
            amount=1000.0, payment_method="CASH", status="SUCCESSFUL", payment_date=now - timedelta(hours=3),
        ).insert()

        # Appointment 2: UPI-only (Rs. 2,000)
        appt_upi = Appointment(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust2.id),
            start_datetime=now - timedelta(hours=2), end_datetime=now - timedelta(hours=1),
            status="COMPLETED", payment_type="UPI", payment_status="PAID",
            paid_amount=2000.0, total_price=2000.0,
            services=[ServiceSnapshot(service_id=str(svc2.id), name="Spa", staff_id=staff1_id, staff_name="Staff A", price=2000.0, duration_minutes=45, tax_rate=0.0)],
        )
        await appt_upi.insert()
        inv_upi = Invoice(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust2.id),
            customer_name=cust2.full_name, customer_phone=cust2.phone,
            appointment_id=str(appt_upi.id), invoice_number="INV-102",
            status="PAID", payment_method="UPI", payment_status="PAID",
            total_amount=2000.0, paid_amount=2000.0, created_at=now - timedelta(hours=2),
        )
        await inv_upi.insert()
        await Payment(
            tenant_id=salon_id, salon_id=salon_id, invoice_id=str(inv_upi.id),
            amount=2000.0, payment_method="UPI", status="SUCCESSFUL", payment_date=now - timedelta(hours=2),
        ).insert()

        # Appointment 3: Split Cash (350) + UPI (650) across 2 staff rows (tests expansion + overwritten payment_type="UPI")
        appt_split = Appointment(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust3.id),
            start_datetime=now - timedelta(hours=1), end_datetime=now,
            status="COMPLETED", payment_type="UPI", payment_status="PAID",
            paid_amount=1000.0, total_price=1000.0,
            services=[ServiceSnapshot(service_id=str(svc1.id), name="Cut", staff_id=staff1_id, staff_name="Staff A", price=500.0, duration_minutes=30, tax_rate=0.0)],
            products=[ProductSnapshot(product_id=_oid(), name="Mask", quantity=1, price=500.0, tax_rate=0.0, staff_id=staff2_id, staff_name="Staff B")],
        )
        await appt_split.insert()
        inv_split = Invoice(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust3.id),
            customer_name=cust3.full_name, customer_phone=cust3.phone,
            appointment_id=str(appt_split.id), invoice_number="INV-103",
            status="PAID", payment_method="UPI", payment_status="PAID",
            total_amount=1000.0, paid_amount=1000.0, created_at=now - timedelta(hours=1),
        )
        await inv_split.insert()
        await Payment(
            tenant_id=salon_id, salon_id=salon_id, invoice_id=str(inv_split.id),
            amount=350.0, payment_method="CASH", status="SUCCESSFUL", payment_date=now - timedelta(minutes=70),
        ).insert()
        await Payment(
            tenant_id=salon_id, salon_id=salon_id, invoice_id=str(inv_split.id),
            amount=650.0, payment_method="UPI", status="SUCCESSFUL", payment_date=now - timedelta(minutes=60),
        ).insert()

        # Appointment 4: Card ("Other") (Rs. 600)
        appt_card = Appointment(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust4.id),
            start_datetime=now - timedelta(minutes=30), end_datetime=now,
            status="COMPLETED", payment_type="CARD", payment_status="PAID",
            paid_amount=600.0, total_price=600.0,
            services=[ServiceSnapshot(service_id=str(svc2.id), name="Spa", staff_id=staff1_id, staff_name="Staff A", price=600.0, duration_minutes=45, tax_rate=0.0)],
        )
        await appt_card.insert()
        inv_card = Invoice(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust4.id),
            customer_name=cust4.full_name, customer_phone=cust4.phone,
            appointment_id=str(appt_card.id), invoice_number="INV-104",
            status="PAID", payment_method="CARD", payment_status="PAID",
            total_amount=600.0, paid_amount=600.0, created_at=now - timedelta(minutes=30),
        )
        await inv_card.insert()
        await Payment(
            tenant_id=salon_id, salon_id=salon_id, invoice_id=str(inv_card.id),
            amount=600.0, payment_method="CARD", status="SUCCESSFUL", payment_date=now - timedelta(minutes=30),
        ).insert()

        # Foreign salon invoice (must never bleed into salon_id responses)
        await Invoice(
            tenant_id=other_salon_id, salon_id=other_salon_id, customer_id=_oid(),
            customer_name="Foreign Customer", invoice_number="INV-FOREIGN",
            status="PAID", payment_method="CASH", payment_status="PAID",
            total_amount=5000.0, paid_amount=5000.0, created_at=now,
        ).insert()

        # Previous month Cash bill (excluded when filtering current IST month)
        now_ist = now.astimezone(ZoneInfo("Asia/Kolkata"))
        prev_month_dt = datetime(now_ist.year, now_ist.month, 1, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc) - timedelta(days=5)
        appt_prev = Appointment(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust1.id),
            start_datetime=prev_month_dt, end_datetime=prev_month_dt + timedelta(minutes=30),
            status="COMPLETED", payment_type="CASH", payment_status="PAID",
            paid_amount=750.0, total_price=750.0,
            services=[ServiceSnapshot(service_id=str(svc1.id), name="Old Cut", staff_id=staff1_id, staff_name="Staff A", price=750.0, duration_minutes=30, tax_rate=0.0)],
        )
        await appt_prev.insert()
        inv_prev = Invoice(
            tenant_id=salon_id, salon_id=salon_id, customer_id=str(cust1.id),
            customer_name=cust1.full_name, customer_phone=cust1.phone,
            appointment_id=str(appt_prev.id), invoice_number="INV-PREV",
            status="PAID", payment_method="CASH", payment_status="PAID",
            total_amount=750.0, paid_amount=750.0, created_at=prev_month_dt,
        )
        await inv_prev.insert()
        await inv_prev.set({"created_at": prev_month_dt})
        await Payment(
            tenant_id=salon_id, salon_id=salon_id, invoice_id=str(inv_prev.id),
            amount=750.0, payment_method="CASH", status="SUCCESSFUL", payment_date=prev_month_dt,
        ).insert()

        tenant_context.set_tenant_id(salon_id)
        try:
            # 1) /billing/bills filtering + totals reconciliation (month-scoped matches current dashboard month)
            all_month_res = _json(await list_bills(
                salon_id=salon_id, month=now_ist.month, year=now_ist.year, current_user=owner
            ))
            assert all_month_res["data"]["total"] == 4
            assert all_month_res["data"]["totals"]["total_paid"] == pytest.approx(4600.0)

            all_res = _json(await list_bills(salon_id=salon_id, current_user=owner))
            assert all_res["data"]["total"] == 5

            cash_res = _json(await list_bills(
                salon_id=salon_id, payment_method="CASH", month=now_ist.month, year=now_ist.year, current_user=owner
            ))
            assert {i["invoice_number"] for i in cash_res["data"]["items"]} == {"INV-101", "INV-103"}
            # Cash filter totals ONLY Cash component (1000 + 350 = 1350), not full split invoice amount!
            assert cash_res["data"]["totals"]["total_paid"] == pytest.approx(1350.0)

            upi_res = _json(await list_bills(
                salon_id=salon_id, payment_method="UPI", month=now_ist.month, year=now_ist.year, current_user=owner
            ))
            assert {i["invoice_number"] for i in upi_res["data"]["items"]} == {"INV-102", "INV-103"}
            assert upi_res["data"]["totals"]["total_paid"] == pytest.approx(2650.0)

            card_res = _json(await list_bills(
                salon_id=salon_id, payment_method="CARD", month=now_ist.month, year=now_ist.year, current_user=owner
            ))
            assert [i["invoice_number"] for i in card_res["data"]["items"]] == ["INV-104"]
            assert card_res["data"]["totals"]["total_paid"] == pytest.approx(600.0)

            split_res = _json(await list_bills(
                salon_id=salon_id, payment_method="SPLIT", month=now_ist.month, year=now_ist.year, current_user=owner
            ))
            assert [i["invoice_number"] for i in split_res["data"]["items"]] == ["INV-103"]
            split_item = split_res["data"]["items"][0]
            assert split_item["is_split_payment"] is True
            assert split_item["payment_methods"] == ["CASH", "UPI"]
            assert split_item["payment_breakdown"] == [
                {"method": "CASH", "amount": 350.0},
                {"method": "UPI", "amount": 650.0},
            ]

            # Combined filter: CASH + search="Meera" -> returns INV-103 only
            cash_search = _json(await list_bills(
                salon_id=salon_id, payment_method="CASH", search="Meera",
                month=now_ist.month, year=now_ist.year, current_user=owner
            ))
            assert [i["invoice_number"] for i in cash_search["data"]["items"]] == ["INV-103"]

            # Pagination with CASH filter (limit=1, page=2) across current month
            p1 = _json(await list_bills(
                salon_id=salon_id, payment_method="CASH", month=now_ist.month, year=now_ist.year,
                page=1, limit=1, current_user=owner
            ))
            p2 = _json(await list_bills(
                salon_id=salon_id, payment_method="CASH", month=now_ist.month, year=now_ist.year,
                page=2, limit=1, current_user=owner
            ))
            assert p1["data"]["total"] == 2
            assert p1["data"]["pages"] == 2
            assert p1["data"]["items"][0]["invoice_number"] == "INV-103"
            assert p2["data"]["items"][0]["invoice_number"] == "INV-101"

            # Reconcile Cash + UPI + Card + Other == Dashboard Monthly Total
            summary = await compute_salon_payment_summary(salon_id)
            assert summary.monthly.cash == pytest.approx(cash_res["data"]["totals"]["total_paid"])
            assert summary.monthly.upi == pytest.approx(upi_res["data"]["totals"]["total_paid"])
            assert summary.monthly.card == pytest.approx(card_res["data"]["totals"]["total_paid"])
            assert summary.monthly.other == pytest.approx(0.0)
            assert summary.monthly.total == pytest.approx(all_month_res["data"]["totals"]["total_paid"])

            # get_bill_detail includes split payment breakdown
            detail = _json(await get_bill_detail(bill_id=str(inv_split.id), current_user=owner))
            assert detail["data"]["is_split_payment"] is True
            assert detail["data"]["payment_methods"] == ["CASH", "UPI"]
            assert detail["data"]["payment_breakdown"] == [
                {"method": "CASH", "amount": 350.0},
                {"method": "UPI", "amount": 650.0},
            ]

            # 2) /appointments/list filtering + staff row expansion (month-scoped excludes INV-PREV)
            appt_all = await _call_list_appointments(
                salon_id=salon_id, status_filter="Completed", month=now_ist.month, year=now_ist.year,
                page=1, limit=20, current_user=owner
            )
            # 4 appointments in current month, inv_split expands to 2 staff rows -> 5 rows total
            assert appt_all["data"]["total"] == 5

            appt_unfiltered_all = await _call_list_appointments(
                salon_id=salon_id, status_filter="Completed", page=1, limit=20, current_user=owner
            )
            assert appt_unfiltered_all["data"]["total"] == 6

            appt_cash_res = await _call_list_appointments(
                salon_id=salon_id, status_filter="Completed", payment_method="CASH",
                month=now_ist.month, year=now_ist.year, page=1, limit=20, current_user=owner
            )
            # appt_cash (1 row) + appt_split (2 expanded rows) = 3 rows
            assert appt_cash_res["data"]["total"] == 3
            assert all("CASH" in r["payment_methods"] for r in appt_cash_res["data"]["items"])
            split_rows = [r for r in appt_cash_res["data"]["items"] if r["id"] == str(appt_split.id)]
            assert len(split_rows) == 2
            assert all(r["is_split_payment"] is True for r in split_rows)

            appt_upi_res = await _call_list_appointments(
                salon_id=salon_id, status_filter="Completed", payment_method="UPI",
                month=now_ist.month, year=now_ist.year, page=1, limit=20, current_user=owner
            )
            assert {r["id"] for r in appt_upi_res["data"]["items"]} == {str(appt_upi.id), str(appt_split.id)}

            appt_split_res = await _call_list_appointments(
                salon_id=salon_id, status_filter="Completed", payment_method="SPLIT",
                month=now_ist.month, year=now_ist.year, page=1, limit=20, current_user=owner
            )
            assert {r["id"] for r in appt_split_res["data"]["items"]} == {str(appt_split.id)}

            # Combined search + payment_method + pagination on /appointments/list
            appt_cash_p1 = await _call_list_appointments(
                salon_id=salon_id, status_filter="Completed", payment_method="CASH",
                month=now_ist.month, year=now_ist.year, page=1, limit=2, current_user=owner
            )
            appt_cash_p2 = await _call_list_appointments(
                salon_id=salon_id, status_filter="Completed", payment_method="CASH",
                month=now_ist.month, year=now_ist.year, page=2, limit=2, current_user=owner
            )
            assert appt_cash_p1["data"]["total"] == 3
            assert appt_cash_p1["data"]["pages"] == 2
            assert len(appt_cash_p1["data"]["items"]) == 2
            assert len(appt_cash_p2["data"]["items"]) == 1

            appt_cash_search = await _call_list_appointments(
                salon_id=salon_id, status_filter="Completed", payment_method="CASH",
                search="Ananya", month=now_ist.month, year=now_ist.year, page=1, limit=20, current_user=owner
            )
            assert [r["id"] for r in appt_cash_search["data"]["items"]] == [str(appt_cash.id)]
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_dashboard_roles_permissions_and_tenant_isolation() -> None:
    async def _run() -> None:
        await _init_mock_db()
        salon_a = _oid()
        salon_b = _oid()
        await Tenant(id=ObjectId(salon_a), name="Salon A", slug=f"salon-a-{salon_a}", owner_name="Owner A", owner_email="ownera@example.com", timezone="Asia/Kolkata").insert()
        await Salon(id=ObjectId(salon_a), tenant_id=salon_a, name="Salon A", timezone="Asia/Kolkata").insert()
        await Tenant(id=ObjectId(salon_b), name="Salon B", slug=f"salon-b-{salon_b}", owner_name="Owner B", owner_email="ownerb@example.com", timezone="Asia/Kolkata").insert()
        await Salon(id=ObjectId(salon_b), tenant_id=salon_b, name="Salon B", timezone="Asia/Kolkata").insert()

        now = datetime.now(timezone.utc)
        await Payment(
            tenant_id=salon_a, salon_id=salon_a, invoice_id=_oid(),
            amount=5000.0, payment_method="CASH", status="SUCCESSFUL", payment_date=now,
        ).insert()
        await Payment(
            tenant_id=salon_a, salon_id=salon_a, invoice_id=_oid(),
            amount=8000.0, payment_method="UPI", status="SUCCESSFUL", payment_date=now,
        ).insert()
        await Payment(
            tenant_id=salon_b, salon_id=salon_b, invoice_id=_oid(),
            amount=1234.0, payment_method="UPI", status="SUCCESSFUL", payment_date=now,
        ).insert()

        service = DashboardService()
        perm_service = PermissionService()

        owner_a = make_user("salon_owner", tenant_id=salon_a, email="owner-a@example.com")
        manager_a = make_user("salon_manager", user_id=_oid(), tenant_id=salon_a, email="mgr-a@example.com")
        employee_a = make_user("employee", user_id=_oid(), tenant_id=salon_a, email="emp-a@example.com")
        owner_b = make_user("salon_owner", user_id=_oid(), tenant_id=salon_b, email="owner-b@example.com")
        for u in (owner_a, manager_a, employee_a, owner_b):
            u.branch_id = None
            u.employee_id = None
            u.shift_start = "09:00"
            u.shift_end = "18:00"
            u.weekly_off = []

        dash_owner_a = await service.get_dashboard(
            owner_a, salon_a, await perm_service.get_merged_permissions(owner_a)
        )
        assert dash_owner_a.role_view == "admin"
        assert dash_owner_a.payment_summary is not None
        assert dash_owner_a.payment_summary.today.cash == pytest.approx(5000.0)
        assert dash_owner_a.payment_summary.today.upi == pytest.approx(8000.0)
        assert dash_owner_a.payment_summary.today.total == pytest.approx(13000.0)

        dash_mgr_a = await service.get_dashboard(
            manager_a, salon_a, await perm_service.get_merged_permissions(manager_a)
        )
        assert dash_mgr_a.role_view == "manager"
        assert dash_mgr_a.payment_summary is not None
        assert dash_mgr_a.payment_summary.today.cash == pytest.approx(5000.0)
        assert dash_mgr_a.payment_summary.today.upi == pytest.approx(8000.0)
        assert dash_mgr_a.payment_summary.monthly.total == pytest.approx(13000.0)

        # Employee must NEVER receive payment_summary
        dash_emp_a = await service.get_dashboard(
            employee_a, salon_a, await perm_service.get_merged_permissions(employee_a)
        )
        assert dash_emp_a.role_view == "staff"
        assert dash_emp_a.payment_summary is None

        # Multi-tenant isolation: Salon B Owner only sees Rs. 1,234 UPI
        dash_owner_b = await service.get_dashboard(
            owner_b, salon_b, await perm_service.get_merged_permissions(owner_b)
        )
        assert dash_owner_b.payment_summary is not None
        assert dash_owner_b.payment_summary.today.cash == pytest.approx(0.0)
        assert dash_owner_b.payment_summary.today.upi == pytest.approx(1234.0)
        assert dash_owner_b.payment_summary.today.total == pytest.approx(1234.0)

        # Explicitly revoking Manager's billing permissions hides payment_summary
        await PermissionRecord(
            scope="user",
            role="salon_manager",
            tenant_id=salon_a,
            user_id=str(manager_a.id),
            permissions={
                "appointments": False,
                "billing_finance": False,
                "billing_bills": False,
            },
        ).insert()
        dash_mgr_revoked = await service.get_dashboard(
            manager_a, salon_a, await perm_service.get_merged_permissions(manager_a)
        )
        assert dash_mgr_revoked.payment_summary is None

    asyncio.run(_run())
