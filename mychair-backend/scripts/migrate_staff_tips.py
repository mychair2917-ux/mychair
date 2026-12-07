#!/usr/bin/env python3
"""
Backfill Staff Tips fields on existing Appointments, Invoices, and Bills,
and ensure indexes exist for staff_tips, tip_payouts, and tip_adjustments.

Safe to re-run (idempotent). Does not rewrite or alter historical totals.

Usage (from mychair-backend, with app env loaded):
  python -m scripts.migrate_staff_tips
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def backfill_staff_tips() -> dict:
    from app.models.appointment import Appointment
    from app.models.bill import Bill
    from app.models.billing import Invoice

    counts = {
        "appointments_updated": 0,
        "invoices_updated": 0,
        "bills_updated": 0,
    }
    for model_cls, label in [
        (Appointment, "appointments"),
        (Invoice, "invoices"),
        (Bill, "bills"),
    ]:
        col = model_cls.get_pymongo_collection()
        res_tips = await col.update_many(
            {"tips": {"$exists": False}},
            {"$set": {"tips": []}},
        )
        res_amt = await col.update_many(
            {"tip_amount": {"$exists": False}},
            {"$set": {"tip_amount": 0.0}},
        )
        counts[f"{label}_updated"] = max(res_tips.modified_count, res_amt.modified_count)
        print(
            f"{label}: tips defaulted on {res_tips.modified_count}, "
            f"tip_amount defaulted on {res_amt.modified_count}"
        )
    return counts


async def run() -> None:
    from app.db.connection import init_db

    await init_db()
    await backfill_staff_tips()
    print("Staff tips migration complete (indexes initialized via Beanie).")


if __name__ == "__main__":
    asyncio.run(run())
