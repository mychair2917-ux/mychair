from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class WhatsAppAccountResponse(BaseModel):
    id: Optional[str] = None
    salon_id: str
    connection_mode: str = "MYCHAIR_NUMBER"
    connection_type: str = "SHARED_CENTRAL"
    provider: str = "fast2sms"
    status: str
    connection_status: str
    verification_status: str = "UNVERIFIED"
    coexistence_eligible: bool = False
    coexistence_status: str = "NOT_APPLICABLE"
    waba_id: Optional[str] = None
    phone_number_id: Optional[str] = None
    business_phone_number: Optional[str] = None
    sender_number: Optional[str] = None
    central_phone_number: Optional[str] = None
    fast2sms_sender_id: Optional[str] = None
    display_name: Optional[str] = None
    quality_rating: Optional[str] = None
    messaging_limit: Optional[str] = None
    connected_at: Optional[str] = None
    disconnected_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    features: Dict[str, bool] = Field(default_factory=dict)
    templates: Dict[str, str] = Field(default_factory=dict)


class WhatsAppConfigResponse(BaseModel):
    app_id: Optional[str] = Field(default=None, description="Meta App ID for FB SDK")
    config_id: Optional[str] = Field(default=None, description="Meta Embedded Signup Configuration ID")
    oauth_redirect_uri: Optional[str] = Field(default=None, description="Meta OAuth Redirect URI")
    configured: bool = Field(default=False, description="Whether Meta Embedded Signup is properly configured")
    provider: str = Field(default="fast2sms")
    coexistence_supported: bool = Field(default=True)
    central_number_available: bool = Field(default=False)
    central_phone_number: Optional[str] = Field(default=None)


class WhatsAppConnectionModePayload(BaseModel):
    salon_id: Optional[str] = Field(default=None, description="Optional Salon ID (derived from auth context if omitted)")
    connection_mode: Literal["OWN_NUMBER", "MYCHAIR_NUMBER"]
    connection_type: Optional[Literal["COEXISTENCE", "API_ONLY", "SHARED_CENTRAL"]] = Field(
        default=None,
        description="For OWN_NUMBER: COEXISTENCE or API_ONLY. For MYCHAIR_NUMBER: SHARED_CENTRAL.",
    )
    phone_number: Optional[str] = Field(default=None)
    phone_number_id: Optional[str] = Field(default=None)
    waba_id: Optional[str] = Field(default=None)
    fast2sms_sender_id: Optional[str] = Field(default=None)
    display_name: Optional[str] = Field(default=None)
    verify_with_provider: bool = Field(default=True)


class WhatsAppEmbeddedSignupPayload(BaseModel):
    salon_id: Optional[str] = Field(default=None, description="Optional Salon ID")
    code: Optional[str] = Field(default=None, description="Authorization code from Meta Embedded Signup OAuth")
    waba_id: Optional[str] = Field(default=None, description="Captured WABA ID from Meta SDK postMessage event")
    phone_number_id: Optional[str] = Field(default=None, description="Captured Phone Number ID from Meta SDK postMessage event")


class WhatsAppConnectPayload(BaseModel):
    salon_id: Optional[str] = Field(default=None, description="Optional Salon ID")
    waba_id: str = Field(..., description="Meta WhatsApp Business Account ID")
    phone_number_id: str = Field(..., description="Meta Phone Number ID")
    business_phone_number: str = Field(..., description="Salon WhatsApp Phone Number")
    display_name: Optional[str] = Field(default=None, description="Display Name on WhatsApp")
    access_token: str = Field(..., description="Meta System User or User Access Token")
    connection_status: Optional[str] = Field(default="ACTIVE")
    connection_type: Optional[Literal["COEXISTENCE", "API_ONLY"]] = Field(default="API_ONLY")
    fast2sms_sender_id: Optional[str] = Field(default=None)


class WhatsAppSettingsUpdatePayload(BaseModel):
    salon_id: Optional[str] = Field(default=None, description="Optional Salon ID")
    features: Optional[Dict[str, bool]] = Field(default=None, description="Feature toggles")
    templates: Optional[Dict[str, str]] = Field(default=None, description="Template mappings")


class WhatsAppTestMessagePayload(BaseModel):
    salon_id: Optional[str] = Field(default=None, description="Optional Salon ID")
    recipient_phone: str = Field(..., description="Phone number to send test message to")


class WhatsAppSendSessionMessagePayload(BaseModel):
    salon_id: Optional[str] = Field(default=None, description="Optional Salon ID")
    customer_id: Optional[str] = Field(default=None)
    recipient_phone: str = Field(..., description="Customer WhatsApp number")
    message_body: str = Field(..., min_length=1, max_length=4096)


class SalonTemplateConfigPayload(BaseModel):
    salon_id: Optional[str] = Field(default=None, description="Optional Salon ID")
    purpose: str = Field(..., description="e.g. bill_receipt, appointment_confirmation")
    template_name: str = Field(..., description="Approved template name or provider message_id")
    language: str = Field(default="en")
    custom_variables: Dict[str, str] = Field(default_factory=dict)
    is_enabled: bool = Field(default=True)


class AdminProviderConfigPayload(BaseModel):
    provider: Literal["fast2sms", "meta"] = "fast2sms"
    is_active: bool = True
    central_waba_id: Optional[str] = None
    central_phone_number_id: Optional[str] = None
    central_phone_number: Optional[str] = None
    fast2sms_sender_id: Optional[str] = None
    display_name: str = "MyChair WhatsApp"
    api_key: Optional[str] = Field(default=None, description="Write-only Fast2SMS API key (never returned)")
    webhook_secret: Optional[str] = Field(default=None, description="Write-only Fast2SMS webhook secret (never returned)")
    category_rates: Optional[Dict[str, float]] = None
    currency: str = "INR"
    coexistence_supported: bool = True


class AdminTemplateUpsertPayload(BaseModel):
    provider: str = "fast2sms"
    owner_scope: Literal["CENTRAL_PLATFORM", "SALON"] = "CENTRAL_PLATFORM"
    salon_id: Optional[str] = None
    waba_id: Optional[str] = None
    phone_number_id: Optional[str] = None
    provider_template_id: Optional[str] = None
    meta_template_id: Optional[str] = None
    template_name: str
    language: str = "en"
    category: Literal["UTILITY", "MARKETING", "AUTHENTICATION"] = "UTILITY"
    approval_status: Literal["APPROVED", "PENDING", "REJECTED", "PAUSED", "DISABLED"] = "PENDING"
    var_count: int = 0
    variable_names: List[str] = Field(default_factory=list)
    header_type: str = "NONE"
    body_text: Optional[str] = None
    allow_salon_customization: bool = True


class AdminAssignIncomingMessagePayload(BaseModel):
    salon_id: str = Field(..., description="Target salon ID to assign the unassigned inbound message to")
    customer_id: Optional[str] = Field(default=None)


class WhatsAppMessageLogResponse(BaseModel):
    id: str
    salon_id: str
    customer_id: Optional[str] = None
    customer_name: Optional[str] = None
    phone_number: str
    direction: str = "OUTBOUND"
    connection_mode: str = "MYCHAIR_NUMBER"
    sender_type: str = "PLATFORM"
    sender_number: Optional[str] = None
    message_type: str
    message_purpose: str = "GENERAL"
    message_body: Optional[str] = None
    status: str
    delivery_status: Optional[str] = None
    template_name: Optional[str] = None
    template_category: Optional[str] = None
    provider_message_id: Optional[str] = None
    wamid: Optional[str] = None
    reference_type: Optional[str] = None
    reference_id: Optional[str] = None
    estimated_cost: float = 0.0
    actual_cost: Optional[float] = None
    currency: str = "INR"
    routing_status: Optional[str] = None
    error_message: Optional[str] = None
    sent_at: Optional[str] = None
    delivered_at: Optional[str] = None
    read_at: Optional[str] = None
    failed_at: Optional[str] = None
    created_at: Optional[str] = None
