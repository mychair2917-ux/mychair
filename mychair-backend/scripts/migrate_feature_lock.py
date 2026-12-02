#!/usr/bin/env python3
"""
Migration script for the Custom Feature Lock System.

Ensures the `feature_locks` collection and its indexes exist and backfills
default fields on any existing documents. Idempotent and safe to re-run.

Usage (from mychair-backend):
  python -m scripts.migrate_feature_lock
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def run() -> None:
    from app.db.connection import init_db
    from app.models.feature_lock import FeatureLockConfig

    await init_db()

    collection = FeatureLockConfig.get_pymongo_collection()
    result = await collection.update_many(
        {"pin_version": {"$exists": False}},
        {
            "$set": {
                "pin_version": 1,
                "token_version": 1,
                "failed_attempts": 0,
                "failed_window_start": None,
                "locked_until": None,
            }
        },
    )
    print(
        "Feature Lock migration complete:",
        f"collection={collection.name},",
        f"backfilled_docs={result.modified_count}",
    )


if __name__ == "__main__":
    asyncio.run(run())
