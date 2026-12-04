from datetime import datetime
from typing import Any, Dict, List, Optional
import uuid

from beanie import Document
from pydantic import Field, field_validator
from pymongo import ASCENDING, IndexModel

from app.models.base import BaseTenantDocument
from app.utils.timezone import now_utc


class WhatsAppProviderConfig(Document):
    """
    Platform-wide central WhatsApp provider configuration (managed exclusively by Super Admin).
    Stores central Fast2SMS account metadata, central MyChair WhatsApp number identifiers,
    category pricing rates, and encrypted provider credentials (never exposed to frontend).
    """

    key: str = Field(default="fast2sms_central")
    provider: str = Field(default="fast2sms")
    is_active: bool = Field(default=True)

    central_waba_id: Optional[str] = Field(default=None)
    central_phone_number_id: Optional[str] = Field(default=None)
    central_phone_number: Optional[str] = Field(default=None)
    fast2sms_sender_id: Optional[str] = Field(default=None)
    display_name: str = Field(default="MyChair WhatsApp")

    # Encrypted backend-only credentials (e.g., encrypted api_key, webhook_secret)
    credentials_encrypted: Dict[str, str] = Field(default_factory=dict)

    category_rates: Dict[str, float] = Field(
        default_factory=lambda: {
            "UTILITY": 0.12,
            "MARKETING": 0.80,
            "AUTHENTICATION": 0.12,
            "SERVICE": 0.0,
        }
    )
    currency: str = Field(default="INR")
    coexistence_supported: bool = Field(default=True)

    last_wallet_balance: Optional[float] = Field(default=None)
    last_wallet_checked_at: Optional[datetime] = Field(default=None)

    created_at: datetime = Field(default_factory=now_utc)
    updated_at: datetime = Field(default_factory=now_utc)
    updated_by: Optional[str] = Field(default=None)

    class Settings:
        name = "whatsapp_provider_configs"
        indexes = ["key", "provider", "is_active"]


class WhatsAppNumberRegistration(BaseTenantDocument):
    """
    Tracks every WhatsApp Business number registered under MyChair's Fast2SMS/Meta account,
    including both the shared central MyChair number and salon-owned numbers.
    """

    salon_id: Optional[str] = Field(default=None)
    owner_scope: str = Field(default="SALON")  # CENTRAL_PLATFORM | SALON
    provider: str = Field(default="fast2sms")  # fast2sms | meta
    connection_type: str = Field(default="API_ONLY")  # COEXISTENCE | API_ONLY | SHARED_CENTRAL

    phone_number: str = Field(...)
    phone_number_id: str = Field(...)
    waba_id: Optional[str] = Field(default=None)
    fast2sms_sender_id: Optional[str] = Field(default=None)
    display_name: Optional[str] = Field(default=None)

    registration_status: str = Field(default="PENDING")  # CONNECTED | PENDING | DISCONNECTED | ERROR
    verification_status: str = Field(default="UNVERIFIED")  # VERIFIED | PENDING | UNVERIFIED | FAILED
    coexistence_status: str = Field(default="NOT_APPLICABLE")  # NOT_APPLICABLE | ELIGIBLE | PENDING_ONBOARDING | CONNECTED | UNSUPPORTED

    quality_rating: Optional[str] = Field(default=None)
    messaging_limit: Optional[str] = Field(default=None)
    platform_type: Optional[str] = Field(default=None)
    provider_metadata: Dict[str, Any] = Field(default_factory=dict)
    last_synced_at: Optional[datetime] = Field(default=None)
    # Deterministic uniqueness key: 'OWN:<phone_number_id>' when active salon-owned, unique inactive key otherwise
    active_own_number_key: str = Field(default_factory=lambda: f"INACTIVE:{uuid.uuid4().hex}")

    class Settings:
        name = "whatsapp_number_registrations"
        indexes = [
            "tenant_id",
            "salon_id",
            "owner_scope",
            "provider",
            "connection_type",
            "phone_number",
            "phone_number_id",
            "waba_id",
            "fast2sms_sender_id",
            "registration_status",
            "is_deleted",
            IndexModel([("active_own_number_key", ASCENDING)], unique=True, name="uq_active_salon_phone_number_id"),
        ]


class WhatsAppTemplate(BaseTenantDocument):
    """
    Provider-approved WhatsApp message template registry.
    Central WABA templates (owner_scope='CENTRAL_PLATFORM', salon_id=None) are managed by Super Admin.
    Own-number WABA templates are scoped to the owning salon/WABA.
    """

    provider: str = Field(default="fast2sms")  # fast2sms | meta
    owner_scope: str = Field(default="CENTRAL_PLATFORM")  # CENTRAL_PLATFORM | SALON
    salon_id: Optional[str] = Field(default=None)
    waba_id: Optional[str] = Field(default=None)
    phone_number_id: Optional[str] = Field(default=None)

    provider_template_id: Optional[str] = Field(default=None)  # Fast2SMS numeric message_id
    meta_template_id: Optional[str] = Field(default=None)
    template_name: str = Field(...)
    language: str = Field(default="en")
    category: str = Field(default="UTILITY")  # UTILITY | MARKETING | AUTHENTICATION
    approval_status: str = Field(default="PENDING")  # APPROVED | PENDING | REJECTED | PAUSED | DISABLED

    var_count: int = Field(default=0)
    variable_names: List[str] = Field(default_factory=list)
    header_type: str = Field(default="NONE")  # NONE | TEXT | DOCUMENT | IMAGE | VIDEO
    body_text: Optional[str] = Field(default=None)
    components: List[Dict[str, Any]] = Field(default_factory=list)
    supported_purposes: List[str] = Field(default_factory=list)
    allow_salon_customization: bool = Field(default=True)
    last_synced_at: Optional[datetime] = Field(default=None)

    @field_validator("category", mode="after")
    @classmethod
    def _uppercase_category(cls, v: str) -> str:
        return (v or "UTILITY").strip().upper()

    def _apply_title_case_formatting(self) -> None:
        super()._apply_title_case_formatting()
        if isinstance(self.category, str):
            self.category = self.category.strip().upper()

    class Settings:
        name = "whatsapp_templates"
        indexes = [
            "tenant_id",
            "salon_id",
            "owner_scope",
            "provider",
            "waba_id",
            "phone_number_id",
            "provider_template_id",
            "template_name",
            "category",
            "approval_status",
            "is_deleted",
        ]


class SalonWhatsAppTemplateConfig(BaseTenantDocument):
    """
    Salon-specific template mapping and variable-content customization per message purpose.
    Allows salons to configure variable values compatible with approved Meta/Fast2SMS templates
    without mutating shared WABA template structure.
    """

    salon_id: str = Field(...)
    purpose: str = Field(...)  # bill_receipt, bill_receipt_pdf, appointment_confirmation, etc.
    template_ref_id: Optional[str] = Field(default=None)
    provider_template_id: Optional[str] = Field(default=None)
    template_name: str = Field(...)
    language: str = Field(default="en")
    custom_variables: Dict[str, str] = Field(default_factory=dict)
    is_enabled: bool = Field(default=True)

    class Settings:
        name = "salon_whatsapp_template_configs"
        indexes = [
            "tenant_id",
            "salon_id",
            "purpose",
            "template_name",
            "is_deleted",
            [("salon_id", 1), ("purpose", 1)],
        ]


class WhatsAppUsageLedger(BaseTenantDocument):
    """
    Immutable/idempotent per-message WhatsApp usage & cost accounting ledger.
    Guaranteed 1 entry per message_id regardless of duplicate webhooks or retries.
    Separately attributes shared-number and own-number usage per salon.
    """

    salon_id: str = Field(...)
    message_id: str = Field(...)  # References WhatsAppMessageLog.id (1-to-1 idempotent key)
    provider_message_id: Optional[str] = Field(default=None)
    provider_request_id: Optional[str] = Field(default=None)

    provider: str = Field(default="fast2sms")
    connection_mode: str = Field(default="MYCHAIR_NUMBER")  # OWN_NUMBER | MYCHAIR_NUMBER
    sender_type: str = Field(default="PLATFORM")  # PLATFORM | SALON
    sender_number: Optional[str] = Field(default=None)
    sender_phone_number_id: Optional[str] = Field(default=None)
    recipient_number: str = Field(default="")

    template_name: Optional[str] = Field(default=None)
    template_category: str = Field(default="UTILITY")  # UTILITY | MARKETING | AUTHENTICATION | SERVICE
    message_purpose: str = Field(default="GENERAL")

    provider_status: str = Field(default="QUEUED")  # QUEUED | SENT | DELIVERED | READ | FAILED | REFUNDED | CANCELLED
    billable: bool = Field(default=False)

    estimated_cost: float = Field(default=0.0)
    actual_cost: Optional[float] = Field(default=None)
    currency: str = Field(default="INR")

    sent_at: Optional[datetime] = Field(default=None)
    delivered_at: Optional[datetime] = Field(default=None)
    failed_at: Optional[datetime] = Field(default=None)
    refunded_at: Optional[datetime] = Field(default=None)
    billing_period: str = Field(default="")  # YYYY-MM

    class Settings:
        name = "whatsapp_usage_ledger"
        indexes = [
            "tenant_id",
            "salon_id",
            IndexModel([("message_id", ASCENDING)], unique=True, name="uq_whatsapp_usage_ledger_message_id"),
            "provider_message_id",
            "provider_request_id",
            "connection_mode",
            "sender_type",
            "sender_number",
            "template_category",
            "message_purpose",
            "provider_status",
            "billing_period",
            "sent_at",
            "is_deleted",
            [("salon_id", 1), ("billing_period", 1)],
        ]


class WhatsAppWebhookEvent(Document):
    """
    Raw webhook payload log & idempotency store for Fast2SMS and Meta webhooks.
    Prevents duplicate webhook processing and preserves full diagnostics for troubleshooting.
    """

    provider: str = Field(default="fast2sms")
    event_key: str = Field(...)  # Deterministic deduplication hash
    event_type: str = Field(default="unknown")  # status | incoming_message | unknown
    webhook_type: Optional[str] = Field(default=None)

    provider_message_id: Optional[str] = Field(default=None)
    provider_request_id: Optional[str] = Field(default=None)
    phone_number_id: Optional[str] = Field(default=None)
    resolved_salon_id: Optional[str] = Field(default=None)

    signature_valid: bool = Field(default=True)
    processing_status: str = Field(default="RECEIVED")  # RECEIVED | PROCESSED | IGNORED_DUPLICATE | UNASSIGNED | FAILED
    error_message: Optional[str] = Field(default=None)

    raw_payload: Dict[str, Any] = Field(default_factory=dict)
    headers_summary: Dict[str, str] = Field(default_factory=dict)

    received_at: datetime = Field(default_factory=now_utc)
    processed_at: Optional[datetime] = Field(default=None)

    class Settings:
        name = "whatsapp_webhook_events"
        indexes = [
            "provider",
            IndexModel([("event_key", ASCENDING)], unique=True, name="uq_whatsapp_webhook_event_key"),
            "event_type",
            "provider_message_id",
            "provider_request_id",
            "phone_number_id",
            "resolved_salon_id",
            "processing_status",
            "received_at",
        ]


class WhatsAppMessageAttempt(BaseTenantDocument):
    """
    Attempt-level audit log for message dispatches, failures, and controlled retries.
    Never stores API keys or provider credentials.
    """

    salon_id: str = Field(...)
    message_id: str = Field(...)
    attempt_number: int = Field(default=1)
    provider: str = Field(default="fast2sms")
    idempotency_key: Optional[str] = Field(default=None)

    request_summary: Dict[str, Any] = Field(default_factory=dict)
    http_status: Optional[int] = Field(default=None)
    response_body: Optional[Dict[str, Any]] = Field(default=None)
    success: bool = Field(default=False)

    error_category: Optional[str] = Field(default=None)
    error_code: Optional[str] = Field(default=None)
    error_message: Optional[str] = Field(default=None)
    retryable: bool = Field(default=False)
    next_retry_at: Optional[datetime] = Field(default=None)
    attempted_at: datetime = Field(default_factory=now_utc)

    class Settings:
        name = "whatsapp_message_attempts"
        indexes = [
            "tenant_id",
            "salon_id",
            "message_id",
            "idempotency_key",
            "error_category",
            "success",
            "attempted_at",
            "is_deleted",
        ]


class WhatsAppConversationThread(BaseTenantDocument):
    """
    Tracks active customer-salon conversation threads per sender phone_number_id.
    Provides deterministic reply routing for both own-number and shared MyChair central number,
    plus 24-hour customer service session window tracking.
    """

    salon_id: str = Field(...)
    customer_id: Optional[str] = Field(default=None)
    customer_phone: str = Field(...)
    sender_phone_number_id: str = Field(...)
    sender_number: Optional[str] = Field(default=None)
    connection_mode: str = Field(default="MYCHAIR_NUMBER")

    last_outbound_message_id: Optional[str] = Field(default=None)
    last_provider_message_id: Optional[str] = Field(default=None)
    last_reference_type: Optional[str] = Field(default=None)
    last_reference_id: Optional[str] = Field(default=None)
    last_message_purpose: Optional[str] = Field(default=None)

    last_outbound_at: Optional[datetime] = Field(default=None)
    last_inbound_at: Optional[datetime] = Field(default=None)
    session_window_expires_at: Optional[datetime] = Field(default=None)

    class Settings:
        name = "whatsapp_conversations"
        indexes = [
            "tenant_id",
            "salon_id",
            "customer_id",
            "customer_phone",
            "sender_phone_number_id",
            "last_outbound_at",
            "last_inbound_at",
            "is_deleted",
            [("sender_phone_number_id", 1), ("customer_phone", 1)],
            [("salon_id", 1), ("customer_phone", 1)],
        ]
