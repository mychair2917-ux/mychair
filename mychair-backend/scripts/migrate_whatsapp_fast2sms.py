#!/usr/bin/env python3
"""
Idempotent Migration Script: Multi-Salon Fast2SMS WhatsApp Architecture Upgrade.

Safety guarantees:
  - Preserves all existing SalonWhatsAppAccount and WhatsAppMessageLog records (NEVER deletes).
  - Checks existing collections for duplicate keys BEFORE creating unique indexes:
      * whatsapp_usage_ledger.message_id
      * whatsapp_webhook_events.event_key
      * active salon-owned whatsapp_number_registrations.phone_number_id
    If duplicates are found, reports them clearly and skips unique index creation for manual resolution.
  - Backfills connection_mode/connection_type/provider defaults on legacy records.
  - Safely re-encrypts any legacy SECRET_KEY-encrypted provider credentials to WHATSAPP_CREDENTIALS_KEY.

Usage (from mychair-backend):
  python3 -m scripts.migrate_whatsapp_fast2sms
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def _find_duplicates(collection: Any, group_field: str, match_filter: Dict[str, Any]) -> List[Dict[str, Any]]:
    pipeline = [
        {"$match": match_filter},
        {"$group": {"_id": f"${group_field}", "count": {"$sum": 1}}},
        {"$match": {"count": {"$gt": 1}}},
    ]
    return await collection.aggregate(pipeline).to_list(length=50)


async def migrate_whatsapp_collections() -> dict:
    from pymongo import ASCENDING
    from app.models.salon_whatsapp_account import SalonWhatsAppAccount
    from app.models.whatsapp_message import WhatsAppMessageLog
    from app.models.whatsapp_platform import (
        WhatsAppNumberRegistration,
        WhatsAppUsageLedger,
        WhatsAppWebhookEvent,
    )
    from app.services.whatsapp import whatsapp_service
    from app.utils.timezone import now_utc

    acc_coll = SalonWhatsAppAccount.get_pymongo_collection()

    # 1. Backfill existing CONNECTED salon accounts as OWN_NUMBER (preserving their WABA/phone_number_id)
    res_own = await acc_coll.update_many(
        {"connection_mode": {"$exists": False}, "status": "CONNECTED"},
        {
            "$set": {
                "connection_mode": "OWN_NUMBER",
                "connection_type": "API_ONLY",
                "provider": "meta",
                "verification_status": "VERIFIED",
                "coexistence_eligible": False,
                "coexistence_status": "NOT_APPLICABLE",
            }
        },
    )

    # 2. Backfill existing DISCONNECTED / non-connected accounts as MYCHAIR_NUMBER default
    res_central = await acc_coll.update_many(
        {"connection_mode": {"$exists": False}},
        {
            "$set": {
                "connection_mode": "MYCHAIR_NUMBER",
                "connection_type": "SHARED_CENTRAL",
                "provider": "fast2sms",
                "verification_status": "UNVERIFIED",
                "coexistence_eligible": False,
                "coexistence_status": "NOT_APPLICABLE",
            }
        },
    )

    msg_coll = WhatsAppMessageLog.get_pymongo_collection()
    res_msgs_platform = await msg_coll.update_many(
        {"connection_mode": {"$exists": False}, "sender_type": "PLATFORM"},
        {
            "$set": {
                "provider": "meta",
                "connection_mode": "MYCHAIR_NUMBER",
                "connection_type": "SHARED_CENTRAL",
                "direction": "OUTBOUND",
                "currency": "INR",
            }
        },
    )
    res_msgs_salon = await msg_coll.update_many(
        {"connection_mode": {"$exists": False}},
        {
            "$set": {
                "provider": "meta",
                "connection_mode": "OWN_NUMBER",
                "connection_type": "API_ONLY",
                "direction": "OUTBOUND",
                "currency": "INR",
            }
        },
    )

    # 3. Backfill active_own_number_key on existing WhatsAppNumberRegistration rows without deleting anything
    reg_coll = WhatsAppNumberRegistration.get_pymongo_collection()
    existing_regs = await WhatsAppNumberRegistration.find({}).to_list()
    for reg in existing_regs:
        desired_key = (
            f"OWN:{reg.phone_number_id}"
            if (reg.owner_scope == "SALON" and not reg.is_deleted and reg.registration_status != "DISCONNECTED")
            else f"INACTIVE:{reg.salon_id or 'platform'}:{reg.id or uuid.uuid4().hex}"
        )
        if getattr(reg, "active_own_number_key", None) != desired_key:
            await reg_coll.update_one({"_id": reg.id}, {"$set": {"active_own_number_key": desired_key}})

    # Register existing connected own-number accounts in WhatsAppNumberRegistration if missing
    connected_accounts = await SalonWhatsAppAccount.find(
        {"connection_mode": "OWN_NUMBER", "status": "CONNECTED", "is_deleted": False}
    ).to_list()
    backfilled_regs = 0
    for acc in connected_accounts:
        if not acc.phone_number_id or not acc.business_phone_number:
            continue
        existing_reg = await WhatsAppNumberRegistration.find_one(
            {"salon_id": acc.salon_id, "owner_scope": "SALON", "is_deleted": False}
        )
        if not existing_reg:
            reg = WhatsAppNumberRegistration(
                tenant_id=acc.tenant_id or acc.salon_id,
                salon_id=acc.salon_id,
                owner_scope="SALON",
                provider=acc.provider or "meta",
                connection_type=acc.connection_type or "API_ONLY",
                phone_number=acc.business_phone_number,
                phone_number_id=acc.phone_number_id,
                waba_id=acc.waba_id,
                fast2sms_sender_id=acc.fast2sms_sender_id,
                display_name=acc.display_name,
                registration_status=acc.status,
                verification_status=acc.verification_status or "VERIFIED",
                active_own_number_key=f"OWN:{acc.phone_number_id}",
                last_synced_at=now_utc(),
            )
            await reg.insert()
            backfilled_regs += 1

    # 4. Duplicate pre-checks BEFORE ensuring unique indexes (never auto-deletes records)
    ledger_coll = WhatsAppUsageLedger.get_pymongo_collection()
    webhook_coll = WhatsAppWebhookEvent.get_pymongo_collection()

    dup_ledger = await _find_duplicates(ledger_coll, "message_id", {"message_id": {"$nin": [None, ""]}})
    dup_webhooks = await _find_duplicates(webhook_coll, "event_key", {"event_key": {"$nin": [None, ""]}})
    dup_own_regs = await _find_duplicates(
        reg_coll,
        "phone_number_id",
        {"owner_scope": "SALON", "is_deleted": False, "registration_status": {"$ne": "DISCONNECTED"}},
    )

    async def _ensure_unique_index(coll: Any, field_name: str, index_name: str) -> str:
        existing_indexes = await coll.index_information()
        if index_name in existing_indexes:
            return "VERIFIED"
        await coll.create_index([(field_name, ASCENDING)], unique=True, name=index_name)
        return "CREATED"

    unique_index_status: Dict[str, str] = {}
    if dup_ledger:
        unique_index_status["whatsapp_usage_ledger.message_id"] = f"SKIPPED_DUPLICATES ({len(dup_ledger)} duplicate keys)"
    else:
        unique_index_status["whatsapp_usage_ledger.message_id"] = await _ensure_unique_index(
            ledger_coll, "message_id", "uq_whatsapp_usage_ledger_message_id"
        )

    if dup_webhooks:
        unique_index_status["whatsapp_webhook_events.event_key"] = f"SKIPPED_DUPLICATES ({len(dup_webhooks)} duplicate keys)"
    else:
        unique_index_status["whatsapp_webhook_events.event_key"] = await _ensure_unique_index(
            webhook_coll, "event_key", "uq_whatsapp_webhook_event_key"
        )

    if dup_own_regs:
        unique_index_status["whatsapp_number_registrations.active_own_number_key"] = (
            f"SKIPPED_DUPLICATES ({len(dup_own_regs)} duplicate keys)"
        )
    else:
        unique_index_status["whatsapp_number_registrations.active_own_number_key"] = await _ensure_unique_index(
            reg_coll, "active_own_number_key", "uq_active_salon_phone_number_id"
        )

    # 5. Safely re-encrypt legacy SECRET_KEY credentials -> WHATSAPP_CREDENTIALS_KEY
    cfg = await whatsapp_service.get_or_create_provider_config()
    reencrypted_fields = await whatsapp_service.migrate_legacy_provider_credentials()

    return {
        "accounts_own_backfilled": res_own.modified_count,
        "accounts_central_backfilled": res_central.modified_count,
        "messages_platform_backfilled": res_msgs_platform.modified_count,
        "messages_salon_backfilled": res_msgs_salon.modified_count,
        "number_registrations_created": backfilled_regs,
        "unique_indexes": unique_index_status,
        "reencrypted_credential_fields": reencrypted_fields,
        "provider_config_id": str(cfg.id) if cfg else None,
    }


async def run() -> None:
    from app.db.connection import init_db

    await init_db()
    summary = await migrate_whatsapp_collections()
    print("WhatsApp Fast2SMS multi-salon migration complete:", summary)


if __name__ == "__main__":
    asyncio.run(run())
