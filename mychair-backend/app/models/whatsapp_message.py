from datetime import datetime
from typing import Any, Dict, Optional
from pydantic import Field
from app.models.base import BaseTenantDocument

class WhatsAppMessageLog(BaseTenantDocument):
    """
    Audit log and lifecycle tracker for outbound/inbound WhatsApp messages (Fast2SMS & Meta Cloud API).
    Supports complete tracking of sent, delivered, read, failed statuses, costs, and inbound routing.
    """
    salon_id: str = Field(..., index=True)
    customer_id: Optional[str] = Field(default=None, index=True)
    phone_number: str = Field(..., index=True)
    original_customer_phone: Optional[str] = Field(default=None)
    test_override_used: bool = Field(default=False)

    # Provider & connection attribution
    provider: str = Field(default="fast2sms", index=True)  # fast2sms | meta
    connection_mode: str = Field(default="MYCHAIR_NUMBER", index=True)  # OWN_NUMBER | MYCHAIR_NUMBER
    connection_type: str = Field(default="SHARED_CENTRAL")  # COEXISTENCE | API_ONLY | SHARED_CENTRAL
    direction: str = Field(default="OUTBOUND", index=True)  # OUTBOUND | INBOUND

    # Sender origin: PLATFORM (central MyChair number) or SALON (own salon number)
    sender_type: str = Field(default="PLATFORM", index=True)
    sender_number: Optional[str] = Field(default=None, index=True)
    sender_phone_number_id: Optional[str] = Field(default=None, index=True)
    waba_id: Optional[str] = Field(default=None, index=True)

    # Message categorization & purpose
    message_type: str = Field(default="BILL_RECEIPT", index=True)
    message_purpose: str = Field(default="GENERAL", index=True)

    # Status progression: QUEUED, SENDING, SENT, DELIVERED, READ, FAILED, CANCELLED
    status: str = Field(default="QUEUED", index=True)
    delivery_status: Optional[str] = Field(default=None, index=True)

    template_id: Optional[str] = Field(default=None, index=True)  # Fast2SMS message_id / provider template ID
    template_name: Optional[str] = Field(default=None)
    template_category: Optional[str] = Field(default=None, index=True)  # UTILITY | MARKETING | AUTHENTICATION | SERVICE
    template_language: str = Field(default="en")
    template_variables: Optional[Dict[str, Any]] = Field(default=None)

    # Provider message identifiers
    provider_message_id: Optional[str] = Field(default=None, index=True)
    provider_request_id: Optional[str] = Field(default=None, index=True)
    wamid: Optional[str] = Field(default=None, index=True)
    meta_message_id: Optional[str] = Field(default=None, index=True)

    # Context references
    reference_type: Optional[str] = Field(default=None, index=True)  # BILL, APPOINTMENT, CAMPAIGN, BIRTHDAY, TEST
    reference_id: Optional[str] = Field(default=None, index=True)

    # Deduplication & idempotency keys
    deduplication_key: Optional[str] = Field(default=None, index=True)
    idempotency_key: Optional[str] = Field(default=None, index=True)

    appointment_id: Optional[str] = Field(default=None, index=True)
    invoice_id: Optional[str] = Field(default=None, index=True)
    bill_id: Optional[str] = Field(default=None, index=True)
    invoice_url: Optional[str] = Field(default=None)
    attachment_type: Optional[str] = Field(default=None)  # NONE, BILL_PDF, etc.
    reward_points: int = Field(default=0)

    # Cost accounting snapshot
    estimated_cost: float = Field(default=0.0)
    actual_cost: Optional[float] = Field(default=None)
    currency: str = Field(default="INR")

    # Inbound routing metadata
    routing_status: Optional[str] = Field(default=None, index=True)  # ASSIGNED | UNASSIGNED | MANUALLY_ASSIGNED
    routing_confidence: Optional[str] = Field(default=None)  # HIGH | MEDIUM | NONE
    routing_reason: Optional[str] = Field(default=None)
    reply_to_message_id: Optional[str] = Field(default=None, index=True)

    # Audit payloads and error handling
    message_payload: Optional[Dict[str, Any]] = Field(default=None)
    api_response: Optional[Dict[str, Any]] = Field(default=None)
    error_code: Optional[str] = Field(default=None)
    error_message: Optional[str] = Field(default=None)

    retry_count: int = Field(default=0)
    max_retries: int = Field(default=3)

    sent_at: Optional[datetime] = Field(default=None)
    delivered_at: Optional[datetime] = Field(default=None)
    read_at: Optional[datetime] = Field(default=None)
    failed_at: Optional[datetime] = Field(default=None)

    class Settings:
        name = "whatsapp_messages"
        indexes = [
            "tenant_id",
            "salon_id",
            "provider",
            "connection_mode",
            "direction",
            "message_purpose",
            "appointment_id",
            "invoice_id",
            "bill_id",
            "customer_id",
            "phone_number",
            "sender_number",
            "sender_phone_number_id",
            "status",
            "delivery_status",
            "provider_message_id",
            "provider_request_id",
            "wamid",
            "meta_message_id",
            "message_type",
            "template_category",
            "reference_type",
            "reference_id",
            "deduplication_key",
            "idempotency_key",
            "sender_type",
            "routing_status",
            "is_deleted",
        ]
