from datetime import datetime
from typing import Any, Dict, Optional
from pydantic import Field
from app.models.base import BaseTenantDocument
from app.utils.timezone import now_utc

class SalonWhatsAppAccount(BaseTenantDocument):
    """
    Stores multi-tenant WhatsApp Business Account (WABA) settings per Salon.
    Supports two connection modes:
      - OWN_NUMBER: Salon connects its own WhatsApp number (COEXISTENCE or API_ONLY) via Fast2SMS / Meta.
      - MYCHAIR_NUMBER: Salon uses MyChair's central WhatsApp number (SHARED_CENTRAL).
    """
    salon_id: str = Field(..., index=True)
    connection_mode: str = Field(default="MYCHAIR_NUMBER", index=True)  # OWN_NUMBER | MYCHAIR_NUMBER
    connection_type: str = Field(default="SHARED_CENTRAL", index=True)  # COEXISTENCE | API_ONLY | SHARED_CENTRAL
    provider: str = Field(default="fast2sms", index=True)  # fast2sms | meta

    waba_id: Optional[str] = Field(default=None, index=True)
    phone_number_id: Optional[str] = Field(default=None, index=True)
    business_phone_number: Optional[str] = Field(default=None, index=True)
    fast2sms_sender_id: Optional[str] = Field(default=None, index=True)
    display_name: Optional[str] = Field(default=None)

    # Status tracking: "CONNECTED", "DISCONNECTED", "ERROR", "PENDING", "VERIFICATION_REQUIRED", "COEXISTENCE_REQUIRED", etc.
    status: str = Field(default="DISCONNECTED", index=True)

    # Connection state: "ACTIVE", "MIGRATION_REQUIRED", "COEXISTENCE_REQUIRED", "VERIFICATION_REQUIRED"
    connection_status: str = Field(default="ACTIVE", index=True)
    verification_status: str = Field(default="UNVERIFIED", index=True)  # UNVERIFIED | PENDING | VERIFIED | FAILED

    # Coexistence metadata (never claims CONNECTED unless verified with actual provider flow)
    coexistence_eligible: bool = Field(default=False)
    coexistence_status: str = Field(default="NOT_APPLICABLE")  # NOT_APPLICABLE | ELIGIBLE | PENDING_ONBOARDING | CONNECTED | UNSUPPORTED | VERIFICATION_REQUIRED
    quality_rating: Optional[str] = Field(default=None)
    messaging_limit: Optional[str] = Field(default=None)
    platform_type: Optional[str] = Field(default=None)
    last_synced_at: Optional[datetime] = Field(default=None)
    last_error: Optional[str] = Field(default=None)

    # Secure storage for authorization token and onboarding metadata (never exposed to frontend)
    authorization_data: Dict[str, Any] = Field(default_factory=dict)

    token_expires_at: Optional[datetime] = Field(default=None)
    connected_at: Optional[datetime] = Field(default=None)
    disconnected_at: Optional[datetime] = Field(default=None)

    # Feature toggles per salon
    features: Dict[str, bool] = Field(
        default_factory=lambda: {
            "billing_enabled": True,
            "appointment_confirmations_enabled": True,
            "appointment_reminders_enabled": True,
            "birthday_messages_enabled": True,
            "marketing_enabled": True,
        }
    )

    # Template mappings for this salon (purpose -> template_name or provider message_id)
    templates: Dict[str, str] = Field(
        default_factory=lambda: {
            "bill_receipt": "hello_world",
            "appointment_confirmation": "hello_world",
            "appointment_reminder": "hello_world",
            "appointment_cancellation": "hello_world",
            "birthday_wish": "hello_world",
            "marketing_offer": "hello_world",
        }
    )

    class Settings:
        name = "salon_whatsapp_accounts"
        indexes = [
            "tenant_id",
            "salon_id",
            "connection_mode",
            "connection_type",
            "provider",
            "waba_id",
            "phone_number_id",
            "fast2sms_sender_id",
            "status",
            "verification_status",
            "is_deleted",
        ]

    def is_active(self) -> bool:
        return self.status == "CONNECTED" and bool(self.phone_number_id)
