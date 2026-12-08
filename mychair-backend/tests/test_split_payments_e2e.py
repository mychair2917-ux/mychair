"""
Comprehensive End-to-End Automated Test Suite for Split Payment Implementation.

Covers all 12 core scenarios:
1. Cash Rs. 1,000 -> Cash Rs. 1,000
2. UPI Rs. 1,000 -> UPI Rs. 1,000
3. Card Rs. 1,000 -> Card Rs. 1,000
4. Cash Rs. 500 + UPI Rs. 500 -> Cash Rs. 500, UPI Rs. 500, Total Rs. 1,000
5. Cash Rs. 300 + UPI Rs. 400 + Card Rs. 300 -> all 3 methods recorded
6. Partial split: Cash Rs. 500 + UPI Rs. 400 on Rs. 1,000 bill -> Paid Rs. 900, Remaining Rs. 100, then settle Rs. 100 via Card
7. Allocations exceeding bill amount -> rejected
8. Negative amounts -> rejected
9. Invalid payment methods -> rejected
10. Editing split-payment bill -> no duplicate or stale allocations
11. Refunding split-payment bill -> accurate net collections & reporting
12. Historical single-payment bills -> unaffected alongside split bills

Plus:
- Idempotency key retry safety (no duplicate payments)
- Dashboard (Today & Monthly Cash/UPI/Card/Total)
- Billing History (/billing/bills, /billing/bills/{id}, /appointments/list, /appointments/{id})
- Salon Earnings Report & Transactions (payment_collections, single bill count invariant, incentives)
- InvoicePDFService receipt generation (prints Cash & UPI breakdown + Total Paid, never Split only)
- Salon-wise & Date-wise isolation
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import types
from typing import Any, Dict, List
from unittest.mock import patch
from zoneinfo import ZoneInfo

from beanie import init_beanie
from bson import ObjectId
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from pydantic import ValidationError
import pytest

from app.core import tenant_context
from app.core.exceptions import ImmutableResourceException
from app.db.connection import BEANIE_MODELS
from app.models.appointment import Appointment, PaymentBreakdownItem
from app.models.bill import Bill
from app.models.billing import Invoice, InvoiceItem, Payment
from app.models.customer import Customer
from app.models.salon import Salon
from app.models.salon_service import SalonService
from app.models.service import Service
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.appointment import AppointmentPaymentUpdate, FrontDeskAppointmentCreate
from app.schemas.billing import PaymentCreate
from app.services.appointment import AppointmentService
from app.services.billing import BillingService
from app.services.invoice_pdf import InvoicePDFService
from app.services.payment_summary import compute_salon_payment_summary, resolve_payment_breakdown
from app.services.salon_earnings import SalonEarningsService
from tests.conftest import make_user


def _import_endpoints():
    try:
        from app.api.v1.endpoints.appointments import list_appointments
        from app.api.v1.endpoints.billing import get_bill_detail, list_bills, record_invoice_payment
        return list_bills, get_bill_detail, list_appointments, record_invoice_payment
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

        from app.api.v1.endpoints.appointments import list_appointments
        from app.api.v1.endpoints.billing import get_bill_detail, list_bills, record_invoice_payment
        return list_bills, get_bill_detail, list_appointments, record_invoice_payment


list_bills, get_bill_detail, list_appointments, record_invoice_payment = _import_endpoints()


async def _init_mock_db() -> None:
    client = AsyncMongoMockClient()
    db_name = f"mychair_split_test_{ObjectId()}"
    await init_beanie(database=client[db_name], document_models=BEANIE_MODELS)


def _oid() -> str:
    return str(ObjectId())


def _json(res: Any) -> Dict[str, Any]:
    if hasattr(res, "body"):
        return json.loads(res.body.decode("utf-8"))
    return res


async def _setup_salon_fixtures(commission_pct: float = 10.0) -> Dict[str, Any]:
    salon_oid = ObjectId()
    tenant_id = str(salon_oid)
    tenant = Tenant(
        id=salon_oid,
        name="Split Test Salon",
        slug=f"split-salon-{tenant_id[-6:]}",
        owner_email="owner@split.com",
        timezone="Asia/Kolkata",
        currency="INR",
    )
    await tenant.insert()

    salon = Salon(
        name="Split Main Branch",
        phone="9999999999",
        tenant_id=tenant_id,
        timezone="Asia/Kolkata",
    )
    await salon.insert()

    owner = User(
        tenant_id=tenant_id,
        role="salon_owner",
        email="owner@split.com",
        hashed_password="x",
        first_name="Owner",
        last_name="Split",
        is_active=True,
    )
    await owner.insert()

    stylist = User(
        tenant_id=tenant_id,
        role="employee",
        email="stylist@split.com",
        hashed_password="x",
        first_name="Asha",
        last_name="Stylist",
        is_active=True,
        incentive_base=True,
        service_incentive_percent=commission_pct,
        product_incentive_percent=5.0,
    )
    await stylist.insert()

    customer = Customer(
        tenant_id=tenant_id,
        first_name="Riya",
        last_name="Verma",
        phone="9876500001",
    )
    await customer.insert()

    service = Service(
        tenant_id=tenant_id,
        name="Hair Spa",
        category="Hair",
        price=1000.0,
        duration_minutes=45,
        tax_rate=0.0,
    )
    await service.insert()

    salon_service = SalonService(
        tenant_id=tenant_id,
        salon_id=tenant_id,
        service_id=str(service.id),
        price=1000.0,
    )
    await salon_service.insert()

    return {
        "tenant_id": tenant_id,
        "owner": owner,
        "stylist": stylist,
        "customer": customer,
        "service": service,
        "salon_service": salon_service,
    }


def test_schema_validation_rejects_invalid_split_inputs() -> None:
    """Scenarios 7, 8, 9 + incomplete/invalid split validation at API schema boundary."""
    base = {
        "salon_id": _oid(),
        "customer_id": _oid(),
        "start_datetime": datetime.now(timezone.utc),
        "services": [{"salon_service_id": _oid(), "staff_id": _oid(), "price": 1000.0}],
        "products": [],
        "total_amount": 1000.0,
    }

    # Scenario 7: Exceeds bill amount
    with pytest.raises(ValidationError):
        FrontDeskAppointmentCreate(
            **base,
            payment_type="SPLIT",
            payment_status="PAID",
            payments=[
                {"method": "CASH", "amount": 600.0},
                {"method": "UPI", "amount": 500.0},
            ],
        )

    # Scenario 8: Negative amount
    with pytest.raises(ValidationError):
        FrontDeskAppointmentCreate(
            **base,
            payment_type="SPLIT",
            payment_status="PAID",
            payments=[
                {"method": "CASH", "amount": -100.0},
                {"method": "UPI", "amount": 1100.0},
            ],
        )

    # Scenario 9: Invalid payment method
    with pytest.raises(ValidationError):
        FrontDeskAppointmentCreate(
            **base,
            payment_type="SPLIT",
            payment_status="PAID",
            payments=[
                {"method": "CRYPTO", "amount": 500.0},
                {"method": "UPI", "amount": 500.0},
            ],
        )

    # Cannot mark PAID when allocated < bill total
    with pytest.raises(ValidationError):
        FrontDeskAppointmentCreate(
            **base,
            payment_type="SPLIT",
            payment_status="PAID",
            payments=[
                {"method": "CASH", "amount": 400.0},
                {"method": "UPI", "amount": 400.0},
            ],
        )

    # Cannot mark SPLIT with only 1 payment method on PAID bill
    with pytest.raises(ValidationError):
        FrontDeskAppointmentCreate(
            **base,
            payment_type="SPLIT",
            payment_status="PAID",
            payments=[
                {"method": "CASH", "amount": 1000.0},
            ],
        )

    # Partial update schema rejects negative / invalid method
    with pytest.raises(ValidationError):
        AppointmentPaymentUpdate(
            payment_status="PAID",
            payment_type="SPLIT",
            payments=[{"method": "BITCOIN", "amount": 500.0}],
        )

    # Record payment schema validates positive split rows
    with pytest.raises(ValidationError):
        PaymentCreate(
            amount=1000.0,
            payment_method="SPLIT",
            payments=[
                {"method": "CASH", "amount": 400.0},
                {"method": "UPI", "amount": 400.0},
            ],
        )


def test_core_payment_scenarios_single_and_split() -> None:
    """Scenarios 1, 2, 3, 4, 5 + idempotency + decimal precision + full reporting reconciliation."""
    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_salon_fixtures(commission_pct=10.0)
        tenant_id = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        salon_service = env["salon_service"]

        tenant_context.set_tenant_id(tenant_id)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        try:
            now_utc_dt = datetime.now(timezone.utc)

            # 1. Single Cash 1000
            a1 = await appt_svc.create_frontdesk_appointment(
                salon_id=tenant_id,
                customer_id=str(customer.id),
                start_datetime=now_utc_dt,
                services=[{"salon_service_id": str(salon_service.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                send_whatsapp=False,
            )

            # 2. Single UPI 1000
            a2 = await appt_svc.create_frontdesk_appointment(
                salon_id=tenant_id,
                customer_id=str(customer.id),
                start_datetime=now_utc_dt,
                services=[{"salon_service_id": str(salon_service.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="UPI",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                send_whatsapp=False,
            )

            # 3. Single Card 1000
            a3 = await appt_svc.create_frontdesk_appointment(
                salon_id=tenant_id,
                customer_id=str(customer.id),
                start_datetime=now_utc_dt,
                services=[{"salon_service_id": str(salon_service.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="CARD",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                send_whatsapp=False,
            )

            # 4. Split Cash 500 + UPI 500 (with idempotency retry verification)
            idem_key = "split-retry-key-1"
            a4 = await appt_svc.create_frontdesk_appointment(
                salon_id=tenant_id,
                customer_id=str(customer.id),
                start_datetime=now_utc_dt,
                services=[{"salon_service_id": str(salon_service.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="SPLIT",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                payments=[{"method": "CASH", "amount": 500.0}, {"method": "UPI", "amount": 500.0}],
                idempotency_key=idem_key,
                send_whatsapp=False,
            )
            a4_retry = await appt_svc.create_frontdesk_appointment(
                salon_id=tenant_id,
                customer_id=str(customer.id),
                start_datetime=now_utc_dt,
                services=[{"salon_service_id": str(salon_service.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="SPLIT",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                payments=[{"method": "CASH", "amount": 500.0}, {"method": "UPI", "amount": 500.0}],
                idempotency_key=idem_key,
                send_whatsapp=False,
            )
            assert str(a4.id) == str(a4_retry.id)

            # 5. Three-way Split: Cash 300 + UPI 400 + Card 300
            a5 = await appt_svc.create_frontdesk_appointment(
                salon_id=tenant_id,
                customer_id=str(customer.id),
                start_datetime=now_utc_dt,
                services=[{"salon_service_id": str(salon_service.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="SPLIT",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                payments=[
                    {"method": "CASH", "amount": 300.0},
                    {"method": "UPI", "amount": 400.0},
                    {"method": "CARD", "amount": 300.0},
                ],
                send_whatsapp=False,
            )

            # Totals across all 5 bills:
            # Cash = 1000 + 500 + 300 = 1800
            # UPI  = 1000 + 500 + 400 = 1900
            # Card = 1000 + 300       = 1300
            # Total = 5000 across 5 bills
            summary = await compute_salon_payment_summary(tenant_id)
            assert summary.today.cash == pytest.approx(1800.0)
            assert summary.today.upi == pytest.approx(1900.0)
            assert summary.today.card == pytest.approx(1300.0)
            assert summary.today.other == pytest.approx(0.0)
            assert summary.today.total == pytest.approx(5000.0)
            assert summary.today.transaction_count == 8  # 1+1+1 + 2 (split) + 3 (3-way split) payments

            # Verify SalonEarningsService agrees and counts 5 bills (never splitting into 8 bills)
            earnings_svc = SalonEarningsService()
            report = await earnings_svc.get_report(owner, period="monthly")
            assert report.summary.invoice_count == 5
            assert report.summary.total_revenue == pytest.approx(5000.0)
            assert report.summary.staff_incentives == pytest.approx(500.0)  # 10% of 5000
            assert report.summary.payment_collections.cash == pytest.approx(1800.0)
            assert report.summary.payment_collections.upi == pytest.approx(1900.0)
            assert report.summary.payment_collections.card == pytest.approx(1300.0)
            assert report.summary.payment_collections.total == pytest.approx(5000.0)

            # Filter transactions by CARD must include single Card bill + 3-way split bill
            card_tx = await earnings_svc.list_transactions(owner, period="monthly", payment_method="CARD")
            assert card_tx.total == 2
            a5_inv = await Invoice.find_one({"appointment_id": str(a5.id)})
            assert a5_inv is not None
            tx_row = next(r for r in card_tx.items if r.id == str(a5_inv.id))
            assert tx_row.is_split_payment is True
            assert tx_row.payment_methods == ["CASH", "UPI", "CARD"]

            # Billing History endpoints show Cash 500 + UPI 500 for bill #4
            a4_inv = await Invoice.find_one({"appointment_id": str(a4.id)})
            assert a4_inv is not None
            detail = _json(await get_bill_detail(bill_id=str(a4_inv.id), current_user=owner))
            assert detail["data"]["is_split_payment"] is True
            assert detail["data"]["payment_breakdown"] == [
                {"method": "CASH", "amount": 500.0},
                {"method": "UPI", "amount": 500.0},
            ]
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_acceptance_criterion_1000_bill_dashboard_history_reports_pdf_and_incentives() -> None:
    """
    FINAL ACCEPTANCE CRITERION:
    One Rs. 1,000 bill paid as Cash Rs. 500 + UPI Rs. 500 must reconcile across:
    Dashboard (Cash=500, UPI=500, Card=0, Total=1000), Billing History, Salon Earnings,
    Incentives (1 bill of Rs. 1,000 -> Rs. 100 incentive), and PDF Receipt.
    Plus salon-wise and date-wise isolation.
    """
    async def _run() -> None:
        await _init_mock_db()
        env_a = await _setup_salon_fixtures(commission_pct=10.0)
        env_b = await _setup_salon_fixtures(commission_pct=10.0)

        salon_a = env_a["tenant_id"]
        owner_a = env_a["owner"]
        stylist_a = env_a["stylist"]
        cust_a = env_a["customer"]
        svc_a = env_a["salon_service"]

        salon_b = env_b["tenant_id"]
        owner_b = env_b["owner"]
        stylist_b = env_b["stylist"]
        cust_b = env_b["customer"]
        svc_b = env_b["salon_service"]

        appt_svc = AppointmentService()

        # Salon A: Rs. 1,000 split bill today
        tenant_context.set_tenant_id(salon_a)
        tenant_context.set_user_id(str(owner_a.id))
        try:
            appt_a = await appt_svc.create_frontdesk_appointment(
                salon_id=salon_a,
                customer_id=str(cust_a.id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(svc_a.id), "staff_id": str(stylist_a.id), "price": 1000.0}],
                products=[],
                payment_type="SPLIT",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                payments=[{"method": "CASH", "amount": 500.0}, {"method": "UPI", "amount": 500.0}],
                send_whatsapp=False,
            )
        finally:
            tenant_context.clear_context()

        # Salon B: Rs. 2,000 Card bill (must NEVER leak into Salon A)
        tenant_context.set_tenant_id(salon_b)
        tenant_context.set_user_id(str(owner_b.id))
        try:
            await appt_svc.create_frontdesk_appointment(
                salon_id=salon_b,
                customer_id=str(cust_b.id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(svc_b.id), "staff_id": str(stylist_b.id), "price": 2000.0}],
                products=[],
                payment_type="CARD",
                payment_status="PAID",
                paid_amount=2000.0,
                total_amount=2000.0,
                send_whatsapp=False,
            )
        finally:
            tenant_context.clear_context()

        # 1. Dashboard verification for Salon A
        dash_a = await compute_salon_payment_summary(salon_a)
        assert dash_a.today.cash == pytest.approx(500.0)
        assert dash_a.today.upi == pytest.approx(500.0)
        assert dash_a.today.card == pytest.approx(0.0)
        assert dash_a.today.total == pytest.approx(1000.0)
        assert dash_a.today.transaction_count == 2  # 2 Payment entries (Cash + UPI) for 1 bill
        assert dash_a.monthly.cash == pytest.approx(500.0)
        assert dash_a.monthly.upi == pytest.approx(500.0)
        assert dash_a.monthly.card == pytest.approx(0.0)
        assert dash_a.monthly.total == pytest.approx(1000.0)

        # Salon B Dashboard isolated
        dash_b = await compute_salon_payment_summary(salon_b)
        assert dash_b.today.cash == pytest.approx(0.0)
        assert dash_b.today.card == pytest.approx(2000.0)
        assert dash_b.today.total == pytest.approx(2000.0)

        # 2. Date-wise isolation: simulate yesterday check -> Today=0, Monthly=1000 if same month
        ist = ZoneInfo("Asia/Kolkata")
        two_months_future = datetime.now(ist) + timedelta(days=65)
        future_dash = await compute_salon_payment_summary(salon_a, now=two_months_future.astimezone(timezone.utc))
        assert future_dash.today.total == pytest.approx(0.0)
        assert future_dash.monthly.total == pytest.approx(0.0)

        # 3. Billing History (/billing/bills & /appointments/list)
        tenant_context.set_tenant_id(salon_a)
        tenant_context.set_user_id(str(owner_a.id))
        try:
            now_ist = datetime.now(ist)
            cash_bills = _json(await list_bills(
                salon_id=salon_a, payment_method="CASH", month=now_ist.month, year=now_ist.year, current_user=owner_a
            ))
            upi_bills = _json(await list_bills(
                salon_id=salon_a, payment_method="UPI", month=now_ist.month, year=now_ist.year, current_user=owner_a
            ))
            assert cash_bills["data"]["total"] == 1
            assert cash_bills["data"]["totals"]["total_paid"] == pytest.approx(500.0)
            assert upi_bills["data"]["total"] == 1
            assert upi_bills["data"]["totals"]["total_paid"] == pytest.approx(500.0)

            appts_res = _json(await list_appointments(
                salon_id=salon_a,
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
                month=now_ist.month,
                year=now_ist.year,
                current_user=owner_a,
            ))
            assert appts_res["data"]["total"] == 1
            row = appts_res["data"]["items"][0]
            assert row["is_split_payment"] is True
            assert row["payment_breakdown"] == [
                {"method": "CASH", "amount": 500.0},
                {"method": "UPI", "amount": 500.0},
            ]

            # 4. Salon Earnings & Staff Incentives: 1 bill of Rs. 1,000 -> Rs. 100 incentive
            earnings = await SalonEarningsService().get_report(owner_a, period="monthly")
            assert earnings.summary.invoice_count == 1
            assert earnings.summary.total_revenue == pytest.approx(1000.0)
            assert earnings.summary.staff_incentives == pytest.approx(100.0)
            assert earnings.summary.payment_collections.cash == pytest.approx(500.0)
            assert earnings.summary.payment_collections.upi == pytest.approx(500.0)
            assert earnings.summary.payment_collections.card == pytest.approx(0.0)
            assert earnings.summary.payment_collections.total == pytest.approx(1000.0)

            # 5. Generated Receipt PDF contains Cash: Rs. 500.00, UPI: Rs. 500.00, Total Paid: Rs. 1000.00
            inv_doc = await Invoice.find_one({"appointment_id": str(appt_a.id)})
            bill_doc = await Bill.find_one({"appointment_id": str(appt_a.id)})
            assert inv_doc is not None and bill_doc is not None

            captured_texts: List[str] = []
            use_real_reportlab = True
            try:
                from reportlab.platypus import Paragraph as _RealParagraph  # noqa: F401
            except Exception:
                use_real_reportlab = False

            pdf_svc = InvoicePDFService()
            tmp_pdf = Path(f"/tmp/split_receipt_{ObjectId()}.pdf")
            try:
                if use_real_reportlab:
                    from reportlab.platypus import Paragraph as RealParagraph

                    def _capture_paragraph(text, *args, **kwargs):
                        captured_texts.append(str(text))
                        return RealParagraph(text, *args, **kwargs)

                    with patch("reportlab.platypus.Paragraph", side_effect=_capture_paragraph):
                        pdf_svc._write_pdf(tmp_pdf, bill_doc)
                    assert tmp_pdf.exists() and tmp_pdf.read_bytes().startswith(b"%PDF")
                else:
                    rl = types.ModuleType("reportlab")
                    rl_lib = types.ModuleType("reportlab.lib")
                    rl_colors = types.ModuleType("reportlab.lib.colors")
                    rl_colors.HexColor = lambda x: x
                    rl_pagesizes = types.ModuleType("reportlab.lib.pagesizes")
                    rl_pagesizes.A4 = (595, 842)
                    rl_styles = types.ModuleType("reportlab.lib.styles")
                    rl_styles.getSampleStyleSheet = lambda: {
                        "Title": "Title",
                        "Normal": "Normal",
                        "Heading3": "Heading3",
                    }
                    rl_units = types.ModuleType("reportlab.lib.units")
                    rl_units.mm = 1
                    rl_platypus = types.ModuleType("reportlab.platypus")

                    class _Paragraph:
                        def __init__(self, text, _style=None):
                            self.text = str(text)
                            captured_texts.append(self.text)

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
                            content = "\n".join(
                                item.text for item in story if isinstance(item, _Paragraph)
                            )
                            Path(self.path).write_text(content, encoding="utf-8")

                    rl_platypus.Paragraph = _Paragraph
                    rl_platypus.Spacer = _Spacer
                    rl_platypus.Table = _Table
                    rl_platypus.TableStyle = _TableStyle
                    rl_platypus.SimpleDocTemplate = _SimpleDocTemplate
                    stub_modules = {
                        "reportlab": rl,
                        "reportlab.lib": rl_lib,
                        "reportlab.lib.colors": rl_colors,
                        "reportlab.lib.pagesizes": rl_pagesizes,
                        "reportlab.lib.styles": rl_styles,
                        "reportlab.lib.units": rl_units,
                        "reportlab.platypus": rl_platypus,
                    }
                    with patch.dict(sys.modules, stub_modules):
                        pdf_svc._write_pdf(tmp_pdf, bill_doc)
                    assert tmp_pdf.exists()
            finally:
                if tmp_pdf.exists():
                    tmp_pdf.unlink()

            assert any("Cash: Rs. 500.00" in line for line in captured_texts)
            assert any("UPI: Rs. 500.00" in line for line in captured_texts)
            assert any("Total Paid: Rs. 1000.00" in line for line in captured_texts)
            assert not any(line.strip() == "Split Payment" for line in captured_texts)
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_partial_split_edit_refund_and_legacy_bills() -> None:
    """Scenarios 6, 10, 11, 12: partial split settlement, edit without duplicates, refund, legacy coexistence."""
    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_salon_fixtures(commission_pct=10.0)
        tenant_id = env["tenant_id"]
        owner = env["owner"]
        stylist = env["stylist"]
        customer = env["customer"]
        salon_service = env["salon_service"]

        tenant_context.set_tenant_id(tenant_id)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        billing_svc = BillingService()
        try:
            # 12. Seed historical legacy single-payment bill (no payment_breakdown field saved)
            legacy_inv = Invoice(
                invoice_number="INV-LEGACY-1",
                salon_id=tenant_id,
                customer_id=str(customer.id),
                customer_name="Legacy Client",
                payment_method="CASH",
                payment_status="PAID",
                status="PAID",
                subtotal=500.0,
                total_amount=500.0,
                paid_amount=500.0,
                remaining_amount=0.0,
                items=[
                    InvoiceItem(
                        item_type="SERVICE",
                        item_id=str(env["service"].id),
                        name="Hair Spa",
                        unit_price=500.0,
                        quantity=1,
                        staff_id=str(stylist.id),
                        staff_name="Asha Stylist",
                    )
                ],
                finalized_at=datetime.now(timezone.utc),
                created_at=datetime.now(timezone.utc),
            )
            await legacy_inv.insert()
            await Payment(
                invoice_id=str(legacy_inv.id),
                invoice_number=legacy_inv.invoice_number,
                salon_id=tenant_id,
                customer_id=str(customer.id),
                amount=500.0,
                payment_method="CASH",
                status="SUCCESSFUL",
                payment_date=datetime.now(timezone.utc),
            ).insert()

            # 6. Partial split: Cash 500 + UPI 400 on Rs. 1,000 bill -> Paid 900, Remaining 100
            appt_partial = await appt_svc.create_frontdesk_appointment(
                salon_id=tenant_id,
                customer_id=str(customer.id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(salon_service.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="SPLIT",
                payment_status="PARTIALLY_PAID",
                paid_amount=900.0,
                total_amount=1000.0,
                payments=[{"method": "CASH", "amount": 500.0}, {"method": "UPI", "amount": 400.0}],
                send_whatsapp=False,
            )
            assert appt_partial.paid_amount == pytest.approx(900.0)
            inv_partial = await Invoice.find_one({"appointment_id": str(appt_partial.id)})
            assert inv_partial is not None
            assert inv_partial.remaining_amount == pytest.approx(100.0)

            dash_after_partial = await compute_salon_payment_summary(tenant_id)
            assert dash_after_partial.today.cash == pytest.approx(1000.0)  # 500 legacy + 500 partial
            assert dash_after_partial.today.upi == pytest.approx(400.0)
            assert dash_after_partial.today.total == pytest.approx(1400.0)

            # Settle remaining 100 via CARD
            settled = await appt_svc.update_payment_status(
                appointment_id=str(appt_partial.id),
                payment_status="PAID",
                payment_type="CARD",
                idempotency_key="settle-card-100",
            )
            assert settled.payment_status == "PAID"
            assert settled.paid_amount == pytest.approx(1000.0)
            assert settled.payment_type == "SPLIT"
            assert {(b.method, b.amount) for b in settled.payment_breakdown} == {
                ("CASH", 500.0),
                ("UPI", 400.0),
                ("CARD", 100.0),
            }

            # 10. Edit split bill -> change breakdown to Cash 700 + UPI 300 (no duplicate/stale payments!)
            edited = await appt_svc.update_frontdesk_appointment(
                appointment_id=str(appt_partial.id),
                salon_id=tenant_id,
                customer_id=str(customer.id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(salon_service.id), "staff_id": str(stylist.id), "price": 1000.0}],
                products=[],
                payment_type="SPLIT",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                payments=[{"method": "CASH", "amount": 700.0}, {"method": "UPI", "amount": 300.0}],
            )
            assert edited.payment_type == "SPLIT"
            active_payments = await Payment.find(
                {"invoice_id": str(inv_partial.id), "is_deleted": False, "status": "SUCCESSFUL"}
            ).to_list()
            assert len(active_payments) == 2
            assert {(p.payment_method, p.amount) for p in active_payments} == {
                ("CASH", 700.0),
                ("UPI", 300.0),
            }

            dash_after_edit = await compute_salon_payment_summary(tenant_id)
            assert dash_after_edit.today.cash == pytest.approx(1200.0)  # 500 legacy + 700 edited
            assert dash_after_edit.today.upi == pytest.approx(300.0)
            assert dash_after_edit.today.card == pytest.approx(0.0)
            assert dash_after_edit.today.total == pytest.approx(1500.0)

            # 11. Refund UPI 300 on split bill -> net UPI = 0, net Cash = 700 (plus 500 legacy = 1200)
            upi_payment = next(p for p in active_payments if p.payment_method == "UPI")
            await billing_svc.record_refund(
                payment_id=str(upi_payment.id),
                amount=300.0,
                reason="UPI partial refund",
            )
            dash_after_refund = await compute_salon_payment_summary(tenant_id)
            assert dash_after_refund.today.cash == pytest.approx(1200.0)
            assert dash_after_refund.today.upi == pytest.approx(0.0)
            assert dash_after_refund.today.total == pytest.approx(1200.0)

            inv_refreshed = await Invoice.get(str(inv_partial.id))
            assert inv_refreshed is not None
            assert inv_refreshed.payment_method == "CASH"
            assert inv_refreshed.payment_breakdown == [
                PaymentBreakdownItem(method="CASH", amount=700.0)
            ]

            earnings_after_refund = await SalonEarningsService().get_report(owner, period="monthly")
            assert earnings_after_refund.summary.refunds == pytest.approx(300.0)
            assert earnings_after_refund.summary.payment_collections.cash == pytest.approx(1200.0)
            assert earnings_after_refund.summary.payment_collections.upi == pytest.approx(0.0)
            assert earnings_after_refund.summary.payment_collections.total == pytest.approx(1200.0)
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_legacy_partial_settlement_reconciles_prior_payments() -> None:
    """
    Fix 1 regression: settling a legacy PARTIALLY_PAID record (paid_amount=400 CASH, 0 Payment docs)
    with UPI 350 + CARD 250 via BOTH BillingService.record_payment and AppointmentService.update_payment_status
    must yield CASH 400 + UPI 350 + CARD 250 = 1000 without losing or duplicating prior payments.
    """
    async def _seed_legacy_partial_raw(db, tid: str, cust_id: str, staff_id: str, svc_id: str, ref: str):
        appt_oid = ObjectId()
        inv_oid = ObjectId()
        bill_oid = ObjectId()
        now = datetime.now(timezone.utc)
        await db["appointments"].insert_one({
            "_id": appt_oid, "tenant_id": tid, "salon_id": tid, "customer_id": cust_id, "staff_id": staff_id,
            "customer_name": "Riya Verma", "customer_phone": "9876500001",
            "start_datetime": now, "end_datetime": now, "status": "COMPLETED",
            "booking_source": "WALK_IN", "payment_type": "CASH", "payment_status": "PARTIALLY_PAID",
            "paid_amount": 400.0, "total_price": 1000.0, "is_deleted": False,
            "services": [{"service_id": svc_id, "name": "Hair Spa", "price": 1000.0, "duration_minutes": 45, "tax_rate": 0.0, "staff_id": staff_id, "staff_name": "Asha Stylist"}],
            "products": [], "tips": [], "tip_amount": 0.0, "status_history": [], "payment_history": [],
            "created_at": now, "updated_at": now,
        })
        await db["bills"].insert_one({
            "_id": bill_oid, "tenant_id": tid, "salon_id": tid, "bill_number": f"B-{ref}", "appointment_id": str(appt_oid),
            "customer_id": cust_id, "customer_name": "Riya Verma", "customer_phone": "9876500001",
            "payment_method": "CASH", "payment_status": "PARTIALLY_PAID", "status": "PARTIALLY_PAID",
            "subtotal": 1000.0, "tax_amount": 0.0, "discount_amount": 0.0, "total_amount": 1000.0,
            "paid_amount": 400.0, "remaining_amount": 600.0,
            "items": [{"item_type": "SERVICE", "item_id": svc_id, "name": "Hair Spa", "quantity": 1, "unit_price": 1000.0, "tax_rate": 0.0, "discount": 0.0, "staff_id": staff_id, "staff_name": "Asha Stylist"}],
            "payment_history": [], "is_deleted": False, "created_at": now, "updated_at": now,
        })
        await db["invoices"].insert_one({
            "_id": inv_oid, "tenant_id": tid, "salon_id": tid, "invoice_number": f"INV-{ref}", "appointment_id": str(appt_oid),
            "customer_id": cust_id, "customer_name": "Riya Verma", "customer_phone": "9876500001",
            "payment_method": "CASH", "payment_status": "PARTIALLY_PAID", "status": "FINALIZED",
            "subtotal": 1000.0, "tax_amount": 0.0, "discount_amount": 0.0, "total_amount": 1000.0,
            "paid_amount": 400.0, "remaining_amount": 600.0,
            "items": [{"item_type": "SERVICE", "item_id": svc_id, "name": "Hair Spa", "quantity": 1, "unit_price": 1000.0, "tax_rate": 0.0, "discount": 0.0, "staff_id": staff_id, "staff_name": "Asha Stylist"}],
            "payment_history": [], "is_deleted": False, "created_at": now, "updated_at": now, "finalized_at": now,
        })
        return str(appt_oid), str(inv_oid), str(bill_oid)

    async def _run() -> None:
        client = AsyncMongoMockClient()
        db_name = f"mychair_legacy_fix1_{ObjectId()}"
        await init_beanie(database=client[db_name], document_models=BEANIE_MODELS)
        db = client[db_name]

        env1 = await _setup_salon_fixtures(commission_pct=10.0)
        env2 = await _setup_salon_fixtures(commission_pct=10.0)
        appt_svc = AppointmentService()
        billing_svc = BillingService()

        # Case A: Settle legacy partial invoice via BillingService.record_payment
        tid1 = env1["tenant_id"]
        owner1 = env1["owner"]
        tenant_context.set_tenant_id(tid1)
        tenant_context.set_user_id(str(owner1.id))
        try:
            a1_id, i1_id, b1_id = await _seed_legacy_partial_raw(
                db, tid1, str(env1["customer"].id), str(env1["stylist"].id), str(env1["service"].id), "REC"
            )
            await billing_svc.record_payment(
                invoice_id=i1_id,
                payment_method="SPLIT",
                payments=[{"method": "UPI", "amount": 350.0}, {"method": "CARD", "amount": 250.0}],
                idempotency_key="fix1-rec-1",
            )
            inv1 = await Invoice.get(i1_id)
            appt1 = await Appointment.get(a1_id)
            bill1 = await Bill.get(b1_id)
            assert inv1 is not None and appt1 is not None and bill1 is not None
            assert inv1.payment_method == "SPLIT"
            assert appt1.payment_type == "SPLIT"
            assert bill1.payment_method == "SPLIT"
            assert {(b.method, b.amount) for b in inv1.payment_breakdown} == {("CASH", 400.0), ("UPI", 350.0), ("CARD", 250.0)}
            assert {(b.method, b.amount) for b in appt1.payment_breakdown} == {("CASH", 400.0), ("UPI", 350.0), ("CARD", 250.0)}
            assert {(b.method, b.amount) for b in bill1.payment_breakdown} == {("CASH", 400.0), ("UPI", 350.0), ("CARD", 250.0)}

            pmts1 = await Payment.find({"invoice_id": i1_id, "is_deleted": False}).to_list()
            assert len(pmts1) == 3  # 1 backfilled CASH 400 + UPI 350 + CARD 250

            dash1 = await compute_salon_payment_summary(tid1)
            assert dash1.today.cash == pytest.approx(400.0)
            assert dash1.today.upi == pytest.approx(350.0)
            assert dash1.today.card == pytest.approx(250.0)
            assert dash1.today.total == pytest.approx(1000.0)

            earn1 = await SalonEarningsService().get_report(owner1, period="monthly")
            assert earn1.summary.payment_collections.cash == pytest.approx(400.0)
            assert earn1.summary.payment_collections.upi == pytest.approx(350.0)
            assert earn1.summary.payment_collections.card == pytest.approx(250.0)
            assert earn1.summary.payment_collections.total == pytest.approx(1000.0)
        finally:
            tenant_context.clear_context()

        # Case B: Settle legacy partial invoice via AppointmentService.update_payment_status + verify modern partial does NOT duplicate backfill
        tid2 = env2["tenant_id"]
        owner2 = env2["owner"]
        tenant_context.set_tenant_id(tid2)
        tenant_context.set_user_id(str(owner2.id))
        try:
            a2_id, i2_id, b2_id = await _seed_legacy_partial_raw(
                db, tid2, str(env2["customer"].id), str(env2["stylist"].id), str(env2["service"].id), "UPD"
            )
            await appt_svc.update_payment_status(
                appointment_id=a2_id,
                payment_status="PAID",
                payment_type="SPLIT",
                payments=[{"method": "UPI", "amount": 350.0}, {"method": "CARD", "amount": 250.0}],
                idempotency_key="fix1-upd-1",
            )
            inv2 = await Invoice.get(i2_id)
            appt2 = await Appointment.get(a2_id)
            bill2 = await Bill.get(b2_id)
            assert inv2 is not None and appt2 is not None and bill2 is not None
            assert inv2.payment_method == "SPLIT"
            assert {(b.method, b.amount) for b in inv2.payment_breakdown} == {("CASH", 400.0), ("UPI", 350.0), ("CARD", 250.0)}
            assert {(b.method, b.amount) for b in appt2.payment_breakdown} == {("CASH", 400.0), ("UPI", 350.0), ("CARD", 250.0)}
            assert {(b.method, b.amount) for b in bill2.payment_breakdown} == {("CASH", 400.0), ("UPI", 350.0), ("CARD", 250.0)}

            pmts2 = await Payment.find({"invoice_id": i2_id, "is_deleted": False}).to_list()
            assert len(pmts2) == 3

            # Modern partial bill ALREADY has CASH 400 in Payment ledger -> settle remaining 600 must NOT duplicate CASH 400
            modern_appt = await appt_svc.create_frontdesk_appointment(
                salon_id=tid2,
                customer_id=str(env2["customer"].id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(env2["salon_service"].id), "staff_id": str(env2["stylist"].id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PARTIALLY_PAID",
                paid_amount=400.0,
                total_amount=1000.0,
                send_whatsapp=False,
            )
            modern_inv = await Invoice.find_one({"appointment_id": str(modern_appt.id)})
            assert modern_inv is not None
            await billing_svc.record_payment(
                invoice_id=str(modern_inv.id),
                payment_method="SPLIT",
                payments=[{"method": "UPI", "amount": 350.0}, {"method": "CARD", "amount": 250.0}],
            )
            modern_pmts = await Payment.find({"invoice_id": str(modern_inv.id), "is_deleted": False}).to_list()
            assert len(modern_pmts) == 3
            assert sum(p.amount for p in modern_pmts) == pytest.approx(1000.0)
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_refund_method_normalization_and_100pct_refund_reporting() -> None:
    """
    Fix 2 & Fix 3 regressions:
    - Full refund of 1 split method normalizes Invoice/Appointment/Bill payment_method from SPLIT to surviving method.
    - 100% refund of all split methods reports revenue=0, collections=0, incentives=0, and refunds=1000.
    """
    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_salon_fixtures(commission_pct=10.0)
        tid = env["tenant_id"]
        owner = env["owner"]
        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        billing_svc = BillingService()
        try:
            appt = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(env["customer"].id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                products=[],
                payment_type="SPLIT",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                payments=[{"method": "CASH", "amount": 500.0}, {"method": "UPI", "amount": 500.0}],
                send_whatsapp=False,
            )
            inv = await Invoice.find_one({"appointment_id": str(appt.id)})
            bill = await Bill.find_one({"appointment_id": str(appt.id)})
            assert inv is not None and bill is not None
            pmts = await Payment.find({"invoice_id": str(inv.id), "is_deleted": False}).to_list()
            cash_p = next(p for p in pmts if p.payment_method == "CASH")
            upi_p = next(p for p in pmts if p.payment_method == "UPI")

            # Fix 3: Full refund of CASH 500 -> only UPI 500 remains; method normalized to UPI
            await billing_svc.record_refund(str(cash_p.id), 500.0, "Refund cash leg")
            inv_mid = await Invoice.get(str(inv.id))
            appt_mid = await Appointment.get(str(appt.id))
            bill_mid = await Bill.get(str(bill.id))
            assert inv_mid is not None and appt_mid is not None and bill_mid is not None
            assert inv_mid.payment_method == "UPI"
            assert appt_mid.payment_type == "UPI"
            assert bill_mid.payment_method == "UPI"
            assert inv_mid.payment_breakdown == [PaymentBreakdownItem(method="UPI", amount=500.0)]
            all_pmts_mid = await Payment.find({"invoice_id": str(inv.id), "is_deleted": False}).to_list()
            assert len(all_pmts_mid) == 2  # Historical refunded CASH row preserved

            earn_mid = await SalonEarningsService().get_report(owner, period="monthly")
            assert earn_mid.summary.total_revenue == pytest.approx(500.0)
            assert earn_mid.summary.refunds == pytest.approx(500.0)
            assert earn_mid.summary.staff_incentives == pytest.approx(50.0)
            assert earn_mid.summary.payment_collections.cash == pytest.approx(0.0)
            assert earn_mid.summary.payment_collections.upi == pytest.approx(500.0)

            # Fix 2: Full refund of remaining UPI 500 -> net revenue=0, collections=0, incentives=0, refunds=1000
            await billing_svc.record_refund(str(upi_p.id), 500.0, "Refund remaining upi leg")
            dash_zero = await compute_salon_payment_summary(tid)
            assert dash_zero.today.total == pytest.approx(0.0)

            earn_zero = await SalonEarningsService().get_report(owner, period="monthly")
            assert earn_zero.summary.total_revenue == pytest.approx(0.0)
            assert earn_zero.summary.refunds == pytest.approx(1000.0)
            assert earn_zero.summary.staff_incentives == pytest.approx(0.0)
            assert earn_zero.summary.payment_collections.total == pytest.approx(0.0)
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_idempotency_replay_notifications_and_response_consistency() -> None:
    """
    Fix 5 & Fix 6 regressions:
    - Replaying POST /billing/invoices/{id}/payments with same idempotency_key does not create
      duplicate payments or duplicate Payment Success notifications, and returns consistent
      PaymentRecordResponse fields (including multi-leg `payments` list and `idempotent_replay`).
    - Duplicate-key lock contention recovers original records safely without breaking legacy None keys.
    """
    async def _run() -> None:
        from unittest.mock import AsyncMock
        from app.models.idempotency import IdempotencyRecord

        await _init_mock_db()
        env = await _setup_salon_fixtures(commission_pct=10.0)
        tid = env["tenant_id"]
        owner = env["owner"]
        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        try:
            # Create a PENDING appointment + invoice cleanly (and another with idempotency_key=None)
            pending_appt = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(env["customer"].id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PENDING",
                paid_amount=0.0,
                total_amount=1000.0,
                send_whatsapp=False,
            )
            pending_inv = await Invoice.find_one({"appointment_id": str(pending_appt.id)})
            assert pending_inv is not None

            notif_spy = AsyncMock(return_value=[])
            with patch("app.api.v1.endpoints.billing.notification_service._tenant_users_for_roles", AsyncMock(return_value=[owner])), \
                 patch("app.api.v1.endpoints.billing.notification_service.create_event_notifications", notif_spy):
                first_res = await record_invoice_payment(
                    id=str(pending_inv.id),
                    payload=PaymentCreate(
                        payment_method="SPLIT",
                        payments=[{"method": "CASH", "amount": 400.0}, {"method": "UPI", "amount": 600.0}],
                        idempotency_key="api-split-replay-1",
                    ),
                    current_user=owner,
                )
                second_res = await record_invoice_payment(
                    id=str(pending_inv.id),
                    payload=PaymentCreate(
                        payment_method="SPLIT",
                        payments=[{"method": "CASH", "amount": 400.0}, {"method": "UPI", "amount": 600.0}],
                        idempotency_key="api-split-replay-1",
                    ),
                    current_user=owner,
                )

            # Exactly 1 notification sent (replay suppressed)
            assert notif_spy.await_count == 1
            assert first_res.idempotent_replay is False
            assert second_res.idempotent_replay is True
            assert first_res.id == second_res.id
            assert first_res.amount == second_res.amount == pytest.approx(400.0)
            assert first_res.payment_method == second_res.payment_method == "CASH"
            assert first_res.total_paid_in_request == second_res.total_paid_in_request == pytest.approx(1000.0)
            assert first_res.is_split_payment is True and second_res.is_split_payment is True
            assert len(first_res.payments) == 2 and len(second_res.payments) == 2
            assert [str(p.id) for p in first_res.payments] == [str(p.id) for p in second_res.payments]

            pmts = await Payment.find({"invoice_id": str(pending_inv.id), "is_deleted": False}).to_list()
            assert len(pmts) == 2

            # Verify unique IdempotencyRecord exists and historical None-key appointments co-exist
            lock_doc = await IdempotencyRecord.find_one(
                {"scope_key": f"invoice_payment:{pending_inv.id}:api-split-replay-1"}
            )
            assert lock_doc is not None and lock_doc.status == "COMPLETED"
            extra_appt = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(env["customer"].id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PAID",
                paid_amount=1000.0,
                total_amount=1000.0,
                send_whatsapp=False,
            )
            assert extra_appt.id != pending_appt.id
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())
