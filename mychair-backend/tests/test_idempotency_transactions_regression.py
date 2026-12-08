"""
Regression tests for IdempotencyRecord database uniqueness, lease-based stale recovery,
fencing protection, MongoDB session propagation, and post-commit external notifications.

Note: These automated tests run against Beanie + mongomock_motor unless a real MongoDB
replica-set URI is provided externally. Real multi-document ACID rollbacks and wire-level
WriteConflict behavior require verification against an actual MongoDB replica set.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

from beanie import init_beanie
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient
from pymongo.errors import DuplicateKeyError
import pytest

from app.core import tenant_context
from app.core.exceptions import IdempotencyConflictException
from app.db import connection as db_conn
from app.db.connection import BEANIE_MODELS, optional_mongo_transaction
from app.models.appointment import Appointment
from app.models.bill import Bill
from app.models.billing import Invoice, InvoiceItem, Payment
from app.models.customer import Customer
from app.models.idempotency import (
    IdempotencyRecord,
    acquire_idempotency_lock,
    complete_idempotency_lock,
    release_idempotency_lock,
)
from app.models.inventory import InventoryTransaction, ProductInventory
from app.models.product import Product
from app.models.salon import Salon
from app.models.salon_product import SalonProduct
from app.models.salon_service import SalonService
from app.models.service import Service
from app.models.tenant import Tenant
from app.models.tip import StaffTip
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.billing import BillingService


async def _init_mock_db() -> Any:
    client = AsyncMongoMockClient()
    db = client[f"idempotency_reg_{ObjectId()}"]
    await init_beanie(database=db, document_models=BEANIE_MODELS)
    return db


async def _setup_fixtures() -> Dict[str, Any]:
    salon_oid = ObjectId()
    tid = str(salon_oid)

    tenant = Tenant(
        id=salon_oid,
        name="Audit Salon",
        slug=f"audit-{tid[-6:]}",
        owner_email=f"owner-{tid[-6:]}@test.com",
        timezone="Asia/Kolkata",
        currency="INR",
    )
    await tenant.insert()

    salon = Salon(
        id=salon_oid,
        tenant_id=tid,
        name="Audit Salon",
        phone="9876500001",
        address={"city": "Bengaluru"},
        timezone="Asia/Kolkata",
    )
    await salon.insert()

    owner = User(
        tenant_id=tid,
        role="salon_owner",
        email="owner@test.com",
        hashed_password="x",
        first_name="Owner",
        last_name="One",
        is_active=True,
    )
    await owner.insert()

    stylist = User(
        tenant_id=tid,
        role="employee",
        email="stylist@test.com",
        hashed_password="x",
        first_name="Stylist",
        last_name="One",
        is_active=True,
        incentive_base=True,
        service_incentive_percent=10.0,
        product_incentive_percent=5.0,
    )
    await stylist.insert()

    customer = Customer(
        tenant_id=tid,
        first_name="Asha",
        last_name="Verma",
        phone="9876543210",
    )
    await customer.insert()

    service = Service(
        tenant_id=tid,
        name="Signature Cut",
        category="Hair",
        price=1000.0,
        duration_minutes=45,
        tax_rate=0.0,
    )
    await service.insert()

    salon_service = SalonService(
        tenant_id=tid,
        salon_id=tid,
        service_id=str(service.id),
        price=1000.0,
    )
    await salon_service.insert()

    product = Product(
        tenant_id=tid,
        name="Argan Serum",
        price=500.0,
        tax_rate=0.0,
    )
    await product.insert()

    salon_product = SalonProduct(
        tenant_id=tid,
        salon_id=tid,
        product_id=str(product.id),
        price=500.0,
        product_type="SELLING",
        status="ACTIVE",
    )
    await salon_product.insert()

    return {
        "tenant_id": tid,
        "owner": owner,
        "stylist": stylist,
        "customer": customer,
        "service": service,
        "salon_service": salon_service,
        "product": product,
        "salon_product": salon_product,
    }


def test_1_idempotency_record_unique_index_and_historical_null_safety() -> None:
    """
    1. IdempotencyRecord must register an actual MongoDB unique index via Settings.indexes,
       reject duplicate scope_key inserts with DuplicateKeyError, and keep historical null
       idempotency_key documents on Appointment and Payment unaffected.
    """

    async def _run() -> None:
        await _init_mock_db()

        col = IdempotencyRecord.get_pymongo_collection()
        idx_info = await col.index_information()
        assert "uq_idempotency_scope_key" in idx_info
        assert idx_info["uq_idempotency_scope_key"].get("unique") is True
        assert list(idx_info["uq_idempotency_scope_key"]["key"]) == [("scope_key", 1)]

        pmt_idx = await Payment.get_pymongo_collection().index_information()
        assert "idx_payments_invoice_idempotency_key" in pmt_idx

        first = IdempotencyRecord(scope_key="invoice_payment:inv-1:k1", operation="record_payment")
        await first.insert()

        second = IdempotencyRecord(scope_key="invoice_payment:inv-1:k1", operation="record_payment")
        with pytest.raises(DuplicateKeyError):
            await second.insert()

        # Historical appointments & payments with idempotency_key=None still coexist safely
        now = datetime.now(timezone.utc)
        for idx in range(2):
            a = Appointment(
                tenant_id="t1",
                salon_id="s1",
                customer_id=f"c{idx}",
                staff_id="st1",
                appointment_date="2026-01-01",
                appointment_time="10:00",
                start_datetime=now,
                end_datetime=now + timedelta(minutes=30),
                services=[],
                idempotency_key=None,
            )
            await a.insert()
            p = Payment(
                tenant_id="t1",
                salon_id="s1",
                invoice_id=f"i{idx}",
                amount=100.0,
                payment_method="CASH",
                idempotency_key=None,
            )
            await p.insert()

        assert await Appointment.count() == 2
        assert await Payment.count() == 2

    asyncio.run(_run())


def test_2_simultaneous_requests_same_key_never_duplicate_payments_or_bookings() -> None:
    """
    2. Two simultaneous requests with the same idempotency_key across record_payment_detailed,
       create_frontdesk_appointment, and update_payment_status commit at most once; duplicate
       concurrent callers receive either completed replay or HTTP 409 IdempotencyConflictException.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        billing_svc = BillingService()

        try:
            # (a) Concurrent create_frontdesk_appointment with identical idempotency_key
            res_appts = await asyncio.gather(
                appt_svc.create_frontdesk_appointment(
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
                    idempotency_key="conc-fd-1",
                    send_whatsapp=False,
                ),
                appt_svc.create_frontdesk_appointment(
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
                    idempotency_key="conc-fd-1",
                    send_whatsapp=False,
                ),
                return_exceptions=True,
            )
            valid_appts = [r for r in res_appts if isinstance(r, Appointment)]
            errs = [r for r in res_appts if isinstance(r, Exception)]
            assert len(valid_appts) >= 1
            assert all(isinstance(e, IdempotencyConflictException) for e in errs)
            assert await Appointment.find({"salon_id": tid, "is_deleted": False}).count() == 1
            assert await Invoice.find({"salon_id": tid, "is_deleted": False}).count() == 1
            assert await Payment.find({"salon_id": tid, "is_deleted": False}).count() == 2

            # (b) Concurrent record_payment_detailed on PENDING invoice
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

            pay_res = await asyncio.gather(
                billing_svc.record_payment_detailed(
                    str(pending_inv.id),
                    payments=[{"method": "CASH", "amount": 400.0}, {"method": "UPI", "amount": 600.0}],
                    idempotency_key="conc-pay-1",
                ),
                billing_svc.record_payment_detailed(
                    str(pending_inv.id),
                    payments=[{"method": "CASH", "amount": 400.0}, {"method": "UPI", "amount": 600.0}],
                    idempotency_key="conc-pay-1",
                ),
                return_exceptions=True,
            )
            pay_oks = [r for r in pay_res if not isinstance(r, Exception)]
            pay_errs = [r for r in pay_res if isinstance(r, Exception)]
            assert len(pay_oks) >= 1
            assert all(isinstance(e, IdempotencyConflictException) for e in pay_errs)
            inv_pmts = await Payment.find({"invoice_id": str(pending_inv.id), "is_deleted": False}).to_list()
            assert len(inv_pmts) == 2
            refreshed_inv = await Invoice.get(pending_inv.id)
            assert refreshed_inv.paid_amount == pytest.approx(1000.0)

            # (c) Concurrent update_payment_status on another PENDING appointment
            pending_appt2 = await appt_svc.create_frontdesk_appointment(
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
            upd_res = await asyncio.gather(
                appt_svc.update_payment_status(
                    str(pending_appt2.id),
                    payment_status="PAID",
                    payment_type="SPLIT",
                    payments=[{"method": "UPI", "amount": 700.0}, {"method": "CARD", "amount": 300.0}],
                    idempotency_key="conc-upd-1",
                ),
                appt_svc.update_payment_status(
                    str(pending_appt2.id),
                    payment_status="PAID",
                    payment_type="SPLIT",
                    payments=[{"method": "UPI", "amount": 700.0}, {"method": "CARD", "amount": 300.0}],
                    idempotency_key="conc-upd-1",
                ),
                return_exceptions=True,
            )
            upd_oks = [r for r in upd_res if isinstance(r, Appointment)]
            upd_errs = [r for r in upd_res if isinstance(r, Exception)]
            assert len(upd_oks) >= 1
            assert all(isinstance(e, IdempotencyConflictException) for e in upd_errs)
            inv2 = await Invoice.find_one({"appointment_id": str(pending_appt2.id)})
            assert inv2 is not None and inv2.paid_amount == pytest.approx(1000.0)
            pmts2 = await Payment.find({"invoice_id": str(inv2.id), "is_deleted": False}).to_list()
            assert len(pmts2) == 2
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_3_in_progress_lock_blocks_second_caller_with_409_across_all_entrypoints() -> None:
    """
    3. An active unexpired IN_PROGRESS lock never allows a second request to proceed without
       lock ownership and never returns an unpaid Appointment as if payment succeeded.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        billing_svc = BillingService()

        try:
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

            # Seed active unexpired IN_PROGRESS locks (simulating an in-flight worker taking > wait_seconds)
            future_dt = datetime.now(timezone.utc) + timedelta(seconds=30)
            future_epoch = time.time() + 30.0
            for scope_key, op in [
                (f"invoice_payment:{pending_inv.id}:busy-pay", "record_payment"),
                (f"frontdesk_appt:{tid}:busy-fd", "create_frontdesk_appointment"),
                (f"appt_payment:{pending_appt.id}:busy-upd", "update_payment_status"),
            ]:
                await IdempotencyRecord(
                    scope_key=scope_key,
                    operation=op,
                    status="IN_PROGRESS",
                    lease_expires_at=future_dt,
                    lease_expires_at_epoch=future_epoch,
                ).insert()

            async def _short_wait_acquire(**kw: Any) -> Any:
                kw["wait_seconds"] = 0.05
                return await acquire_idempotency_lock(**kw)

            with patch("app.services.billing.acquire_idempotency_lock", new=_short_wait_acquire):
                with pytest.raises(IdempotencyConflictException) as exc_pay:
                    await billing_svc.record_payment_detailed(
                        str(pending_inv.id),
                        payments=[{"method": "CASH", "amount": 500.0}, {"method": "UPI", "amount": 500.0}],
                        idempotency_key="busy-pay",
                    )
                assert exc_pay.value.status_code == 409
                assert "Retry-After" in (exc_pay.value.headers or {})

            assert await Payment.find({"invoice_id": str(pending_inv.id), "is_deleted": False}).count() == 0

            with patch("app.services.appointment.acquire_idempotency_lock", new=_short_wait_acquire):
                with pytest.raises(IdempotencyConflictException) as exc_fd:
                    await appt_svc.create_frontdesk_appointment(
                        salon_id=tid,
                        customer_id=str(env["customer"].id),
                        start_datetime=datetime.now(timezone.utc),
                        services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                        products=[],
                        payment_type="CASH",
                        payment_status="PAID",
                        paid_amount=1000.0,
                        total_amount=1000.0,
                        idempotency_key="busy-fd",
                        send_whatsapp=False,
                    )
                assert exc_fd.value.status_code == 409
                assert await Appointment.find({"salon_id": tid, "is_deleted": False}).count() == 1

                # Critically: update_payment_status must raise 409, NEVER return the unpaid appointment
                with pytest.raises(IdempotencyConflictException) as exc_upd:
                    await appt_svc.update_payment_status(
                        str(pending_appt.id),
                        payment_status="PAID",
                        payment_type="CASH",
                        idempotency_key="busy-upd",
                    )
                assert exc_upd.value.status_code == 409
                still_pending = await Appointment.get(pending_appt.id)
                assert still_pending.payment_status == "PENDING"
                assert still_pending.paid_amount == 0.0
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_4_completed_retry_returns_original_result_without_mutation() -> None:
    """
    4. Retrying with a completed idempotency key returns the exact original result without
       mutating DB totals or creating extra ledger entries.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        billing_svc = BillingService()

        try:
            a1 = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(env["customer"].id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PENDING",
                paid_amount=0.0,
                total_amount=1000.0,
                idempotency_key="done-fd-1",
                send_whatsapp=False,
            )
            a1_replay = await appt_svc.create_frontdesk_appointment(
                salon_id=tid,
                customer_id=str(env["customer"].id),
                start_datetime=datetime.now(timezone.utc),
                services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                products=[],
                payment_type="CASH",
                payment_status="PENDING",
                paid_amount=0.0,
                total_amount=1000.0,
                idempotency_key="done-fd-1",
                send_whatsapp=False,
            )
            assert str(a1.id) == str(a1_replay.id)

            inv = await Invoice.find_one({"appointment_id": str(a1.id)})
            assert inv is not None
            pmts1, inv1, rep1 = await billing_svc.record_payment_detailed(
                str(inv.id),
                payments=[{"method": "CASH", "amount": 400.0}, {"method": "UPI", "amount": 600.0}],
                idempotency_key="done-pay-1",
            )
            pmts2, inv2, rep2 = await billing_svc.record_payment_detailed(
                str(inv.id),
                payments=[{"method": "CASH", "amount": 400.0}, {"method": "UPI", "amount": 600.0}],
                idempotency_key="done-pay-1",
            )
            assert rep1 is False and rep2 is True
            assert [str(p.id) for p in pmts1] == [str(p.id) for p in pmts2]
            assert inv1.paid_amount == inv2.paid_amount == pytest.approx(1000.0)
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_5_stale_lock_cas_takeover_and_old_worker_fencing() -> None:
    """
    5. Expired IN_PROGRESS lock supports atomic CAS takeover; concurrent reclaimers see at most
       one winner; evicted old worker cannot complete or delete the new owner's lock.
    """

    async def _run() -> None:
        await _init_mock_db()

        worker_a, existing_a = await acquire_idempotency_lock(
            scope_key="stale:cas:1",
            operation="record_payment",
            lease_seconds=0.05,
        )
        assert worker_a is not None and existing_a is None
        old_token = worker_a.owner_token

        # Wait for lease to expire
        await asyncio.sleep(0.08)

        # Two reclaimers race via atomic CAS takeover
        r1, r2 = await asyncio.gather(
            acquire_idempotency_lock(scope_key="stale:cas:1", operation="record_payment", wait_seconds=0.0, lease_seconds=30.0),
            acquire_idempotency_lock(scope_key="stale:cas:1", operation="record_payment", wait_seconds=0.0, lease_seconds=30.0),
            return_exceptions=True,
        )
        winners = [r[0] for r in (r1, r2) if isinstance(r, tuple) and r[0] is not None]
        conflicts = [r for r in (r1, r2) if isinstance(r, IdempotencyConflictException)]
        assert len(winners) == 1
        assert len(conflicts) == 1

        worker_b = winners[0]
        assert worker_b.owner_token != old_token
        assert worker_b.attempt_count == 2

        # Old evicted Worker A tries to release -> must NOT delete Worker B's lock
        await release_idempotency_lock(worker_a)
        still_there = await IdempotencyRecord.find_one({"scope_key": "stale:cas:1"})
        assert still_there is not None and still_there.owner_token == worker_b.owner_token

        # Old evicted Worker A tries to complete -> must fail with IdempotencyConflictException
        with pytest.raises(IdempotencyConflictException):
            await complete_idempotency_lock(worker_a, resource_id="inv-1", result_ids=["p-dup"])

        # Worker B completes cleanly
        await complete_idempotency_lock(worker_b, resource_id="inv-1", result_ids=["p-real"])
        completed = await IdempotencyRecord.find_one({"scope_key": "stale:cas:1"})
        assert completed is not None
        assert completed.status == "COMPLETED"
        assert completed.result_ids == ["p-real"]

    asyncio.run(_run())


def test_6_crashed_operation_recovers_committed_result_and_never_duplicates() -> None:
    """
    6a. Crash AFTER committing payment on standalone/non-tx path BEFORE complete_idempotency_lock:
        stale lock recovery detects committed Payment/Appointment records, promotes the lock to
        COMPLETED, and returns original result without duplicate payment.
    6b. Crash BEFORE committing any Payment + expired lease: retry reclaims lock via CAS and
        executes payment once cleanly.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()
        billing_svc = BillingService()

        try:
            # --- Case 6a: Committed payments already written, lock stuck expired as IN_PROGRESS ---
            appt_a = await appt_svc.create_frontdesk_appointment(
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
            inv_a = await Invoice.find_one({"appointment_id": str(appt_a.id)})
            assert inv_a is not None

            # Record payment with lock completion suppressed to simulate crash in commit->complete gap
            with patch("app.services.billing.complete_idempotency_lock", new=AsyncMock()):
                pmts_committed, _, _ = await billing_svc.record_payment_detailed(
                    str(inv_a.id),
                    payments=[{"method": "CASH", "amount": 500.0}, {"method": "UPI", "amount": 500.0}],
                    idempotency_key="crash-after-commit",
                )
            assert len(pmts_committed) == 2

            # Age lock lease to expired
            stuck_lock = await IdempotencyRecord.find_one(
                {"scope_key": f"invoice_payment:{inv_a.id}:crash-after-commit"}
            )
            assert stuck_lock is not None and stuck_lock.status == "IN_PROGRESS"
            stuck_lock.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=60)
            stuck_lock.lease_expires_at_epoch = time.time() - 60.0
            await stuck_lock.save()

            # Retry recovers original committed records without duplicating Payment
            pmts_retry, inv_retry, was_replayed = await billing_svc.record_payment_detailed(
                str(inv_a.id),
                payments=[{"method": "CASH", "amount": 500.0}, {"method": "UPI", "amount": 500.0}],
                idempotency_key="crash-after-commit",
            )
            assert was_replayed is True
            assert [str(p.id) for p in pmts_retry] == [str(p.id) for p in pmts_committed]
            assert inv_retry.paid_amount == pytest.approx(1000.0)
            assert await Payment.find({"invoice_id": str(inv_a.id), "is_deleted": False}).count() == 2

            promoted = await IdempotencyRecord.find_one(
                {"scope_key": f"invoice_payment:{inv_a.id}:crash-after-commit"}
            )
            assert promoted is not None and promoted.status == "COMPLETED"

            # --- Case 6b: Crash BEFORE writing any payment, expired lock left IN_PROGRESS ---
            appt_b = await appt_svc.create_frontdesk_appointment(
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
            inv_b = await Invoice.find_one({"appointment_id": str(appt_b.id)})
            assert inv_b is not None

            await IdempotencyRecord(
                scope_key=f"invoice_payment:{inv_b.id}:crash-before-write",
                operation="record_payment",
                status="IN_PROGRESS",
                lease_expires_at=datetime.now(timezone.utc) - timedelta(seconds=60),
                lease_expires_at_epoch=time.time() - 60.0,
            ).insert()

            pmts_recovered, inv_b_after, replayed_b = await billing_svc.record_payment_detailed(
                str(inv_b.id),
                payments=[{"method": "CASH", "amount": 600.0}, {"method": "CARD", "amount": 400.0}],
                idempotency_key="crash-before-write",
            )
            assert replayed_b is False
            assert len(pmts_recovered) == 2
            assert inv_b_after.paid_amount == pytest.approx(1000.0)
            completed_b = await IdempotencyRecord.find_one(
                {"scope_key": f"invoice_payment:{inv_b.id}:crash-before-write"}
            )
            assert completed_b is not None and completed_b.status == "COMPLETED"
            assert completed_b.attempt_count == 2
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_7_transaction_failure_semantics_and_standalone_warning(caplog: pytest.LogCaptureFixture) -> None:
    """
    7. Verifies replica-set optional_mongo_transaction opens session & aborts on error,
       standalone topology logs explicit warning and yields None, and billing failures
       release the IN_PROGRESS lock and never fire post-commit WhatsApp or stock alerts.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()

        # Verify replica-set vs standalone optional_mongo_transaction behavior
        fake_tx_ctx = MagicMock()
        fake_tx_ctx.__aenter__ = AsyncMock(return_value=None)
        fake_tx_ctx.__aexit__ = AsyncMock(return_value=False)

        fake_session = MagicMock()
        fake_session.start_transaction = MagicMock(return_value=fake_tx_ctx)
        fake_session_ctx = MagicMock()
        fake_session_ctx.__aenter__ = AsyncMock(return_value=fake_session)
        fake_session_ctx.__aexit__ = AsyncMock(return_value=False)

        fake_client = MagicMock()
        fake_client.topology_description.topology_type_name = "ReplicaSetWithPrimary"
        fake_client.start_session = AsyncMock(return_value=fake_session_ctx)

        with patch.object(db_conn, "_db_initialized", True), patch.object(db_conn, "_mongo_client", fake_client):
            with pytest.raises(RuntimeError, match="boom"):
                async with optional_mongo_transaction() as sess:
                    assert sess is fake_session
                    raise RuntimeError("boom")
            fake_session.start_transaction.assert_called_once()
            # Ensure exception flowed to __aexit__ so Motor aborts the transaction
            assert fake_tx_ctx.__aexit__.await_args.args[0] is RuntimeError

            # Verify MongoDB WriteConflict (code 112 / TransientTransactionError) aborts tx & maps to HTTP 409
            from pymongo.errors import OperationFailure
            write_conflict_exc = OperationFailure(
                "WriteConflict error",
                code=112,
                details={"code": 112, "codeName": "WriteConflict", "errorLabels": ["TransientTransactionError"]},
            )
            fake_session.start_transaction.reset_mock()
            fake_tx_ctx.__aexit__.reset_mock()
            with pytest.raises(IdempotencyConflictException) as wc_err:
                async with optional_mongo_transaction() as sess:
                    assert sess is fake_session
                    raise write_conflict_exc
            assert wc_err.value.status_code == 409
            assert "Retry-After" in (wc_err.value.headers or {})
            assert fake_tx_ctx.__aexit__.await_args.args[0] is OperationFailure

        standalone_client = MagicMock()
        standalone_client.topology_description.topology_type_name = "Single"
        with caplog.at_level(logging.WARNING), \
             patch.object(db_conn, "_db_initialized", True), \
             patch.object(db_conn, "_mongo_client", standalone_client):
            async with optional_mongo_transaction() as sess:
                assert sess is None
        assert any("does not support multi-document ACID transactions" in m for m in caplog.messages)

        # Verify failed create_frontdesk_appointment releases lock & suppresses WhatsApp/alerts
        wa_spy = AsyncMock()
        alert_spy = AsyncMock()
        try:
            with patch.object(appt_svc.billing_service, "create_invoice_from_appointment", AsyncMock(side_effect=RuntimeError("Invoice failure"))), \
                 patch.object(appt_svc.billing_service, "_dispatch_billing_whatsapp", wa_spy), \
                 patch("app.services.inventory.notification_service.create_business_alert", alert_spy):
                with pytest.raises(RuntimeError, match="Invoice failure"):
                    await appt_svc.create_frontdesk_appointment(
                        salon_id=tid,
                        customer_id=str(env["customer"].id),
                        start_datetime=datetime.now(timezone.utc),
                        services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                        products=[{"salon_product_id": str(env["salon_product"].id), "product_id": str(env["product"].id), "staff_id": str(env["stylist"].id), "price": 500.0, "quantity": 1}],
                        payment_type="CASH",
                        payment_status="PAID",
                        paid_amount=1500.0,
                        total_amount=1500.0,
                        idempotency_key="tx-fail-lock-release",
                        send_whatsapp=True,
                    )

            wa_spy.assert_not_awaited()
            alert_spy.assert_not_awaited()
            assert await IdempotencyRecord.find_one({"scope_key": f"frontdesk_appt:{tid}:tx-fail-lock-release"}) is None
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_8_every_transactional_db_operation_propagates_session() -> None:
    """
    8. Runtime spy over all Beanie Document query/write methods and IdempotencyRecord CAS
       inside active transactions verifying ZERO DB operations omit `session`.
    """

    async def _run() -> None:
        from beanie import Document

        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))

        sentinel_session = object()
        tx_depth = {"count": 0}
        missing_session_calls: List[str] = []

        @asynccontextmanager
        async def _spy_tx():
            tx_depth["count"] += 1
            try:
                yield sentinel_session
            finally:
                tx_depth["count"] -= 1

        import inspect
        orig_find = Document.find.__func__
        orig_find_one = Document.find_one.__func__
        orig_insert = Document.insert
        orig_save = Document.save
        idem_col = IdempotencyRecord.get_pymongo_collection()
        orig_find_one_and_update = idem_col.find_one_and_update

        @classmethod
        def _wrapped_find(cls, *args: Any, **kwargs: Any) -> Any:
            if tx_depth["count"] > 0:
                if kwargs.get("session") is not sentinel_session:
                    missing_session_calls.append(f"{cls.__name__}.find")
                kwargs.pop("session", None)
            return orig_find(cls, *args, **kwargs)

        @classmethod
        def _wrapped_find_one(cls, *args: Any, **kwargs: Any) -> Any:
            if tx_depth["count"] > 0:
                caller_files = [frame.filename for frame in inspect.stack()[:4]]
                is_beanie_internal = any("beanie/odm/documents.py" in fp for fp in caller_files)
                if not is_beanie_internal and kwargs.get("session") is not sentinel_session:
                    missing_session_calls.append(f"{cls.__name__}.find_one")
                kwargs.pop("session", None)
            return orig_find_one(cls, *args, **kwargs)

        async def _wrapped_insert(self, *args: Any, **kwargs: Any) -> Any:
            if tx_depth["count"] > 0:
                if kwargs.get("session") is not sentinel_session:
                    missing_session_calls.append(f"{self.__class__.__name__}.insert")
                kwargs.pop("session", None)
            return await orig_insert(self, *args, **kwargs)

        async def _wrapped_save(self, *args: Any, **kwargs: Any) -> Any:
            if tx_depth["count"] > 0:
                if kwargs.get("session") is not sentinel_session:
                    missing_session_calls.append(f"{self.__class__.__name__}.save")
                kwargs.pop("session", None)
            return await orig_save(self, *args, **kwargs)

        async def _wrapped_cas(*args: Any, **kwargs: Any) -> Any:
            if tx_depth["count"] > 0:
                if kwargs.get("session") is not sentinel_session:
                    missing_session_calls.append("IdempotencyRecord.find_one_and_update")
                kwargs.pop("session", None)
            return await orig_find_one_and_update(*args, **kwargs)

        appt_svc = AppointmentService()
        billing_svc = BillingService()

        try:
            with patch("app.services.appointment.optional_mongo_transaction", new=_spy_tx), \
                 patch("app.services.billing.optional_mongo_transaction", new=_spy_tx), \
                 patch("app.services.inventory.notification_service.create_business_alert", AsyncMock()), \
                 patch.object(Document, "find", _wrapped_find), \
                 patch.object(Document, "find_one", _wrapped_find_one), \
                 patch.object(Document, "insert", _wrapped_insert), \
                 patch.object(Document, "save", _wrapped_save), \
                 patch.object(idem_col, "find_one_and_update", new=_wrapped_cas):

                # 1. Frontdesk appointment with product, tip, split partial payment
                appt = await appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(env["customer"].id),
                    start_datetime=datetime.now(timezone.utc),
                    services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                    products=[{"salon_product_id": str(env["salon_product"].id), "product_id": str(env["product"].id), "staff_id": str(env["stylist"].id), "price": 500.0, "quantity": 1}],
                    tips=[{"staff_id": str(env["stylist"].id), "amount": 100.0}],
                    payment_type="SPLIT",
                    payment_status="PARTIALLY_PAID",
                    paid_amount=1000.0,
                    total_amount=1600.0,
                    payments=[{"method": "CASH", "amount": 600.0}, {"method": "UPI", "amount": 400.0}],
                    idempotency_key="sess-spy-1",
                    send_whatsapp=False,
                )

                # 2. Edit appointment (change product qty & tip)
                await appt_svc.update_frontdesk_appointment(
                    appointment_id=str(appt.id),
                    salon_id=tid,
                    customer_id=str(env["customer"].id),
                    start_datetime=datetime.now(timezone.utc),
                    services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                    products=[{"salon_product_id": str(env["salon_product"].id), "product_id": str(env["product"].id), "staff_id": str(env["stylist"].id), "price": 500.0, "quantity": 2}],
                    tips=[{"staff_id": str(env["stylist"].id), "amount": 100.0}],
                    payment_type="SPLIT",
                    payment_status="PARTIALLY_PAID",
                    paid_amount=1000.0,
                    total_amount=2100.0,
                    payments=[{"method": "CASH", "amount": 600.0}, {"method": "UPI", "amount": 400.0}],
                )

                # 3. Record remaining payment & process refund inside transactional billing service
                inv = await Invoice.find_one({"appointment_id": str(appt.id)})
                assert inv is not None
                pmts_added, _, _ = await billing_svc.record_payment_detailed(
                    str(inv.id),
                    payments=[{"method": "CARD", "amount": 1100.0}],
                    idempotency_key="sess-spy-pay-2",
                )
                await billing_svc.record_refund(str(pmts_added[0].id), amount=200.0, reason="Test partial refund")

                # 4. Also exercise update_payment_status with legacy backfill inside transaction
                legacy_appt = await appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(env["customer"].id),
                    start_datetime=datetime.now(timezone.utc),
                    services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                    products=[],
                    payment_type="CASH",
                    payment_status="PARTIALLY_PAID",
                    paid_amount=400.0,
                    total_amount=1000.0,
                    send_whatsapp=False,
                )
                legacy_inv = await Invoice.find_one({"appointment_id": str(legacy_appt.id)})
                assert legacy_inv is not None
                await Payment.find({"invoice_id": str(legacy_inv.id)}).delete()
                await appt_svc.update_payment_status(
                    str(legacy_appt.id),
                    payment_status="PAID",
                    payment_type="SPLIT",
                    payments=[{"method": "UPI", "amount": 350.0}, {"method": "CARD", "amount": 250.0}],
                    idempotency_key="sess-spy-upd-legacy",
                )

            assert missing_session_calls == [], f"Calls omitted session: {missing_session_calls}"
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())


def test_9_and_10_whatsapp_post_commit_ordering_and_notification_failure_safety() -> None:
    """
    9. WhatsApp dispatch executes ONLY AFTER transaction commit, never before commit, and
       is not duplicated on idempotent replay.
    10. WhatsApp or alert dispatch failure after commit does NOT reverse committed financial data.
    """

    async def _run() -> None:
        await _init_mock_db()
        env = await _setup_fixtures()
        tid = env["tenant_id"]
        owner = env["owner"]
        tenant_context.set_tenant_id(tid)
        tenant_context.set_user_id(str(owner.id))
        appt_svc = AppointmentService()

        events: List[str] = []

        @asynccontextmanager
        async def _tracking_tx():
            events.append("tx_enter")
            try:
                yield None
                events.append("tx_commit")
            except Exception:
                events.append("tx_abort")
                raise

        async def _wa_tracker(*args: Any, **kwargs: Any) -> None:
            events.append("whatsapp_dispatch")

        try:
            with patch("app.services.appointment.optional_mongo_transaction", new=_tracking_tx), \
                 patch.object(appt_svc.billing_service, "_dispatch_billing_whatsapp", side_effect=_wa_tracker):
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
                    idempotency_key="wa-post-commit-1",
                    send_whatsapp=True,
                )
                assert events == ["tx_enter", "tx_commit", "whatsapp_dispatch"]

                # Replay with same idempotency_key does not trigger duplicate WhatsApp
                replay = await appt_svc.create_frontdesk_appointment(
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
                    idempotency_key="wa-post-commit-1",
                    send_whatsapp=True,
                )
                assert str(replay.id) == str(appt.id)
                assert events == ["tx_enter", "tx_commit", "whatsapp_dispatch"]

            # 10. WhatsApp + alert failures post-commit must NEVER undo financial records
            with patch.object(
                appt_svc.billing_service,
                "_dispatch_billing_whatsapp",
                AsyncMock(side_effect=RuntimeError("Meta API offline")),
            ), patch(
                "app.services.inventory.notification_service.create_business_alert",
                AsyncMock(side_effect=RuntimeError("Alert DB down")),
            ):
                committed_appt = await appt_svc.create_frontdesk_appointment(
                    salon_id=tid,
                    customer_id=str(env["customer"].id),
                    start_datetime=datetime.now(timezone.utc),
                    services=[{"salon_service_id": str(env["salon_service"].id), "staff_id": str(env["stylist"].id), "price": 1000.0}],
                    products=[{"salon_product_id": str(env["salon_product"].id), "product_id": str(env["product"].id), "staff_id": str(env["stylist"].id), "price": 500.0, "quantity": 1}],
                    payment_type="SPLIT",
                    payment_status="PAID",
                    paid_amount=1500.0,
                    total_amount=1500.0,
                    payments=[{"method": "CASH", "amount": 500.0}, {"method": "UPI", "amount": 1000.0}],
                    idempotency_key="notif-fail-safe-1",
                    send_whatsapp=True,
                )

            inv_saved = await Invoice.find_one({"appointment_id": str(committed_appt.id)})
            assert inv_saved is not None and inv_saved.paid_amount == pytest.approx(1500.0)
            pmts_saved = await Payment.find({"invoice_id": str(inv_saved.id), "is_deleted": False}).to_list()
            assert len(pmts_saved) == 2
            lock_saved = await IdempotencyRecord.find_one(
                {"scope_key": f"frontdesk_appt:{tid}:notif-fail-safe-1"}
            )
            assert lock_saved is not None and lock_saved.status == "COMPLETED"
        finally:
            tenant_context.clear_context()

    asyncio.run(_run())
