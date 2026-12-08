import asyncio
from datetime import datetime, timedelta
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
import uuid

from beanie import Document
from beanie.exceptions import CollectionWasNotInitialized
from pydantic import Field
from pymongo import ASCENDING, IndexModel, ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.exceptions import IdempotencyConflictException
from app.utils.timezone import make_aware, now_utc

DEFAULT_LOCK_LEASE_SECONDS = 30.0
RecoverCommittedFn = Callable[[], Awaitable[Optional[Tuple[Optional[str], List[str]]]]]


class IdempotencyRecord(Document):
    """
    Database-enforced unique lock and replay record for idempotent billing/payment requests.

    Uses an explicit PyMongo unique IndexModel on `scope_key` (non-null) so Beanie 2.x
    creates the unique constraint reliably at startup without touching historical
    nullable fields on `appointments` or `payments`.
    """

    scope_key: str
    operation: str
    tenant_id: Optional[str] = Field(default=None)
    salon_id: Optional[str] = Field(default=None)
    owner_token: str = Field(default_factory=lambda: str(uuid.uuid4()))
    lease_expires_at: Optional[datetime] = Field(default=None)
    lease_expires_at_epoch: float = Field(default=0.0)
    attempt_count: int = Field(default=1)
    resource_id: Optional[str] = Field(default=None)
    result_ids: List[str] = Field(default_factory=list)
    status: str = Field(default="IN_PROGRESS")  # IN_PROGRESS | COMPLETED
    created_at: datetime = Field(default_factory=now_utc)
    updated_at: datetime = Field(default_factory=now_utc)

    class Settings:
        name = "idempotency_records"
        indexes = [
            IndexModel([("scope_key", ASCENDING)], unique=True, name="uq_idempotency_scope_key"),
            IndexModel([("operation", ASCENDING)], name="idx_idempotency_operation"),
            IndexModel([("tenant_id", ASCENDING)], name="idx_idempotency_tenant_id"),
            IndexModel([("salon_id", ASCENDING)], name="idx_idempotency_salon_id"),
            IndexModel([("lease_expires_at_epoch", ASCENDING)], name="idx_idempotency_lease_expiry"),
        ]


def _is_lock_expired(record: IdempotencyRecord, now_dt: datetime, now_epoch: float) -> bool:
    if record.lease_expires_at_epoch and record.lease_expires_at_epoch > 0:
        return now_epoch >= float(record.lease_expires_at_epoch)
    if record.lease_expires_at is not None:
        return make_aware(record.lease_expires_at) <= now_dt
    ref_time = record.updated_at or record.created_at
    if ref_time is not None:
        return make_aware(ref_time) <= (now_dt - timedelta(seconds=DEFAULT_LOCK_LEASE_SECONDS))
    return False


def _record_from_raw(raw_doc: Dict[str, Any]) -> IdempotencyRecord:
    doc = IdempotencyRecord.model_validate(raw_doc)
    if getattr(doc, "id", None) is None and raw_doc.get("_id") is not None:
        doc.id = raw_doc["_id"]
    return doc


async def _promote_recovered_lock(
    existing: IdempotencyRecord,
    *,
    resource_id: Optional[str],
    result_ids: List[str],
) -> IdempotencyRecord:
    col = IdempotencyRecord.get_pymongo_collection()
    updated = await col.find_one_and_update(
        {
            "_id": existing.id,
            "owner_token": existing.owner_token,
            "status": "IN_PROGRESS",
        },
        {
            "$set": {
                "status": "COMPLETED",
                "resource_id": resource_id,
                "result_ids": list(result_ids or []),
                "updated_at": now_utc(),
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    if updated is not None:
        return _record_from_raw(updated)
    refetched = await IdempotencyRecord.find_one({"scope_key": existing.scope_key})
    if refetched is not None:
        return refetched
    return existing


async def acquire_idempotency_lock(
    *,
    scope_key: str,
    operation: str,
    tenant_id: Optional[str] = None,
    salon_id: Optional[str] = None,
    wait_seconds: float = 1.5,
    lease_seconds: float = DEFAULT_LOCK_LEASE_SECONDS,
    recover_committed: Optional[RecoverCommittedFn] = None,
) -> Tuple[Optional[IdempotencyRecord], Optional[IdempotencyRecord]]:
    """
    Atomically claim an idempotency lease via the unique index on `scope_key`.

    Returns `(acquired_lock, existing_completed_record)`:
    - `(lock, None)` when the caller owns a valid active `IN_PROGRESS` lease.
    - `(None, completed_record)` when an identical operation already completed or was
      safely recovered from committed ledger records.
    - `(None, None)` ONLY when the `idempotency_records` collection is uninitialized
      in isolated unit tests without Mongo/Beanie initialization.
    - Raises `IdempotencyConflictException` (HTTP 409 + Retry-After) when another worker
      holds an active unexpired lock or loses a stale-takeover race; never lets a
      caller proceed without lock ownership.
    """
    for _attempt in range(3):
        now_dt = now_utc()
        now_epoch = time.time()
        lease_secs = max(float(lease_seconds or DEFAULT_LOCK_LEASE_SECONDS), 0.05)
        lock = IdempotencyRecord(
            scope_key=scope_key,
            operation=operation,
            tenant_id=tenant_id,
            salon_id=salon_id,
            owner_token=str(uuid.uuid4()),
            lease_expires_at=now_dt + timedelta(seconds=lease_secs),
            lease_expires_at_epoch=now_epoch + lease_secs,
            attempt_count=1,
            status="IN_PROGRESS",
            created_at=now_dt,
            updated_at=now_dt,
        )
        try:
            await lock.insert()
            return lock, None
        except CollectionWasNotInitialized:
            return None, None
        except DuplicateKeyError:
            existing = await IdempotencyRecord.find_one({"scope_key": scope_key})
            deadline = asyncio.get_event_loop().time() + max(float(wait_seconds or 0.0), 0.0)
            while (
                existing is not None
                and existing.status == "IN_PROGRESS"
                and not _is_lock_expired(existing, now_utc(), time.time())
                and asyncio.get_event_loop().time() < deadline
            ):
                await asyncio.sleep(0.05)
                existing = await IdempotencyRecord.find_one({"scope_key": scope_key})

            if existing is None:
                # Prior worker failed cleanly and released its lock; retry insert.
                continue

            if existing.status == "COMPLETED":
                return None, existing

            # Existing record is still IN_PROGRESS after bounded wait.
            check_dt = now_utc()
            check_epoch = time.time()
            if not _is_lock_expired(existing, check_dt, check_epoch):
                raise IdempotencyConflictException()

            # Lease expired: first inspect committed state before attempting takeover.
            if recover_committed is not None:
                recovered = await recover_committed()
                if recovered is not None:
                    res_id, res_ids = recovered
                    completed_doc = await _promote_recovered_lock(
                        existing,
                        resource_id=res_id,
                        result_ids=res_ids,
                    )
                    return None, completed_doc

            # Atomic compare-and-swap stale takeover using prior owner_token + lease_expires_at_epoch.
            new_token = str(uuid.uuid4())
            takeover_dt = now_utc()
            takeover_epoch = time.time()
            col = IdempotencyRecord.get_pymongo_collection()
            cas_filter: Dict[str, Any] = {
                "scope_key": scope_key,
                "status": "IN_PROGRESS",
                "owner_token": existing.owner_token,
            }
            if existing.lease_expires_at_epoch and existing.lease_expires_at_epoch > 0:
                cas_filter["lease_expires_at_epoch"] = existing.lease_expires_at_epoch
            elif existing.lease_expires_at is not None:
                cas_filter["lease_expires_at"] = existing.lease_expires_at

            raw_taken = await col.find_one_and_update(
                cas_filter,
                {
                    "$set": {
                        "owner_token": new_token,
                        "lease_expires_at": takeover_dt + timedelta(seconds=lease_secs),
                        "lease_expires_at_epoch": takeover_epoch + lease_secs,
                        "updated_at": takeover_dt,
                    },
                    "$inc": {"attempt_count": 1},
                },
                return_document=ReturnDocument.AFTER,
            )
            if raw_taken is None:
                latest = await IdempotencyRecord.find_one({"scope_key": scope_key})
                if latest is not None and latest.status == "COMPLETED":
                    return None, latest
                raise IdempotencyConflictException()

            taken_lock = _record_from_raw(raw_taken)
            if recover_committed is not None:
                recovered_after = await recover_committed()
                if recovered_after is not None:
                    res_id, res_ids = recovered_after
                    completed_doc = await _promote_recovered_lock(
                        taken_lock,
                        resource_id=res_id,
                        result_ids=res_ids,
                    )
                    return None, completed_doc

            return taken_lock, None

    raise IdempotencyConflictException()


async def complete_idempotency_lock(
    lock: Optional[IdempotencyRecord],
    *,
    resource_id: Optional[str] = None,
    result_ids: Optional[List[str]] = None,
    session: Any = None,
) -> None:
    if lock is None:
        return
    try:
        col = IdempotencyRecord.get_pymongo_collection()
        kwargs: Dict[str, Any] = {"session": session} if session is not None else {}
        now_dt = now_utc()
        updated = await col.find_one_and_update(
            {
                "_id": lock.id,
                "owner_token": lock.owner_token,
                "status": "IN_PROGRESS",
            },
            {
                "$set": {
                    "status": "COMPLETED",
                    "resource_id": resource_id,
                    "result_ids": list(result_ids or []),
                    "updated_at": now_dt,
                }
            },
            return_document=ReturnDocument.AFTER,
            **kwargs,
        )
        if updated is None:
            raise IdempotencyConflictException(
                "Idempotency lock ownership expired or was superseded before completion."
            )
        lock.status = "COMPLETED"
        lock.resource_id = resource_id
        lock.result_ids = list(result_ids or [])
        lock.updated_at = now_dt
    except CollectionWasNotInitialized:
        pass


async def release_idempotency_lock(lock: Optional[IdempotencyRecord]) -> None:
    if lock is None:
        return
    try:
        col = IdempotencyRecord.get_pymongo_collection()
        await col.delete_one(
            {
                "_id": lock.id,
                "owner_token": lock.owner_token,
                "status": "IN_PROGRESS",
            }
        )
    except Exception:
        pass


async def promote_idempotency_lock_on_replay(
    scope_key: str,
    *,
    resource_id: Optional[str] = None,
    result_ids: Optional[List[str]] = None,
) -> None:
    """
    If a previous worker crashed after committing DB records before marking its
    `IdempotencyRecord` COMPLETED, promote the stuck IN_PROGRESS record to COMPLETED
    upon fast-path replay recovery.
    """
    try:
        col = IdempotencyRecord.get_pymongo_collection()
        await col.find_one_and_update(
            {"scope_key": scope_key, "status": "IN_PROGRESS"},
            {
                "$set": {
                    "status": "COMPLETED",
                    "resource_id": resource_id,
                    "result_ids": list(result_ids or []),
                    "updated_at": now_utc(),
                }
            },
        )
    except Exception:
        pass
