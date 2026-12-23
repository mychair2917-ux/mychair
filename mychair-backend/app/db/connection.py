from contextlib import asynccontextmanager
import logging
from typing import Any, AsyncIterator, Optional

from beanie import init_beanie
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import PyMongoError

from app.core.config import Settings, settings
from app.core.exceptions import IdempotencyConflictException
from app.db.resilience import retry_with_backoff

# Import all models to register them inside Beanie engine
from app.models.tenant import Tenant
from app.models.salon import Salon
from app.models.user import User
from app.models.employee import Employee
from app.models.staff import Staff, StaffSchedule
from app.models.customer import Customer
from app.models.customer_membership import CustomerMembership
from app.models.brand import Brand
from app.models.product import Product
from app.models.service import Service
from app.models.salon_product import SalonProduct
from app.models.salon_service import SalonService
from app.models.appointment import Appointment
from app.models.billing import Invoice, Payment
from app.models.inventory import InventoryItem, InventoryTransaction, ProductInventory
from app.models.attendance import Attendance
from app.models.attendance_log import AttendanceLog
from app.models.leave_log import LeaveLog
from app.models.leave_request import LeaveRequest
from app.models.subscription import Subscription
from app.models.system_settings import SystemSettings
from app.models.subscription_email_log import SubscriptionEmailLog
from app.models.notification import Notification
from app.models.notification_communication import (
    BusinessAlert,
    CommunicationCampaign,
    CommunicationLog,
    CommunicationRecipient,
    NotificationPreference,
    NotificationTemplate,
    SubscriptionNotification,
)
from app.models.audit import AuditLog
from app.models.analytics import DailyRevenueStats, StaffPerformanceStats, ServicePopularityStats
from app.models.invitation_token import InvitationToken
from app.models.invite import Invite
from app.models.payroll import Payroll
from app.models.bill import Bill
from app.models.reward_settings import RewardSettings, RewardSegment
from app.models.membership_settings import MembershipSettings
from app.models.customer_reward_transaction import CustomerRewardTransaction
from app.models.expense import Expense
from app.models.user_permission import PermissionRecord
from app.models.plan_config import PlanConfig
from app.models.whatsapp_message import WhatsAppMessageLog
from app.models.salon_whatsapp_account import SalonWhatsAppAccount
from app.models.whatsapp_platform import (
    SalonWhatsAppTemplateConfig,
    WhatsAppConversationThread,
    WhatsAppMessageAttempt,
    WhatsAppNumberRegistration,
    WhatsAppProviderConfig,
    WhatsAppTemplate,
    WhatsAppUsageLedger,
    WhatsAppWebhookEvent,
)
from app.models.bulk_billing import BulkBillingBatch
from app.models.feature_lock import FeatureLockConfig
from app.models.tip import StaffTip, TipAdjustment, TipPayout
from app.models.idempotency import IdempotencyRecord

logger = logging.getLogger("db")

MONGO_MAX_RETRIES = 5
MONGO_STARTUP_BUDGET_SECONDS = 60
MONGO_SERVER_SELECTION_TIMEOUT_MS = 5000
MONGO_CONNECT_TIMEOUT_MS = 5000
MONGO_SOCKET_TIMEOUT_MS = 10000

BEANIE_MODELS = [
    BulkBillingBatch,
    Tenant,
    Salon,
    SalonWhatsAppAccount,
    User,
    Employee,
    Staff,
    StaffSchedule,
    Customer,
    CustomerMembership,
    Brand,
    Product,
    Service,
    SalonProduct,
    SalonService,
    Appointment,
    Invoice,
    Payment,
    InventoryItem,
    ProductInventory,
    InventoryTransaction,
    Attendance,
    AttendanceLog,
    LeaveRequest,
    LeaveLog,
    Subscription,
    PlanConfig,
    SystemSettings,
    SubscriptionEmailLog,
    Notification,
    NotificationPreference,
    NotificationTemplate,
    CommunicationCampaign,
    CommunicationRecipient,
    CommunicationLog,
    SubscriptionNotification,
    BusinessAlert,
    AuditLog,
    DailyRevenueStats,
    StaffPerformanceStats,
    ServicePopularityStats,
    InvitationToken,
    Invite,
    Payroll,
    Bill,
    RewardSettings,
    RewardSegment,
    MembershipSettings,
    CustomerRewardTransaction,
    Expense,
    PermissionRecord,
    WhatsAppMessageLog,
    WhatsAppProviderConfig,
    WhatsAppNumberRegistration,
    WhatsAppTemplate,
    SalonWhatsAppTemplateConfig,
    WhatsAppUsageLedger,
    WhatsAppWebhookEvent,
    WhatsAppMessageAttempt,
    WhatsAppConversationThread,
    FeatureLockConfig,
    StaffTip,
    TipPayout,
    TipAdjustment,
    IdempotencyRecord,
]

_mongo_client: Optional[AsyncIOMotorClient] = None
_db_initialized = False


def is_db_initialized() -> bool:
    return _db_initialized


def get_database():
    """Returns the active Motor AsyncIOMotorDatabase instance."""
    if not _db_initialized or _mongo_client is None:
        raise RuntimeError("MongoDB database is not initialized")
    return _mongo_client[settings.MONGODB_DB_NAME]


async def ping_db() -> bool:
    """Lightweight liveness probe against the active MongoDB pool."""
    if not _db_initialized or _mongo_client is None:
        return False
    try:
        await _mongo_client.admin.command("ping")
        return True
    except Exception as exc:
        logger.warning("MongoDB ping failed: %s", exc)
        return False


async def _connect_db_once() -> None:
    """Single MongoDB connection attempt; raises on failure."""
    global _mongo_client, _db_initialized

    pending_client: Optional[AsyncIOMotorClient] = None
    try:
        pending_client = AsyncIOMotorClient(
            settings.MONGODB_URI,
            serverSelectionTimeoutMS=MONGO_SERVER_SELECTION_TIMEOUT_MS,
            connectTimeoutMS=MONGO_CONNECT_TIMEOUT_MS,
            socketTimeoutMS=MONGO_SOCKET_TIMEOUT_MS,
            tz_aware=True,
        )
        pending_client.append_metadata = lambda *args, **kwargs: None

        await pending_client.admin.command("ping")
        database = pending_client[settings.MONGODB_DB_NAME]
        await init_beanie(database=database, document_models=BEANIE_MODELS)

        _mongo_client = pending_client
        pending_client = None
        _db_initialized = True
    except Exception:
        if pending_client is not None:
            pending_client.close()
        raise


async def init_db() -> None:
    """
    Initializes MongoDB with bounded retry for API startup.
    Safe to call multiple times — subsequent calls are no-ops.
    """
    global _db_initialized

    if _db_initialized:
        return

    logger.info("Initializing MongoDB Async Client...")
    logger.info("Mongo URI: %s", Settings.mask_uri(settings.MONGODB_URI))

    await retry_with_backoff(
        "MongoDB",
        _connect_db_once,
        max_attempts=MONGO_MAX_RETRIES,
        budget_seconds=MONGO_STARTUP_BUDGET_SECONDS,
    )
    logger.info("Mongo connected")
    logger.info("MongoDB and Beanie ODM successfully initialized!")


async def close_db() -> None:
    """Closes the MongoDB client gracefully on shutdown."""
    global _mongo_client, _db_initialized

    if _mongo_client is not None:
        logger.info("Closing MongoDB connection...")
        _mongo_client.close()
        _mongo_client = None
    _db_initialized = False


def _is_transient_tx_conflict(exc: BaseException) -> bool:
    """
    Identify MongoDB transient transaction / write-conflict failures that abort
    multi-document transactions (e.g., WriteConflict code 112) so callers can
    receive a controlled retryable HTTP 409 response rather than HTTP 500.
    """
    if isinstance(exc, PyMongoError):
        if exc.has_error_label("TransientTransactionError"):
            return True
        if getattr(exc, "code", None) in {112, 24, 251}:  # WriteConflict, LockTimeout, NoSuchTransaction
            return True
    return False


@asynccontextmanager
async def optional_mongo_transaction() -> AsyncIterator[Optional[Any]]:
    """
    Provides an ACID MongoDB transaction session when connected to a replica set or mongos.

    IMPORTANT — Standalone MongoDB Limitation & Deployment Prerequisite:
    When running against a standalone MongoDB instance (or uninitialized test/mongomock
    client where multi-document transactions are unsupported), this context manager logs
    a warning once per standalone transition and yields `None`. In standalone mode,
    individual document writes commit independently without multi-document rollback or
    snapshot isolation; production deployments requiring atomic multi-document billing
    guarantees MUST run MongoDB as a replica set (or mongos/sharded cluster).
    """
    if not _db_initialized or _mongo_client is None:
        yield None
        return

    topology_type = getattr(
        getattr(_mongo_client, "topology_description", None),
        "topology_type_name",
        None,
    )
    if topology_type not in {"ReplicaSetWithPrimary", "ReplicaSetNoPrimary", "Sharded"}:
        logger.warning(
            "MongoDB topology '%s' does not support multi-document ACID transactions; "
            "yielding session=None (standalone mode lacks cross-document rollback). "
            "Configure a MongoDB replica set in production.",
            topology_type,
        )
        yield None
        return

    async with await _mongo_client.start_session() as session:
        try:
            async with session.start_transaction():
                yield session
        except PyMongoError as exc:
            if _is_transient_tx_conflict(exc):
                logger.warning(
                    "MongoDB transient transaction conflict aborted cleanly (code=%s): %s",
                    getattr(exc, "code", None),
                    exc,
                )
                raise IdempotencyConflictException(
                    detail="Concurrent transaction conflict detected. Please retry shortly.",
                    retry_after_seconds=2,
                ) from exc
            raise
