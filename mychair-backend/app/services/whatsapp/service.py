import asyncio
import base64
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import hashlib
import inspect
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
import uuid
from zoneinfo import ZoneInfo
from beanie import PydanticObjectId
from cryptography.fernet import Fernet, InvalidToken
from pymongo.errors import DuplicateKeyError

from app.core.config import settings
from app.models.customer import Customer
from app.models.salon import Salon
from app.models.salon_whatsapp_account import SalonWhatsAppAccount
from app.models.tenant import Tenant
from app.models.whatsapp_message import WhatsAppMessageLog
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
from app.services.whatsapp.base_provider import WhatsAppProvider
from app.services.whatsapp.fast2sms_provider import Fast2SMSProvider
from app.services.whatsapp.meta_provider import MetaCloudApiProvider
from app.utils.phone import is_client_reference_id
from app.utils.timezone import KOLKATA_TZ, now_utc

logger = logging.getLogger("whatsapp.service")

STATUS_RANK = {
    "QUEUED": 0,
    "SENDING": 1,
    "SENT": 2,
    "DELIVERED": 3,
    "READ": 4,
    "FAILED": 2,
    "CANCELLED": 2,
}

BLOCKING_CONNECTION_STATUSES = {
    "VERIFICATION_REQUIRED",
    "COEXISTENCE_REQUIRED",
    "PHONE_SETUP_REQUIRED",
    "AUTHORIZED",
    "PHONE_SELECTION_REQUIRED",
}


def _beanie_ready(model_cls: Any) -> bool:
    """Returns True only if Beanie ODM has initialized the collection for model_cls."""
    return getattr(model_cls, "_document_settings", None) is not None


def _derive_fernet(secret_material: str) -> Fernet:
    raw = (secret_material or "").strip()
    if len(raw) == 44:
        try:
            decoded = base64.urlsafe_b64decode(raw.encode("utf-8"))
            if len(decoded) == 32:
                return Fernet(raw.encode("utf-8"))
        except Exception:
            pass
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _primary_fernet() -> Fernet:
    cred_key = (getattr(settings, "WHATSAPP_CREDENTIALS_KEY", "") or "").strip()
    if cred_key:
        return _derive_fernet(cred_key)
    if settings.is_production:
        raise RuntimeError("WHATSAPP_CREDENTIALS_KEY must be configured in production.")
    return _derive_fernet(settings.SECRET_KEY or "mychair-default-key")


def _legacy_fernet() -> Optional[Fernet]:
    cred_key = (getattr(settings, "WHATSAPP_CREDENTIALS_KEY", "") or "").strip()
    if not cred_key:
        return None
    legacy_secret = (settings.SECRET_KEY or "").strip()
    if not legacy_secret:
        return None
    return _derive_fernet(legacy_secret)


def encrypt_provider_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _primary_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_provider_secret(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _primary_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        legacy = _legacy_fernet()
        if legacy is not None:
            try:
                return legacy.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
            except InvalidToken:
                pass
        logger.error("Failed to decrypt stored WhatsApp provider credential with active or legacy key.")
        return ""
    except Exception as exc:
        logger.error("Unexpected credential decryption failure: %s", type(exc).__name__)
        return ""


def is_valid_whatsapp_phone(phone: Optional[str]) -> bool:
    """
    Validates whether the input is a real, usable mobile phone number for WhatsApp.
    Rejects:
    - None or empty string
    - Client reference IDs (e.g. 'CL-XXXXXX')
    - Placeholders or strings with non-digits that aren't phone characters
    - Numbers with digit count < 10 or > 15
    - Dummy numbers like all zeros or single repeated digit
    """
    if not phone or not isinstance(phone, str):
        return False
    stripped = phone.strip()
    if not stripped:
        return False
    if is_client_reference_id(stripped):
        return False
    if stripped.upper().startswith("CL-") or stripped.upper().startswith("GEN_"):
        return False
    digits = re.sub(r"\D+", "", stripped)
    if len(digits) < 10 or len(digits) > 15:
        return False
    if len(set(digits)) == 1:
        return False
    return True


def normalize_phone_number(phone: Optional[str]) -> str:
    """Normalizes raw input phone string into standard E.164 digits without leading '+' or spaces."""
    if not phone or not isinstance(phone, str):
        return ""
    stripped = phone.strip()
    if is_client_reference_id(stripped) or stripped.upper().startswith("CL-") or stripped.upper().startswith("GEN_"):
        return ""
    digits = re.sub(r"\D+", "", stripped)
    if digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) == 10:
        return f"91{digits}"
    return digits


def is_real_value(val: Optional[str]) -> bool:
    """Checks if a string is a non-empty, non-placeholder value."""
    if not val or not isinstance(val, str):
        return False
    stripped = val.strip()
    if not stripped:
        return False
    placeholders = {
        "pending_phone_id",
        "pending_waba_id",
        "pending meta setup",
        "pending",
    }
    return stripped.lower() not in placeholders


def _purpose_from_message_type(message_type: str) -> str:
    mt = (message_type or "GENERAL").strip().upper()
    mapping = {
        "BILL_RECEIPT": "bill_receipt",
        "APPOINTMENT_CONFIRMATION": "appointment_confirmation",
        "APPOINTMENT_BOOKING": "appointment_confirmation",
        "APPOINTMENT_REMINDER": "appointment_reminder",
        "APPOINTMENT_CANCEL": "appointment_cancellation",
        "BIRTHDAY_WISH": "birthday_wish",
        "FEEDBACK_REQUEST": "feedback_request",
        "OFFER_MARKETING": "marketing_offer",
        "CAMPAIGN": "marketing_offer",
        "TEST_MESSAGE": "test_message",
    }
    return mapping.get(mt, mt.lower())


def _default_category_for_message_type(message_type: str) -> str:
    mt = (message_type or "").strip().upper()
    if mt in {"OFFER_MARKETING", "CAMPAIGN", "BIRTHDAY_WISH", "MARKETING"}:
        return "MARKETING"
    if mt in {"OTP", "AUTHENTICATION"}:
        return "AUTHENTICATION"
    if mt in {"SESSION_REPLY", "INBOUND_REPLY"}:
        return "SERVICE"
    return "UTILITY"


@dataclass
class SenderCredentials:
    phone_number_id: Optional[str]
    access_token: Optional[str]
    waba_id: Optional[str] = None
    sender_type: str = "PLATFORM"  # "PLATFORM" or "SALON"
    salon_account: Optional[SalonWhatsAppAccount] = None
    provider: str = "meta"  # "fast2sms" or "meta"
    connection_mode: str = "MYCHAIR_NUMBER"  # "OWN_NUMBER" or "MYCHAIR_NUMBER"
    connection_type: str = "SHARED_CENTRAL"  # "COEXISTENCE" | "API_ONLY" | "SHARED_CENTRAL"
    sender_number: Optional[str] = None
    fast2sms_sender_id: Optional[str] = None
    error_reason: Optional[str] = None

    @property
    def is_valid(self) -> bool:
        if self.error_reason:
            return False
        return bool(
            self.phone_number_id
            and is_real_value(self.phone_number_id)
            and self.access_token
            and is_real_value(self.access_token)
        )

    def __iter__(self):
        """Allows tuple unpacking as (phone_number_id, access_token, salon_account) for backward compatibility."""
        return iter((self.phone_number_id, self.access_token, self.salon_account))


class WhatsAppService:
    """
    Centralized Multi-Salon WhatsApp Service Layer.
    Supports:
      - Mode A (OWN_NUMBER): Salon connects its own WhatsApp number (Coexistence or API-only)
        under MyChair's central Fast2SMS account (or Meta WABA).
      - Mode B (MYCHAIR_NUMBER): Salon shares MyChair's central WhatsApp number with isolated
        per-salon usage accounting, template configuration, and safe incoming-reply routing.
    """

    def __init__(self, provider: Optional[WhatsAppProvider] = None):
        self._explicit_provider = provider is not None
        self.meta_provider = provider if isinstance(provider, MetaCloudApiProvider) else MetaCloudApiProvider()
        self.fast2sms_provider = provider if isinstance(provider, Fast2SMSProvider) else Fast2SMSProvider()
        if provider is not None:
            self.provider = provider
        elif settings.resolved_whatsapp_provider == "fast2sms":
            self.provider = self.fast2sms_provider
        else:
            self.provider = self.meta_provider

    def _select_provider(self, provider_name: Optional[str]) -> WhatsAppProvider:
        if self._explicit_provider:
            return self.provider
        # Respect test overrides where callers replace `service.provider = mock_provider`
        if not isinstance(self.provider, (MetaCloudApiProvider, Fast2SMSProvider)):
            return self.provider
        name = (provider_name or "").strip().lower()
        if name == "fast2sms":
            return self.fast2sms_provider
        if name == "meta":
            return self.provider if isinstance(self.provider, MetaCloudApiProvider) else self.meta_provider
        return self.provider

    async def get_provider_config(self) -> Optional[WhatsAppProviderConfig]:
        if not _beanie_ready(WhatsAppProviderConfig):
            return None
        return await WhatsAppProviderConfig.find_one({"is_active": True})

    async def get_or_create_provider_config(self) -> Optional[WhatsAppProviderConfig]:
        if not _beanie_ready(WhatsAppProviderConfig):
            return None
        cfg = await WhatsAppProviderConfig.find_one({"key": "fast2sms_central"})
        if not cfg:
            cfg = WhatsAppProviderConfig(
                key="fast2sms_central",
                provider="fast2sms",
                is_active=True,
                central_waba_id=(settings.FAST2SMS_CENTRAL_WABA_ID or settings.WHATSAPP_BUSINESS_ACCOUNT_ID or None),
                central_phone_number_id=(settings.FAST2SMS_CENTRAL_PHONE_NUMBER_ID or settings.WHATSAPP_PHONE_NUMBER_ID or None),
                central_phone_number=normalize_phone_number(settings.FAST2SMS_CENTRAL_PHONE_NUMBER) or None,
                fast2sms_sender_id=(settings.FAST2SMS_CENTRAL_SENDER_ID or None),
                currency=settings.FAST2SMS_CURRENCY or "INR",
                category_rates={
                    "UTILITY": float(settings.FAST2SMS_RATE_UTILITY),
                    "MARKETING": float(settings.FAST2SMS_RATE_MARKETING),
                    "AUTHENTICATION": float(settings.FAST2SMS_RATE_AUTHENTICATION),
                    "SERVICE": float(settings.FAST2SMS_RATE_SERVICE),
                },
            )
            await cfg.insert()
        return cfg

    async def migrate_legacy_provider_credentials(self) -> int:
        """
        Safely re-encrypts any provider credentials encrypted with legacy SECRET_KEY
        to the dedicated WHATSAPP_CREDENTIALS_KEY without losing access.
        """
        cred_key = (getattr(settings, "WHATSAPP_CREDENTIALS_KEY", "") or "").strip()
        if not cred_key or not _beanie_ready(WhatsAppProviderConfig):
            return 0
        primary = _primary_fernet()
        legacy = _legacy_fernet()
        if legacy is None:
            return 0

        reencrypted = 0
        configs = await WhatsAppProviderConfig.find({}).to_list()
        for cfg in configs:
            enc_map = dict(cfg.credentials_encrypted or {})
            changed = False
            for field_name, cipher_val in list(enc_map.items()):
                if not isinstance(cipher_val, str) or not cipher_val:
                    continue
                try:
                    primary.decrypt(cipher_val.encode("utf-8"))
                    continue  # Already encrypted with WHATSAPP_CREDENTIALS_KEY
                except InvalidToken:
                    try:
                        plain = legacy.decrypt(cipher_val.encode("utf-8")).decode("utf-8")
                        enc_map[field_name] = primary.encrypt(plain.encode("utf-8")).decode("utf-8")
                        changed = True
                        reencrypted += 1
                    except InvalidToken:
                        logger.error("Could not decrypt legacy credential field '%s' on config %s", field_name, cfg.id)
            if changed:
                cfg.credentials_encrypted = enc_map
                cfg.updated_at = now_utc()
                await cfg.save()
        return reencrypted

    async def _assert_own_number_available(
        self,
        salon_id: str,
        phone_number_id: Optional[str],
        business_phone_number: Optional[str],
    ) -> None:
        """Enforces cross-salon uniqueness across both SalonWhatsAppAccount and WhatsAppNumberRegistration."""
        norm_phone = normalize_phone_number(business_phone_number) if business_phone_number else ""
        or_clauses: List[Dict[str, Any]] = []
        if is_real_value(phone_number_id):
            or_clauses.append({"phone_number_id": phone_number_id})
        if norm_phone:
            or_clauses.append({"business_phone_number": norm_phone})
        if not or_clauses:
            return

        if _beanie_ready(SalonWhatsAppAccount):
            conflict_acc = await SalonWhatsAppAccount.find_one(
                {
                    "salon_id": {"$ne": salon_id},
                    "connection_mode": "OWN_NUMBER",
                    "status": {"$ne": "DISCONNECTED"},
                    "is_deleted": False,
                    "$or": or_clauses,
                }
            )
            if conflict_acc:
                raise ValueError("This WhatsApp number or phone_number_id is already connected to another salon.")

        if _beanie_ready(WhatsAppNumberRegistration):
            reg_clauses: List[Dict[str, Any]] = []
            if is_real_value(phone_number_id):
                reg_clauses.append({"phone_number_id": phone_number_id})
            if norm_phone:
                reg_clauses.append({"phone_number": norm_phone})
            if reg_clauses:
                conflict_reg = await WhatsAppNumberRegistration.find_one(
                    {
                        "salon_id": {"$ne": salon_id},
                        "owner_scope": "SALON",
                        "registration_status": {"$ne": "DISCONNECTED"},
                        "is_deleted": False,
                        "$or": reg_clauses,
                    }
                )
                if conflict_reg:
                    raise ValueError("This WhatsApp number registration belongs to another salon.")

    async def _resolve_central_fast2sms_api_key(self, cfg: Optional[WhatsAppProviderConfig] = None) -> str:
        if cfg and isinstance(cfg.credentials_encrypted, dict):
            enc = cfg.credentials_encrypted.get("api_key")
            if enc:
                dec = decrypt_provider_secret(enc)
                if dec:
                    return dec
        return (settings.FAST2SMS_API_KEY or "").strip()

    async def _resolve_fast2sms_webhook_secret(self, cfg: Optional[WhatsAppProviderConfig] = None) -> str:
        if cfg and isinstance(cfg.credentials_encrypted, dict):
            enc = cfg.credentials_encrypted.get("webhook_secret")
            if enc:
                dec = decrypt_provider_secret(enc)
                if dec:
                    return dec
        return (settings.FAST2SMS_WEBHOOK_SECRET or "").strip()

    async def _get_category_rates(self, cfg: Optional[WhatsAppProviderConfig] = None) -> Tuple[Dict[str, float], str]:
        if cfg and isinstance(cfg.category_rates, dict) and cfg.category_rates:
            return cfg.category_rates, cfg.currency or settings.FAST2SMS_CURRENCY or "INR"
        return (
            {
                "UTILITY": float(settings.FAST2SMS_RATE_UTILITY),
                "MARKETING": float(settings.FAST2SMS_RATE_MARKETING),
                "AUTHENTICATION": float(settings.FAST2SMS_RATE_AUTHENTICATION),
                "SERVICE": float(settings.FAST2SMS_RATE_SERVICE),
            },
            settings.FAST2SMS_CURRENCY or "INR",
        )

    async def get_salon_account(self, salon_id: str) -> Optional[SalonWhatsAppAccount]:
        """Retrieves salon WhatsApp account configuration by salon_id."""
        if not _beanie_ready(SalonWhatsAppAccount):
            return None
        return await SalonWhatsAppAccount.find_one(
            {"salon_id": salon_id, "is_deleted": False}
        )

    async def get_or_create_salon_account(self, salon_id: str, tenant_id: Optional[str] = None) -> SalonWhatsAppAccount:
        """Retrieves existing account or initializes a default account (Mode B: MYCHAIR_NUMBER) for the salon."""
        account = await self.get_salon_account(salon_id)
        if not account:
            account = SalonWhatsAppAccount(
                tenant_id=tenant_id or "default",
                salon_id=salon_id,
                connection_mode="MYCHAIR_NUMBER",
                connection_type="SHARED_CENTRAL",
                provider=settings.resolved_whatsapp_provider,
                status="DISCONNECTED",
                connection_status="ACTIVE",
                verification_status="UNVERIFIED",
            )
            await account.insert()
        return account

    @staticmethod
    def _account_has_connected_own_number(account: Optional[SalonWhatsAppAccount]) -> bool:
        if not account:
            return False
        if account.status != "CONNECTED":
            return False
        if not is_real_value(account.phone_number_id) or not is_real_value(account.business_phone_number):
            return False
        # Meta Embedded Signup requires waba_id; Fast2SMS own-number may operate with phone_number_id + sender_id
        provider = getattr(account, "provider", None)
        if provider != "fast2sms" and not is_real_value(account.waba_id):
            return False
        if account.connection_status in BLOCKING_CONNECTION_STATUSES:
            return False
        return True

    async def is_salon_connected(self, salon_id: str) -> bool:
        """Returns whether a salon has an active, connected own WhatsApp Business account."""
        account = await self.get_salon_account(salon_id)
        return self._account_has_connected_own_number(account)

    async def configure_salon_connection(
        self,
        salon_id: str,
        tenant_id: str,
        connection_mode: str,
        connection_type: Optional[str] = None,
        phone_number: Optional[str] = None,
        phone_number_id: Optional[str] = None,
        waba_id: Optional[str] = None,
        fast2sms_sender_id: Optional[str] = None,
        display_name: Optional[str] = None,
        verify_with_provider: bool = True,
    ) -> SalonWhatsAppAccount:
        """
        Configures a salon's WhatsApp connection mode:
          - MYCHAIR_NUMBER: Salon uses MyChair's central shared WhatsApp number.
          - OWN_NUMBER: Salon connects its own WhatsApp number (COEXISTENCE or API_ONLY).
        Enforces cross-salon uniqueness for own-number registrations.
        Never exposes or fabricates verified/coexistence states without provider verification.
        """
        mode_norm = (connection_mode or "").strip().upper()
        if mode_norm not in {"OWN_NUMBER", "MYCHAIR_NUMBER"}:
            raise ValueError("connection_mode must be either 'OWN_NUMBER' or 'MYCHAIR_NUMBER'")

        account = await self.get_or_create_salon_account(salon_id, tenant_id)
        cfg = await self.get_provider_config()

        if mode_norm == "MYCHAIR_NUMBER":
            central_phone_id = (cfg.central_phone_number_id if cfg else None) or (
                settings.FAST2SMS_CENTRAL_PHONE_NUMBER_ID or settings.WHATSAPP_PHONE_NUMBER_ID or None
            )
            central_available = bool(is_real_value(central_phone_id))

            account.connection_mode = "MYCHAIR_NUMBER"
            account.connection_type = "SHARED_CENTRAL"
            account.provider = (cfg.provider if cfg else None) or settings.resolved_whatsapp_provider or "fast2sms"
            account.status = "CONNECTED" if central_available else "PENDING"
            account.connection_status = "ACTIVE" if central_available else "PHONE_SETUP_REQUIRED"
            account.verification_status = "VERIFIED" if central_available else "PENDING"
            account.coexistence_eligible = False
            account.coexistence_status = "NOT_APPLICABLE"
            account.last_error = None if central_available else "Central MyChair WhatsApp number is not configured yet."
            if central_available and not account.connected_at:
                account.connected_at = now_utc()
            account.disconnected_at = None
            await account.save()
            return account

        # Mode A: OWN_NUMBER
        ctype_norm = (connection_type or "API_ONLY").strip().upper()
        if ctype_norm not in {"COEXISTENCE", "API_ONLY"}:
            raise ValueError("For OWN_NUMBER, connection_type must be 'COEXISTENCE' or 'API_ONLY'")

        if not is_valid_whatsapp_phone(phone_number):
            raise ValueError("A valid WhatsApp Business phone number is required for OWN_NUMBER mode.")
        norm_phone = normalize_phone_number(phone_number)

        clean_phone_id = phone_number_id.strip() if is_real_value(phone_number_id) else None
        clean_waba_id = waba_id.strip() if is_real_value(waba_id) else None
        clean_sender_id = fast2sms_sender_id.strip() if is_real_value(fast2sms_sender_id) else None

        if not clean_phone_id:
            raise ValueError("WhatsApp phone_number_id is required for OWN_NUMBER mode.")

        # Enforce cross-salon isolation across all active own-number registrations
        await self._assert_own_number_available(salon_id, clean_phone_id, norm_phone)

        provider_name = (cfg.provider if cfg else None) or "fast2sms"
        api_key = await self._resolve_central_fast2sms_api_key(cfg)

        verification_status = "PENDING"
        conn_status = "VERIFICATION_REQUIRED" if ctype_norm == "API_ONLY" else "COEXISTENCE_REQUIRED"
        acc_status = "PENDING"
        coexistence_eligible = False
        coexistence_status = "PENDING_ONBOARDING" if ctype_norm == "COEXISTENCE" else "NOT_APPLICABLE"
        quality_rating = None
        messaging_limit = None
        platform_type = None
        provider_meta: Dict[str, Any] = {}
        last_error = None

        if verify_with_provider and api_key:
            sync_res = await self.fast2sms_provider.fetch_numbers(api_key, clean_phone_id)
            if sync_res.get("success"):
                matched = next(
                    (
                        n
                        for n in (sync_res.get("numbers") or [])
                        if (n.get("phone_number_id") == clean_phone_id)
                        or (normalize_phone_number(n.get("phone_number")) == norm_phone)
                    ),
                    None,
                )
                if matched:
                    provider_meta = matched.get("raw") or {}
                    clean_waba_id = matched.get("waba_id") or clean_waba_id
                    clean_sender_id = matched.get("fast2sms_sender_id") or clean_sender_id
                    display_name = display_name or matched.get("verified_name")
                    quality_rating = matched.get("quality_rating")
                    messaging_limit = matched.get("messaging_limit")
                    platform_type = matched.get("platform_type")
                    prov_conn = str(matched.get("connection_status") or "").upper()
                    name_st = str(matched.get("name_status") or "").upper()

                    if prov_conn == "CONNECTED":
                        if ctype_norm == "COEXISTENCE":
                            # Only mark Coexistence CONNECTED when provider explicitly confirms coexistence/app bridge
                            if "COEXIST" in str(platform_type or "").upper() or "SMB" in str(platform_type or "").upper():
                                coexistence_eligible = True
                                coexistence_status = "CONNECTED"
                                verification_status = "VERIFIED"
                                conn_status = "ACTIVE"
                                acc_status = "CONNECTED"
                            else:
                                coexistence_eligible = False
                                coexistence_status = "VERIFICATION_REQUIRED"
                                verification_status = "VERIFIED" if name_st == "APPROVED" else "PENDING"
                                conn_status = "COEXISTENCE_REQUIRED"
                                acc_status = "COEXISTENCE_REQUIRED"
                                last_error = (
                                    "Number is registered on Fast2SMS Cloud API, but Coexistence mobile-app pairing "
                                    "must be verified through the live Meta Embedded Signup + Fast2SMS Coexistence flow."
                                )
                        else:
                            verification_status = "VERIFIED"
                            conn_status = "ACTIVE"
                            acc_status = "CONNECTED"
                    else:
                        verification_status = "PENDING"
                        conn_status = "VERIFICATION_REQUIRED"
                        acc_status = "VERIFICATION_REQUIRED"
                        last_error = f"Fast2SMS reports number status '{prov_conn or 'UNKNOWN'}'."
                else:
                    last_error = "Phone Number ID not yet found in Fast2SMS account. Complete onboarding in Fast2SMS."
            else:
                last_error = sync_res.get("error_message")

        account.connection_mode = "OWN_NUMBER"
        account.connection_type = ctype_norm
        account.provider = provider_name
        account.waba_id = clean_waba_id
        account.phone_number_id = clean_phone_id
        account.business_phone_number = norm_phone
        account.fast2sms_sender_id = clean_sender_id
        account.display_name = display_name or account.display_name or "Salon WhatsApp"
        account.status = acc_status
        account.connection_status = conn_status
        account.verification_status = verification_status
        account.coexistence_eligible = coexistence_eligible
        account.coexistence_status = coexistence_status
        account.quality_rating = quality_rating
        account.messaging_limit = messaging_limit
        account.platform_type = platform_type
        account.last_synced_at = now_utc()
        account.last_error = last_error
        if acc_status == "CONNECTED":
            account.connected_at = now_utc()
            account.disconnected_at = None
        await account.save()

        # Upsert WhatsAppNumberRegistration
        if _beanie_ready(WhatsAppNumberRegistration):
            reg = await WhatsAppNumberRegistration.find_one(
                {"salon_id": salon_id, "owner_scope": "SALON", "is_deleted": False}
            )
            if not reg:
                reg = WhatsAppNumberRegistration(
                    tenant_id=tenant_id,
                    salon_id=salon_id,
                    owner_scope="SALON",
                    provider=provider_name,
                    connection_type=ctype_norm,
                    phone_number=norm_phone,
                    phone_number_id=clean_phone_id,
                )
            reg.connection_type = ctype_norm
            reg.phone_number = norm_phone
            reg.phone_number_id = clean_phone_id
            reg.waba_id = clean_waba_id
            reg.fast2sms_sender_id = clean_sender_id
            reg.display_name = account.display_name
            reg.registration_status = acc_status
            reg.verification_status = verification_status
            reg.coexistence_status = coexistence_status
            reg.quality_rating = quality_rating
            reg.messaging_limit = messaging_limit
            reg.platform_type = platform_type
            reg.provider_metadata = provider_meta
            reg.active_own_number_key = (
                f"OWN:{clean_phone_id}"
                if acc_status != "DISCONNECTED"
                else f"INACTIVE:{salon_id}:{uuid.uuid4().hex}"
            )
            reg.last_synced_at = now_utc()
            try:
                await reg.save()
            except DuplicateKeyError:
                raise ValueError("This WhatsApp phone_number_id is already connected to another salon.")

        return account

    async def verify_own_number_with_provider(self, salon_id: str) -> SalonWhatsAppAccount:
        """Re-verifies a salon's connected own number against Fast2SMS `dlt_manager/whatsapp?type=number`."""
        account = await self.get_salon_account(salon_id)
        if not account or account.connection_mode != "OWN_NUMBER":
            raise ValueError("Salon is not configured for OWN_NUMBER mode.")
        return await self.configure_salon_connection(
            salon_id=salon_id,
            tenant_id=account.tenant_id or "default",
            connection_mode="OWN_NUMBER",
            connection_type=account.connection_type,
            phone_number=account.business_phone_number,
            phone_number_id=account.phone_number_id,
            waba_id=account.waba_id,
            fast2sms_sender_id=account.fast2sms_sender_id,
            display_name=account.display_name,
            verify_with_provider=True,
        )

    async def connect_salon_waba(
        self,
        salon_id: str,
        tenant_id: str,
        waba_id: Optional[str],
        phone_number_id: Optional[str],
        business_phone_number: Optional[str],
        display_name: Optional[str],
        access_token: str,
        connection_status: str = "ACTIVE",
        additional_auth_data: Optional[Dict[str, Any]] = None,
        connection_type: str = "API_ONLY",
        provider: Optional[str] = None,
        fast2sms_sender_id: Optional[str] = None,
    ) -> SalonWhatsAppAccount:
        """
        Connects or updates a salon's own WhatsApp Business Account configuration.
        Stores access tokens securely inside server-side database (never exposed to browser).
        """
        account = await self.get_or_create_salon_account(salon_id, tenant_id)

        auth_data = account.authorization_data or {}
        if access_token:
            auth_data["access_token"] = access_token
        auth_data["updated_at"] = now_utc().isoformat()
        if additional_auth_data:
            auth_data.update(additional_auth_data)

        clean_waba = waba_id if is_real_value(waba_id) else None
        clean_phone_id = phone_number_id if is_real_value(phone_number_id) else None
        clean_business_phone = business_phone_number if is_real_value(business_phone_number) else None

        await self._assert_own_number_available(salon_id, clean_phone_id, clean_business_phone)

        account.connection_mode = "OWN_NUMBER"
        account.connection_type = connection_type or "API_ONLY"
        account.provider = provider or account.provider or settings.resolved_whatsapp_provider
        account.waba_id = clean_waba
        account.phone_number_id = clean_phone_id
        account.business_phone_number = clean_business_phone
        if fast2sms_sender_id:
            account.fast2sms_sender_id = fast2sms_sender_id
        account.display_name = display_name or "Salon WhatsApp"
        account.authorization_data = auth_data
        account.connection_status = connection_status

        if connection_status in ("VERIFICATION_REQUIRED", "COEXISTENCE_REQUIRED", "PHONE_SELECTION_REQUIRED", "PHONE_SETUP_REQUIRED"):
            account.status = connection_status
            account.verification_status = "PENDING"
        elif is_real_value(clean_waba) and is_real_value(clean_phone_id) and is_real_value(clean_business_phone) and connection_status in ("ACTIVE", "CONNECTED", "VERIFIED"):
            account.status = "CONNECTED"
            account.verification_status = "VERIFIED"
            account.connected_at = now_utc()
            account.disconnected_at = None
        elif is_real_value(clean_waba) and not is_real_value(clean_phone_id):
            account.status = "AUTHORIZED"
            account.verification_status = "PENDING"
        else:
            account.status = "PHONE_SETUP_REQUIRED"
            account.verification_status = "UNVERIFIED"

        await account.save()
        if _beanie_ready(WhatsAppNumberRegistration) and clean_phone_id:
            norm_biz = normalize_phone_number(clean_business_phone) or (clean_business_phone or "")
            reg = await WhatsAppNumberRegistration.find_one(
                {"salon_id": salon_id, "owner_scope": "SALON", "is_deleted": False}
            )
            if not reg:
                reg = WhatsAppNumberRegistration(
                    tenant_id=tenant_id,
                    salon_id=salon_id,
                    owner_scope="SALON",
                    provider=account.provider,
                    connection_type=account.connection_type,
                    phone_number=norm_biz,
                    phone_number_id=clean_phone_id,
                )
            reg.phone_number = norm_biz
            reg.phone_number_id = clean_phone_id
            reg.waba_id = clean_waba
            reg.fast2sms_sender_id = account.fast2sms_sender_id
            reg.display_name = account.display_name
            reg.registration_status = account.status
            reg.verification_status = account.verification_status
            reg.active_own_number_key = (
                f"OWN:{clean_phone_id}"
                if account.status != "DISCONNECTED"
                else f"INACTIVE:{salon_id}:{uuid.uuid4().hex}"
            )
            reg.last_synced_at = now_utc()
            try:
                await reg.save()
            except DuplicateKeyError:
                raise ValueError("This WhatsApp phone_number_id is already connected to another salon.")
        logger.info("Salon %s WhatsApp status set to %s (connection_status=%s)", salon_id, account.status, connection_status)
        return account

    async def exchange_embedded_signup_code(
        self,
        salon_id: str,
        tenant_id: str,
        code: Optional[str] = None,
        waba_id: Optional[str] = None,
        phone_number_id: Optional[str] = None,
    ) -> SalonWhatsAppAccount:
        """
        Exchanges Meta Embedded Signup authorization code for a system access token,
        fetches & validates WABA and phone details directly from Meta Graph API,
        checks for WhatsApp Business App mobile coexistence requirements,
        and securely persists credentials to SalonWhatsAppAccount associated with salon_id and tenant_id.
        """
        access_token = None
        expires_in = None
        app_id = settings.META_APP_ID or settings.WHATSAPP_PHONE_NUMBER_ID
        app_secret = settings.WHATSAPP_APP_SECRET

        logger.info(
            "code_present=%s credential_path=AUTH_CODE",
            str(bool(code)).lower(),
        )

        if code:
            logger.info("OAuth_code_exchange_called=true")
            if app_id and app_secret:
                url = "https://graph.facebook.com/v25.0/oauth/access_token"
                params = {
                    "client_id": app_id,
                    "client_secret": app_secret,
                    "code": code,
                    "redirect_uri": settings.META_OAUTH_REDIRECT_URI,
                    "grant_type": "authorization_code",
                }

                try:
                    import httpx
                    async with httpx.AsyncClient(timeout=12.0) as client:
                        resp = await client.get(url, params=params)
                        body = resp.json()

                        logger.info(
                            "Meta OAuth Exchange: credential_path=AUTH_CODE redirect_uri_parameter_present=true redirect_uri_length=0 code_present=true HTTP_status=%s Meta_error_code=%s Meta_error_subcode=%s fbtrace_id=%s",
                            resp.status_code,
                            body.get("error", {}).get("code"),
                            body.get("error", {}).get("error_subcode"),
                            body.get("error", {}).get("fbtrace_id"),
                        )

                        if resp.status_code == 200 and "access_token" in body:
                            access_token = body["access_token"]
                            expires_in = body.get("expires_in")
                        else:
                            err_obj = body.get("error", {}) if isinstance(body, dict) else {}
                            error_msg = err_obj.get("message") or f"Meta OAuth token exchange failed (HTTP {resp.status_code})"
                            raise ValueError(f"Meta authorization exchange failed: {error_msg}")
                except httpx.HTTPError as exc:
                    raise ValueError(f"Network error exchanging code with Meta: {str(exc)}")

        if not access_token:
            access_token = settings.whatsapp_bearer_token

        if not access_token:
            raise ValueError("No access token acquired from Meta Embedded Signup code exchange.")

        fetched_waba_id = waba_id if is_real_value(waba_id) else None
        fetched_phone_id = phone_number_id if is_real_value(phone_number_id) else None
        business_phone = None
        display_name = None
        connection_status = "ACTIVE"
        meta_raw: Dict[str, Any] = {}

        if access_token and access_token.startswith("EAA"):
            import httpx
            headers = {"Authorization": f"Bearer {access_token}"}
            api_ver = settings.WHATSAPP_API_VERSION

            if not fetched_waba_id:
                try:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        waba_resp = await client.get(f"https://graph.facebook.com/{api_ver}/me/client_whatsapp_business_accounts", headers=headers)
                        waba_data = waba_resp.json()
                        data_list = waba_data.get("data", [])
                        if data_list and isinstance(data_list, list):
                            if len(data_list) == 1:
                                fetched_waba_id = data_list[0].get("id")
                            elif len(data_list) > 1:
                                if waba_id and is_real_value(waba_id):
                                    matched = next((w for w in data_list if w.get("id") == waba_id), None)
                                    if matched:
                                        fetched_waba_id = matched.get("id")
                                if not fetched_waba_id:
                                    connection_status = "PHONE_SELECTION_REQUIRED"
                except Exception as exc:
                    logger.warning("Could not auto-resolve WABA ID: %s", exc)

            if fetched_waba_id and connection_status != "PHONE_SELECTION_REQUIRED":
                try:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        phone_url = f"https://graph.facebook.com/{api_ver}/{fetched_waba_id}/phone_numbers?fields=id,display_phone_number,verified_name,code_verification_status,status,quality_rating,name_status"
                        p_resp = await client.get(phone_url, headers=headers)
                        p_data = p_resp.json()
                        meta_raw["phone_numbers"] = p_data

                        phones = p_data.get("data", [])
                        selected_phone = None
                        if phones and isinstance(phones, list):
                            if fetched_phone_id and is_real_value(fetched_phone_id):
                                selected_phone = next((p for p in phones if p.get("id") == fetched_phone_id), None)
                            elif len(phones) == 1:
                                selected_phone = phones[0]
                            elif len(phones) > 1:
                                connection_status = "PHONE_SELECTION_REQUIRED"

                        if selected_phone:
                            fetched_phone_id = selected_phone.get("id")
                            business_phone = selected_phone.get("display_phone_number")
                            display_name = selected_phone.get("verified_name") or selected_phone.get("display_name")

                            ver_status = selected_phone.get("code_verification_status")
                            p_status = selected_phone.get("status")
                            if ver_status and ver_status != "VERIFIED":
                                connection_status = "VERIFICATION_REQUIRED"
                            elif p_status in ("MIGRATION_REQUIRED", "COEXISTENCE_REQUIRED"):
                                connection_status = "COEXISTENCE_REQUIRED"
                            elif p_status in ("UNVERIFIED", "NOT_VERIFIED"):
                                connection_status = "VERIFICATION_REQUIRED"
                        elif connection_status != "PHONE_SELECTION_REQUIRED" and not fetched_phone_id:
                            connection_status = "PHONE_SETUP_REQUIRED"
                except Exception as exc:
                    logger.warning("Could not query Meta phone numbers for WABA %s: %s", fetched_waba_id, exc)

        clean_waba = fetched_waba_id if is_real_value(fetched_waba_id) else None
        clean_phone = fetched_phone_id if is_real_value(fetched_phone_id) else None
        clean_biz_phone = business_phone if is_real_value(business_phone) else None

        if not clean_waba or not clean_phone or not clean_biz_phone:
            if connection_status not in ("COEXISTENCE_REQUIRED", "VERIFICATION_REQUIRED", "PHONE_SELECTION_REQUIRED"):
                connection_status = "AUTHORIZED" if clean_waba else "PHONE_SETUP_REQUIRED"

        additional_data = {
            "token_expires_in": expires_in,
            "meta_raw": meta_raw,
        }

        account = await self.connect_salon_waba(
            salon_id=salon_id,
            tenant_id=tenant_id,
            waba_id=clean_waba,
            phone_number_id=clean_phone,
            business_phone_number=clean_biz_phone,
            display_name=display_name or "Salon WhatsApp",
            access_token=access_token,
            connection_status=connection_status,
            additional_auth_data=additional_data,
            provider="meta",
        )

        return account

    async def disconnect_salon_waba(self, salon_id: str) -> Optional[SalonWhatsAppAccount]:
        """Disconnects WhatsApp integration for a salon."""
        account = await self.get_salon_account(salon_id)
        if account:
            account.status = "DISCONNECTED"
            account.disconnected_at = now_utc()
            await account.save()
            if _beanie_ready(WhatsAppNumberRegistration):
                await WhatsAppNumberRegistration.find(
                    {"salon_id": salon_id, "owner_scope": "SALON", "is_deleted": False}
                ).update(
                    {
                        "$set": {
                            "registration_status": "DISCONNECTED",
                            "active_own_number_key": f"INACTIVE:{salon_id}:{uuid.uuid4().hex}",
                            "updated_at": now_utc(),
                        }
                    }
                )
            logger.info("Salon %s WhatsApp disconnected", salon_id)
        return account

    async def _resolve_credentials(self, salon_id: str) -> Tuple[Optional[str], Optional[str], Optional[SalonWhatsAppAccount]]:
        """Resolves Phone Number ID and Access Token for a specific salon's own number."""
        account = await self.get_salon_account(salon_id)
        if not account:
            return None, None, None

        if await self.is_salon_connected(salon_id):
            token = (account.authorization_data or {}).get("access_token")
            if not token:
                provider_name = account.provider if isinstance(getattr(account, "provider", None), str) else settings.resolved_whatsapp_provider
                if provider_name == "fast2sms":
                    cfg = await self.get_provider_config()
                    token = await self._resolve_central_fast2sms_api_key(cfg)
                else:
                    token = settings.whatsapp_bearer_token
            if is_real_value(account.phone_number_id) and token:
                return account.phone_number_id, token, account

        return None, None, account

    async def _resolve_platform_credentials(self) -> SenderCredentials:
        cfg = await self.get_provider_config()
        fast2sms_key = await self._resolve_central_fast2sms_api_key(cfg)
        provider_pref = (cfg.provider if cfg and isinstance(cfg.provider, str) else settings.resolved_whatsapp_provider)

        if provider_pref == "fast2sms" or (is_real_value(fast2sms_key) and settings.WHATSAPP_PROVIDER != "meta"):
            phone_id = (cfg.central_phone_number_id if cfg else None) or settings.FAST2SMS_CENTRAL_PHONE_NUMBER_ID or settings.WHATSAPP_PHONE_NUMBER_ID
            waba_id = (cfg.central_waba_id if cfg else None) or settings.FAST2SMS_CENTRAL_WABA_ID or settings.WHATSAPP_BUSINESS_ACCOUNT_ID
            central_phone = (cfg.central_phone_number if cfg else None) or settings.FAST2SMS_CENTRAL_PHONE_NUMBER
            central_sender_id = (cfg.fast2sms_sender_id if cfg else None) or settings.FAST2SMS_CENTRAL_SENDER_ID
            return SenderCredentials(
                phone_number_id=phone_id if is_real_value(phone_id) else None,
                access_token=fast2sms_key if is_real_value(fast2sms_key) else None,
                waba_id=waba_id if is_real_value(waba_id) else None,
                sender_type="PLATFORM",
                salon_account=None,
                provider="fast2sms",
                connection_mode="MYCHAIR_NUMBER",
                connection_type="SHARED_CENTRAL",
                sender_number=normalize_phone_number(central_phone) or None,
                fast2sms_sender_id=central_sender_id if is_real_value(central_sender_id) else None,
            )

        phone_id = settings.WHATSAPP_PHONE_NUMBER_ID if is_real_value(settings.WHATSAPP_PHONE_NUMBER_ID) else None
        token = settings.whatsapp_bearer_token if is_real_value(settings.whatsapp_bearer_token) else None
        waba_id = settings.WHATSAPP_BUSINESS_ACCOUNT_ID if is_real_value(settings.WHATSAPP_BUSINESS_ACCOUNT_ID) else None
        return SenderCredentials(
            phone_number_id=phone_id,
            access_token=token,
            waba_id=waba_id,
            sender_type="PLATFORM",
            salon_account=None,
            provider="meta",
            connection_mode="MYCHAIR_NUMBER",
            connection_type="SHARED_CENTRAL",
            sender_number=normalize_phone_number(settings.FAST2SMS_CENTRAL_PHONE_NUMBER) or None,
        )

    async def resolve_sender_credentials(
        self, salon_id: Optional[str] = None, sender_mode: Optional[str] = None
    ) -> SenderCredentials:
        """
        Authoritative multi-salon WhatsApp sender credential resolver.

        Precedence:
          1. If salon has explicitly chosen connection_mode='OWN_NUMBER' (unless caller explicitly
             passed sender_mode='platform'), use that salon's own connected number strictly
             without falling back to MyChair's central number if disconnected.
          2. If salon has connection_mode='MYCHAIR_NUMBER' or no account, use central MyChair credentials
             when allowed by WHATSAPP_SENDER_MODE ('platform' or 'hybrid').
          3. In legacy unit tests where WHATSAPP_SENDER_MODE='platform' and salon has no string
             connection_mode='OWN_NUMBER', preserve exact legacy platform behavior.
        """
        explicit_mode = sender_mode.lower().strip() if isinstance(sender_mode, str) and sender_mode.strip() else None
        env_mode = (settings.WHATSAPP_SENDER_MODE or "platform").lower().strip()
        mode = explicit_mode or env_mode

        account = await self.get_salon_account(salon_id) if salon_id else None
        acc_conn_mode = getattr(account, "connection_mode", None)
        acc_conn_mode_str = acc_conn_mode.strip().upper() if isinstance(acc_conn_mode, str) else None

        # Salon explicitly configured for Mode A (OWN_NUMBER)
        if explicit_mode != "platform" and acc_conn_mode_str == "OWN_NUMBER" and account is not None:
            acc_provider = getattr(account, "provider", None)
            prov_name = acc_provider if isinstance(acc_provider, str) and acc_provider else settings.resolved_whatsapp_provider
            acc_ctype = getattr(account, "connection_type", None)
            ctype_str = acc_ctype if isinstance(acc_ctype, str) and acc_ctype else "API_ONLY"

            salon_phone, salon_token, _ = await self._resolve_credentials(salon_id)  # type: ignore[arg-type]
            if salon_phone and salon_token:
                return SenderCredentials(
                    phone_number_id=salon_phone,
                    access_token=salon_token,
                    waba_id=account.waba_id if isinstance(getattr(account, "waba_id", None), str) else None,
                    sender_type="SALON",
                    salon_account=account,
                    provider=prov_name,
                    connection_mode="OWN_NUMBER",
                    connection_type=ctype_str,
                    sender_number=normalize_phone_number(account.business_phone_number) or account.business_phone_number,
                    fast2sms_sender_id=account.fast2sms_sender_id if isinstance(getattr(account, "fast2sms_sender_id", None), str) else None,
                )
            # Disconnected / unverified OWN_NUMBER — must NOT silently use central MyChair number
            return SenderCredentials(
                phone_number_id=account.phone_number_id if isinstance(getattr(account, "phone_number_id", None), str) else None,
                access_token=None,
                waba_id=account.waba_id if isinstance(getattr(account, "waba_id", None), str) else None,
                sender_type="SALON",
                salon_account=account,
                provider=prov_name,
                connection_mode="OWN_NUMBER",
                connection_type=ctype_str,
                sender_number=normalize_phone_number(account.business_phone_number) or None,
                error_reason="DISCONNECTED_NUMBER",
            )

        if mode == "platform":
            platform_creds = await self._resolve_platform_credentials()
            if platform_creds.is_valid:
                platform_creds.salon_account = account
                return platform_creds

            # Fallback in unconfigured unit-test environments when salon credentials are mocked
            if salon_id:
                try:
                    s_phone, s_token, s_acc = await self._resolve_credentials(salon_id)
                    if s_phone and s_token:
                        return SenderCredentials(
                            phone_number_id=s_phone,
                            access_token=s_token,
                            waba_id=s_acc.waba_id if s_acc else None,
                            sender_type="SALON",
                            salon_account=s_acc,
                            provider="meta",
                            connection_mode="OWN_NUMBER",
                            connection_type="API_ONLY",
                        )
                except Exception:
                    pass

            platform_creds.salon_account = account
            return platform_creds

        if mode == "hybrid":
            if salon_id:
                salon_phone, salon_token, acc = await self._resolve_credentials(salon_id)
                if salon_phone and salon_token and acc is not None:
                    acc_prov = acc.provider if isinstance(getattr(acc, "provider", None), str) else settings.resolved_whatsapp_provider
                    return SenderCredentials(
                        phone_number_id=salon_phone,
                        access_token=salon_token,
                        waba_id=acc.waba_id if isinstance(getattr(acc, "waba_id", None), str) else None,
                        sender_type="SALON",
                        salon_account=acc,
                        provider=acc_prov,
                        connection_mode="OWN_NUMBER",
                        connection_type=acc.connection_type if isinstance(getattr(acc, "connection_type", None), str) else "API_ONLY",
                        sender_number=normalize_phone_number(acc.business_phone_number) or None,
                    )
            platform_creds = await self._resolve_platform_credentials()
            platform_creds.salon_account = account
            return platform_creds

        # 'salon' mode: require salon credentials only
        if not salon_id:
            return SenderCredentials(
                phone_number_id=None,
                access_token=None,
                waba_id=None,
                sender_type="SALON",
                salon_account=None,
                provider=settings.resolved_whatsapp_provider,
                connection_mode="OWN_NUMBER",
                error_reason="DISCONNECTED_NUMBER",
            )

        salon_phone, salon_token, acc = await self._resolve_credentials(salon_id)
        return SenderCredentials(
            phone_number_id=salon_phone,
            access_token=salon_token,
            waba_id=acc.waba_id if acc and isinstance(getattr(acc, "waba_id", None), str) else None,
            sender_type="SALON",
            salon_account=acc,
            provider=(acc.provider if acc and isinstance(getattr(acc, "provider", None), str) else settings.resolved_whatsapp_provider),
            connection_mode="OWN_NUMBER",
            error_reason=None if (salon_phone and salon_token) else "DISCONNECTED_NUMBER",
        )

    async def check_customer_opt_in(self, customer_id: Optional[str]) -> bool:
        """Verifies if customer has opted out of WhatsApp messages."""
        if not customer_id:
            return True
        try:
            cust = await Customer.find_one({"_id": PydanticObjectId(customer_id), "is_deleted": False})
            if cust and (cust.whatsapp_opt_out or not cust.whatsapp_opt_in):
                return False
        except Exception:
            pass
        return True

    async def sync_provider_templates(
        self,
        salon_id: Optional[str] = None,
        phone_number_id: Optional[str] = None,
        owner_scope: Optional[str] = None,
    ) -> List[WhatsAppTemplate]:
        """Syncs approved/pending WhatsApp templates from Fast2SMS into `whatsapp_templates`."""
        cfg = await self.get_provider_config()
        api_key = await self._resolve_central_fast2sms_api_key(cfg)
        if not api_key:
            raise ValueError("Fast2SMS API key is not configured.")

        target_scope = owner_scope or ("SALON" if salon_id else "CENTRAL_PLATFORM")
        res = await self.fast2sms_provider.fetch_templates(api_key, phone_number_id=phone_number_id)
        if not res.get("success"):
            raise ValueError(res.get("error_message") or "Failed to sync templates from Fast2SMS")

        synced: List[WhatsAppTemplate] = []
        if not _beanie_ready(WhatsAppTemplate):
            return synced

        for item in res.get("templates") or []:
            tpl_name = item.get("template_name")
            if not tpl_name:
                continue
            query: Dict[str, Any] = {
                "provider": "fast2sms",
                "owner_scope": target_scope,
                "template_name": tpl_name,
                "language": item.get("language") or "en",
                "is_deleted": False,
            }
            if salon_id:
                query["salon_id"] = salon_id
            elif item.get("waba_id"):
                query["waba_id"] = item.get("waba_id")

            existing = await WhatsAppTemplate.find_one(query)
            if not existing:
                existing = WhatsAppTemplate(
                    tenant_id=salon_id or "platform",
                    salon_id=salon_id,
                    owner_scope=target_scope,
                    provider="fast2sms",
                    template_name=tpl_name,
                    language=item.get("language") or "en",
                )
            existing.waba_id = item.get("waba_id") or existing.waba_id
            existing.phone_number_id = item.get("phone_number_id") or phone_number_id or existing.phone_number_id
            existing.provider_template_id = item.get("provider_template_id") or existing.provider_template_id
            existing.meta_template_id = item.get("meta_template_id") or existing.meta_template_id
            existing.category = item.get("category") or "UTILITY"
            existing.approval_status = item.get("approval_status") or "PENDING"
            existing.var_count = int(item.get("var_count") or 0)
            existing.header_type = item.get("header_type") or "NONE"
            existing.body_text = item.get("body_text")
            existing.components = item.get("components") or []
            existing.last_synced_at = now_utc()
            await existing.save()
            synced.append(existing)

        return synced

    async def list_templates_for_salon(self, salon_id: str) -> Dict[str, Any]:
        """
        Lists templates accessible to `salon_id` strictly respecting WABA ownership:
          - Mode B (MYCHAIR_NUMBER): Central platform approved templates + salon customizations.
          - Mode A (OWN_NUMBER): Salon's own WABA templates + salon customizations.
        """
        account = await self.get_salon_account(salon_id)
        mode = getattr(account, "connection_mode", None)
        mode_str = mode if isinstance(mode, str) else "MYCHAIR_NUMBER"

        templates: List[WhatsAppTemplate] = []
        configs: List[SalonWhatsAppTemplateConfig] = []

        if _beanie_ready(WhatsAppTemplate):
            if mode_str == "OWN_NUMBER":
                or_filters: List[Dict[str, Any]] = [{"salon_id": salon_id, "owner_scope": "SALON"}]
                if account and is_real_value(account.waba_id):
                    or_filters.append({"waba_id": account.waba_id, "owner_scope": "SALON"})
                templates = await WhatsAppTemplate.find({"$or": or_filters, "is_deleted": False}).to_list()
            else:
                templates = await WhatsAppTemplate.find(
                    {"owner_scope": "CENTRAL_PLATFORM", "is_deleted": False}
                ).to_list()

        if _beanie_ready(SalonWhatsAppTemplateConfig):
            configs = await SalonWhatsAppTemplateConfig.find(
                {"salon_id": salon_id, "is_deleted": False}
            ).to_list()

        return {
            "connection_mode": mode_str,
            "templates": templates,
            "salon_configs": configs,
        }

    async def set_salon_template_config(
        self,
        salon_id: str,
        tenant_id: str,
        purpose: str,
        template_name: str,
        language: str = "en",
        custom_variables: Optional[Dict[str, str]] = None,
        is_enabled: bool = True,
    ) -> SalonWhatsAppTemplateConfig:
        """
        Assigns an approved WhatsApp template to a salon's message purpose and stores
        salon-specific variable customizations compatible with the approved Meta structure.
        Blocks unapproved templates and cross-salon template access.
        """
        purpose_norm = purpose.strip().lower()
        account = await self.get_or_create_salon_account(salon_id, tenant_id)
        mode_str = account.connection_mode if isinstance(account.connection_mode, str) else "MYCHAIR_NUMBER"

        template_doc: Optional[WhatsAppTemplate] = None
        if _beanie_ready(WhatsAppTemplate):
            allowed_scope = "SALON" if mode_str == "OWN_NUMBER" else "CENTRAL_PLATFORM"
            query: Dict[str, Any] = {
                "$or": [{"template_name": template_name}, {"provider_template_id": template_name}],
                "owner_scope": allowed_scope,
                "is_deleted": False,
            }
            if allowed_scope == "SALON":
                query["salon_id"] = salon_id
            template_doc = await WhatsAppTemplate.find_one(query)
            if not template_doc:
                raise ValueError(
                    f"Template '{template_name}' is not registered under your {mode_str} WABA."
                )
            if template_doc.approval_status != "APPROVED":
                raise ValueError(
                    f"Template '{template_name}' is '{template_doc.approval_status}' and cannot be activated until APPROVED."
                )

        if not _beanie_ready(SalonWhatsAppTemplateConfig):
            raise RuntimeError("Database not initialized")

        cfg = await SalonWhatsAppTemplateConfig.find_one(
            {"salon_id": salon_id, "purpose": purpose_norm, "is_deleted": False}
        )
        if not cfg:
            cfg = SalonWhatsAppTemplateConfig(
                tenant_id=tenant_id,
                salon_id=salon_id,
                purpose=purpose_norm,
                template_name=template_doc.template_name if template_doc else template_name,
            )
        cfg.template_ref_id = str(template_doc.id) if template_doc else None
        cfg.provider_template_id = template_doc.provider_template_id if template_doc else None
        cfg.template_name = template_doc.template_name if template_doc else template_name
        cfg.language = language or (template_doc.language if template_doc else "en")
        cfg.custom_variables = custom_variables or {}
        cfg.is_enabled = is_enabled
        await cfg.save()

        # Keep SalonWhatsAppAccount.templates synced for backward compatibility
        updated_templates = dict(account.templates or {})
        updated_templates[purpose_norm] = cfg.template_name
        account.templates = updated_templates
        await account.save()

        return cfg

    async def _resolve_template_for_dispatch(
        self,
        salon_id: str,
        creds: SenderCredentials,
        message_type: str,
        template_name: str,
        language_code: str,
        template_variables: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Resolves template metadata, enforces approval status when template registry exists,
        merges salon-specific safe variable customizations, and computes estimated cost.
        """
        purpose_key = _purpose_from_message_type(message_type)
        effective_name = (template_name or "").strip()
        effective_lang = language_code
        provider_template_id: Optional[str] = None
        category = _default_category_for_message_type(message_type)
        merged_vars = dict(template_variables) if isinstance(template_variables, dict) else template_variables

        if _beanie_ready(SalonWhatsAppTemplateConfig):
            salon_cfg = await SalonWhatsAppTemplateConfig.find_one(
                {"salon_id": salon_id, "purpose": purpose_key, "is_deleted": False}
            )
            if salon_cfg:
                if not salon_cfg.is_enabled:
                    return {
                        "blocked": True,
                        "error_code": "TEMPLATE_DISABLED",
                        "error_message": f"WhatsApp template for '{purpose_key}' is disabled for this salon.",
                        "template_name": effective_name,
                        "template_category": category,
                    }
                if salon_cfg.template_name and (not effective_name or effective_name == "hello_world"):
                    effective_name = salon_cfg.template_name
                if salon_cfg.provider_template_id:
                    provider_template_id = salon_cfg.provider_template_id
                if salon_cfg.language:
                    effective_lang = salon_cfg.language
                if isinstance(salon_cfg.custom_variables, dict) and salon_cfg.custom_variables:
                    merged_vars = dict(salon_cfg.custom_variables)
                    if isinstance(template_variables, dict):
                        # Caller's dynamic transaction data takes precedence over static salon defaults
                        merged_vars.update(template_variables)

        if _beanie_ready(WhatsAppTemplate):
            scope = "SALON" if creds.connection_mode == "OWN_NUMBER" else "CENTRAL_PLATFORM"
            tpl_query: Dict[str, Any] = {
                "owner_scope": scope,
                "is_deleted": False,
                "$or": [
                    {"template_name": effective_name},
                    {"provider_template_id": effective_name},
                ],
            }
            if scope == "SALON":
                tpl_query["salon_id"] = salon_id
            tpl_doc = await WhatsAppTemplate.find_one(tpl_query)
            if tpl_doc:
                if tpl_doc.approval_status != "APPROVED":
                    return {
                        "blocked": True,
                        "error_code": "UNAPPROVED_TEMPLATE",
                        "error_message": f"WhatsApp template '{tpl_doc.template_name}' is {tpl_doc.approval_status} and cannot be sent.",
                        "template_name": tpl_doc.template_name,
                        "template_category": tpl_doc.category or category,
                    }
                effective_name = tpl_doc.template_name
                provider_template_id = tpl_doc.provider_template_id or provider_template_id
                category = str(tpl_doc.category or category).strip().upper()
                effective_lang = tpl_doc.language or effective_lang
            elif creds.provider == "fast2sms":
                # If templates have been registered/synced for this scope and the requested template isn't one of them
                has_any = await WhatsAppTemplate.find({"owner_scope": scope, "is_deleted": False}).count()
                if has_any > 0 and not effective_name.isdigit():
                    return {
                        "blocked": True,
                        "error_code": "UNAPPROVED_TEMPLATE",
                        "error_message": f"Template '{effective_name}' is not an approved Fast2SMS template for {scope}.",
                        "template_name": effective_name,
                        "template_category": category,
                    }

        if not provider_template_id and creds.provider == "fast2sms" and effective_name.isdigit():
            provider_template_id = effective_name

        provider_cfg = await self.get_provider_config()
        rates, currency = await self._get_category_rates(provider_cfg)
        category_upper = str(category or "UTILITY").strip().upper()
        est_cost = float(rates.get(category_upper, rates.get("UTILITY", 0.0)))

        return {
            "blocked": False,
            "template_name": effective_name,
            "provider_template_id": provider_template_id,
            "language": effective_lang,
            "template_category": category_upper,
            "template_variables": merged_vars,
            "estimated_cost": est_cost,
            "currency": currency,
        }

    async def _claim_stale_sending_log(self, existing: Any, cutoff_time: datetime) -> bool:
        """
        Atomically claim a stale SENDING log using a conditional update.
        Succeeds only if the record is still status=SENDING, no provider ID, older than 15 minutes.
        """
        log_id = getattr(existing, "id", None) or getattr(existing, "_id", None)
        if not log_id:
            return False

        st = (getattr(existing, "status", "") or "").upper()
        claim_filter = {
            "_id": log_id,
            "status": "SENDING" if st == "SENDING" else st,
            "wamid": {"$in": [None, ""]},
            "meta_message_id": {"$in": [None, ""]},
            "created_at": {"$lte": cutoff_time},
            "is_deleted": False,
        }
        update_doc = {
            "$set": {
                "status": "FAILED",
                "delivery_status": "failed",
                "failed_at": now_utc(),
                "error_message": "STALE_SENDING_RECOVERED",
            }
        }

        try:
            query = WhatsAppMessageLog.find(claim_filter)
            update_fn = getattr(query, "update", None)
            if callable(update_fn):
                res = update_fn(update_doc)
                if inspect.isawaitable(res):
                    res = await res
            else:
                return False

            mod_count = getattr(res, "modified_count", None)
            if isinstance(mod_count, int):
                claimed = mod_count > 0
            else:
                matched_count = getattr(res, "matched_count", None)
                if isinstance(matched_count, int):
                    claimed = matched_count > 0
                else:
                    claimed = bool(res)

            if claimed:
                existing.status = "FAILED"
                existing.delivery_status = "failed"
                existing.failed_at = now_utc()
                existing.error_message = "STALE_SENDING_RECOVERED"
                return True

            return False
        except Exception as claim_err:
            logger.warning("Failed to atomically claim stale SENDING log %s: %s", log_id, claim_err)
            return False

    async def _upsert_usage_ledger(
        self,
        log: WhatsAppMessageLog,
        creds: SenderCredentials,
        template_category: str,
        message_purpose: str,
        estimated_cost: float,
        currency: str,
        billable: bool,
        provider_status: str,
    ) -> Optional[WhatsAppUsageLedger]:
        if not _beanie_ready(WhatsAppUsageLedger):
            return None
        msg_id = str(getattr(log, "id", "") or "")
        if not msg_id:
            return None

        now = now_utc()
        existing = await WhatsAppUsageLedger.find_one({"message_id": msg_id, "is_deleted": False})
        if existing:
            existing.provider_message_id = getattr(log, "provider_message_id", None) or getattr(log, "wamid", None) or existing.provider_message_id
            existing.provider_request_id = getattr(log, "provider_request_id", None) or existing.provider_request_id
            existing.provider_status = provider_status
            existing.billable = billable
            if estimated_cost > 0:
                existing.estimated_cost = estimated_cost
            if log.sent_at and not existing.sent_at:
                existing.sent_at = log.sent_at
            if log.delivered_at and not existing.delivered_at:
                existing.delivered_at = log.delivered_at
            if log.failed_at and not existing.failed_at:
                existing.failed_at = log.failed_at
            await existing.save()
            return existing

        entry = WhatsAppUsageLedger(
            tenant_id=getattr(log, "tenant_id", None) or "default",
            salon_id=log.salon_id,
            message_id=msg_id,
            provider_message_id=getattr(log, "provider_message_id", None) or getattr(log, "wamid", None),
            provider_request_id=getattr(log, "provider_request_id", None),
            provider=creds.provider,
            connection_mode=creds.connection_mode,
            sender_type=creds.sender_type,
            sender_number=creds.sender_number,
            sender_phone_number_id=creds.phone_number_id,
            recipient_number=log.phone_number,
            template_name=log.template_name,
            template_category=template_category,
            message_purpose=message_purpose,
            provider_status=provider_status,
            billable=billable,
            estimated_cost=estimated_cost,
            actual_cost=getattr(log, "actual_cost", None),
            currency=currency,
            sent_at=log.sent_at,
            delivered_at=log.delivered_at,
            failed_at=log.failed_at,
            billing_period=(log.sent_at or now).strftime("%Y-%m"),
        )
        try:
            await entry.insert()
            return entry
        except DuplicateKeyError:
            existing = await WhatsAppUsageLedger.find_one({"message_id": msg_id, "is_deleted": False})
            if existing:
                existing.provider_status = provider_status
                existing.billable = billable
                if estimated_cost > 0:
                    existing.estimated_cost = estimated_cost
                await existing.save()
            return existing

    async def _record_attempt(
        self,
        log: WhatsAppMessageLog,
        attempt_number: int,
        provider_name: str,
        idempotency_key: Optional[str],
        request_summary: Dict[str, Any],
        res: Dict[str, Any],
        next_retry_at: Optional[datetime] = None,
    ) -> None:
        if not _beanie_ready(WhatsAppMessageAttempt):
            return
        msg_id = str(getattr(log, "id", "") or "")
        if not msg_id:
            return
        attempt = WhatsAppMessageAttempt(
            tenant_id=getattr(log, "tenant_id", None) or "default",
            salon_id=log.salon_id,
            message_id=msg_id,
            attempt_number=attempt_number,
            provider=provider_name,
            idempotency_key=idempotency_key,
            request_summary=request_summary,
            http_status=res.get("status_code"),
            response_body=res.get("response_body"),
            success=bool(res.get("success")),
            error_category=res.get("error_category"),
            error_code=str(res.get("error_code")) if res.get("error_code") is not None else None,
            error_message=res.get("error_message"),
            retryable=bool(res.get("retryable", False)),
            next_retry_at=next_retry_at,
            attempted_at=now_utc(),
        )
        await attempt.insert()

    async def _upsert_conversation_thread(
        self,
        salon_id: str,
        tenant_id: Optional[str],
        customer_id: Optional[str],
        customer_phone: str,
        sender_phone_number_id: Optional[str],
        sender_number: Optional[str],
        connection_mode: str,
        outbound_log_id: Optional[str] = None,
        provider_message_id: Optional[str] = None,
        reference_type: Optional[str] = None,
        reference_id: Optional[str] = None,
        message_purpose: Optional[str] = None,
        is_inbound: bool = False,
    ) -> None:
        if not _beanie_ready(WhatsAppConversationThread):
            return
        if not customer_phone or not sender_phone_number_id or salon_id in {"", "UNASSIGNED", "incoming"}:
            return
        now = now_utc()
        thread = await WhatsAppConversationThread.find_one(
            {
                "salon_id": salon_id,
                "sender_phone_number_id": sender_phone_number_id,
                "customer_phone": customer_phone,
                "is_deleted": False,
            }
        )
        if not thread:
            thread = WhatsAppConversationThread(
                tenant_id=tenant_id or "default",
                salon_id=salon_id,
                customer_id=customer_id or None,
                customer_phone=customer_phone,
                sender_phone_number_id=sender_phone_number_id,
                sender_number=sender_number,
                connection_mode=connection_mode,
            )
        if customer_id and not thread.customer_id:
            thread.customer_id = customer_id
        if is_inbound:
            thread.last_inbound_at = now
            thread.session_window_expires_at = now + timedelta(hours=24)
        else:
            thread.last_outbound_at = now
            if outbound_log_id:
                thread.last_outbound_message_id = outbound_log_id
            if provider_message_id:
                thread.last_provider_message_id = provider_message_id
            if reference_type:
                thread.last_reference_type = reference_type
            if reference_id:
                thread.last_reference_id = reference_id
            if message_purpose:
                thread.last_message_purpose = message_purpose
        await thread.save()

    async def _enqueue_arq_retry(self, log: WhatsAppMessageLog, delay_seconds: int = 15) -> bool:
        """Offloads transient WhatsApp send retries to the ARQ background worker without blocking HTTP requests."""
        log_id = str(getattr(log, "id", "") or "")
        if not log_id or not getattr(settings, "REDIS_URI", ""):
            return False
        try:
            from app.db.redis import redis_client
            if not redis_client.is_initialized:
                return False
            from arq.connections import RedisSettings, create_pool

            pool = await create_pool(RedisSettings.from_dsn(settings.REDIS_URI))
            try:
                await pool.enqueue_job(
                    "process_whatsapp_message_job",
                    salon_id=log.salon_id,
                    customer_id=log.customer_id or None,
                    recipient_phone=log.phone_number,
                    message_type=log.message_type,
                    template_name=log.template_name or "",
                    language_code=log.template_language,
                    template_variables=log.template_variables,
                    reference_type=log.reference_type,
                    reference_id=log.reference_id,
                    tenant_id=log.tenant_id,
                    idempotency_key=getattr(log, "idempotency_key", None) or log_id,
                    existing_log_id=log_id,
                    _defer_by=timedelta(seconds=delay_seconds),
                )
            finally:
                await pool.close()
            return True
        except Exception as exc:
            logger.debug("ARQ retry enqueue unavailable (%s); falling back to bounded local retry.", exc)
            return False

    async def send_template_message(
        self,
        salon_id: str,
        customer_id: Optional[str],
        recipient_phone: str,
        message_type: str,
        template_name: str,
        language_code: Optional[str] = None,
        template_variables: Optional[Dict[str, Any]] = None,
        reference_type: Optional[str] = None,
        reference_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        components: Optional[List[Dict[str, Any]]] = None,
        attachment_type: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        message_purpose: Optional[str] = None,
        template_category: Optional[str] = None,
        max_retries: int = 2,
        existing_log_id: Optional[str] = None,
        retry_via_arq: bool = True,
    ) -> WhatsAppMessageLog:
        """
        Centralized multi-salon WhatsApp template message sending pipeline:
          1. Deduplication & idempotency check
          2. Resolve salon WhatsApp settings & sender credentials (Mode A vs Mode B)
          3. Validate phone & customer opt-in
          4. Verify approved template & merge salon-safe variables
          5. Dispatch via Fast2SMS or Meta provider with bounded retry on transient errors
          6. Persist provider IDs, attempt audit, usage ledger, and conversation thread
        """
        effective_language = (language_code or getattr(settings, "WHATSAPP_TEMPLATE_LANGUAGE", None) or "en").strip()
        effective_purpose = (message_purpose or message_type or "GENERAL").strip().upper()

        is_override = bool(settings.WHATSAPP_TEST_RECIPIENT_PHONE and settings.WHATSAPP_TEST_RECIPIENT_PHONE.strip())
        target_raw = settings.WHATSAPP_TEST_RECIPIENT_PHONE.strip() if is_override else (recipient_phone or "").strip()
        normalized_phone = normalize_phone_number(target_raw)

        deduplication_key = None
        if reference_type and reference_id and message_type:
            deduplication_key = f"{salon_id}:{reference_type}:{reference_id}:{message_type}"

        # 1. Deduplication & idempotency guard (or replay existing log on ARQ retry)
        existing_retry_log: Optional[WhatsAppMessageLog] = None
        if existing_log_id:
            try:
                existing_retry_log = await WhatsAppMessageLog.find_one(
                    {"_id": PydanticObjectId(existing_log_id), "is_deleted": False}
                )
            except Exception:
                existing_retry_log = None
            if existing_retry_log:
                st = (getattr(existing_retry_log, "status", "") or "").upper()
                if st in ("SENT", "DELIVERED", "READ"):
                    return existing_retry_log

        if not existing_retry_log:
            dedup_filters: List[Dict[str, Any]] = []
            if idempotency_key:
                dedup_filters.append({"salon_id": salon_id, "idempotency_key": idempotency_key, "is_deleted": False})
            if deduplication_key:
                dedup_filters.append({"deduplication_key": deduplication_key, "is_deleted": False})

            for dedup_query in dedup_filters:
                existing = await WhatsAppMessageLog.find_one(dedup_query, sort=[("created_at", -1)])
                if existing:
                    st = (getattr(existing, "status", "") or "").upper()
                    if st in ("SENT", "DELIVERED", "READ"):
                        logger.info("Skipping duplicate WhatsApp message send (already %s)", st)
                        return existing
                    if st == "FAILED" and "idempotency_key" in dedup_query:
                        err_code = str(getattr(existing, "error_code", "") or "")
                        if err_code in {"TIMEOUT", "RATE_LIMITED", "429", "500", "502", "503", "504", "TimeoutException"}:
                            existing_retry_log = existing
                            break
                    if st in ("QUEUED", "SENDING"):
                        has_id = any(
                            isinstance(v, str) and bool(v.strip())
                            for v in (
                                getattr(existing, "wamid", None),
                                getattr(existing, "meta_message_id", None),
                                getattr(existing, "provider_message_id", None),
                            )
                        )
                        if has_id:
                            return existing
                        created_at = getattr(existing, "created_at", None)
                        is_stale = False
                        if created_at and isinstance(created_at, datetime):
                            now = now_utc()
                            if created_at.tzinfo is None:
                                created_at = created_at.replace(tzinfo=timezone.utc)
                            is_stale = (now - created_at).total_seconds() >= 900
                        if not is_stale:
                            return existing
                        cutoff_time = now_utc() - timedelta(minutes=15)
                        claimed = await self._claim_stale_sending_log(existing, cutoff_time)
                        if not claimed:
                            return existing

        # 2. Resolve sender credentials (Mode A OWN_NUMBER vs Mode B MYCHAIR_NUMBER)
        creds = await self.resolve_sender_credentials(salon_id)

        # 3. Phone validation
        if not is_valid_whatsapp_phone(target_raw) or not normalized_phone:
            log = WhatsAppMessageLog(
                tenant_id=tenant_id or "default",
                salon_id=salon_id,
                customer_id=customer_id or "",
                phone_number="",
                original_customer_phone=recipient_phone,
                test_override_used=is_override,
                provider=creds.provider,
                connection_mode=creds.connection_mode,
                connection_type=creds.connection_type,
                direction="OUTBOUND",
                sender_type=creds.sender_type,
                sender_number=creds.sender_number,
                sender_phone_number_id=creds.phone_number_id,
                waba_id=creds.waba_id,
                message_type=message_type,
                message_purpose=effective_purpose,
                status="FAILED",
                delivery_status="FAILED",
                error_code="INVALID_PHONE",
                error_message="NO_VALID_WHATSAPP_NUMBER",
                template_name=template_name,
                template_category=template_category or _default_category_for_message_type(message_type),
                template_language=effective_language,
                template_variables=template_variables,
                reference_type=reference_type,
                reference_id=reference_id,
                deduplication_key=deduplication_key,
                idempotency_key=idempotency_key,
                invoice_id=reference_id if reference_type == "BILL" else None,
                bill_id=reference_id if reference_type == "BILL" else None,
                appointment_id=reference_id if reference_type == "APPOINTMENT" else None,
                attachment_type=attachment_type,
                failed_at=now_utc(),
            )
            await log.insert()
            return log

        # 4. Opt-in check
        is_opted_in = await self.check_customer_opt_in(customer_id)
        if not is_opted_in:
            log = WhatsAppMessageLog(
                tenant_id=tenant_id or "default",
                salon_id=salon_id,
                customer_id=customer_id or "",
                phone_number=normalized_phone,
                original_customer_phone=recipient_phone,
                test_override_used=is_override,
                provider=creds.provider,
                connection_mode=creds.connection_mode,
                connection_type=creds.connection_type,
                direction="OUTBOUND",
                sender_type=creds.sender_type,
                sender_number=creds.sender_number,
                sender_phone_number_id=creds.phone_number_id,
                waba_id=creds.waba_id,
                message_type=message_type,
                message_purpose=effective_purpose,
                status="CANCELLED",
                delivery_status="CANCELLED",
                error_code="OPTED_OUT",
                error_message="Customer has opted out of receiving WhatsApp messages.",
                template_name=template_name,
                template_category=template_category or _default_category_for_message_type(message_type),
                template_language=effective_language,
                template_variables=template_variables,
                reference_type=reference_type,
                reference_id=reference_id,
                deduplication_key=deduplication_key,
                idempotency_key=idempotency_key,
                invoice_id=reference_id if reference_type == "BILL" else None,
                bill_id=reference_id if reference_type == "BILL" else None,
                appointment_id=reference_id if reference_type == "APPOINTMENT" else None,
                attachment_type=attachment_type,
            )
            await log.insert()
            return log

        # 5. Sender credential check (including disconnected OWN_NUMBER)
        if not creds.is_valid:
            err_code = creds.error_reason or "DISCONNECTED_NUMBER"
            err_msg = (
                "Salon's connected WhatsApp number is disconnected or not verified."
                if creds.error_reason == "DISCONNECTED_NUMBER"
                else "WhatsApp credentials not configured for sender."
            )
            log = WhatsAppMessageLog(
                tenant_id=tenant_id or "default",
                salon_id=salon_id,
                customer_id=customer_id or "",
                phone_number=normalized_phone,
                original_customer_phone=recipient_phone,
                test_override_used=is_override,
                provider=creds.provider,
                connection_mode=creds.connection_mode,
                connection_type=creds.connection_type,
                direction="OUTBOUND",
                sender_type=creds.sender_type,
                sender_number=creds.sender_number,
                sender_phone_number_id=creds.phone_number_id,
                waba_id=creds.waba_id,
                message_type=message_type,
                message_purpose=effective_purpose,
                status="FAILED",
                delivery_status="FAILED",
                error_code=err_code,
                error_message=err_msg,
                template_name=template_name,
                template_category=template_category or _default_category_for_message_type(message_type),
                template_language=effective_language,
                template_variables=template_variables,
                reference_type=reference_type,
                reference_id=reference_id,
                deduplication_key=deduplication_key,
                idempotency_key=idempotency_key,
                invoice_id=reference_id if reference_type == "BILL" else None,
                bill_id=reference_id if reference_type == "BILL" else None,
                appointment_id=reference_id if reference_type == "APPOINTMENT" else None,
                attachment_type=attachment_type,
                failed_at=now_utc(),
            )
            await log.insert()
            return log

        # 6. Resolve & verify approved template
        tpl_resolved = await self._resolve_template_for_dispatch(
            salon_id=salon_id,
            creds=creds,
            message_type=message_type,
            template_name=template_name,
            language_code=effective_language,
            template_variables=template_variables,
        )
        effective_template_name = tpl_resolved["template_name"]
        effective_language = tpl_resolved.get("language", effective_language)
        resolved_category = template_category or tpl_resolved.get("template_category") or _default_category_for_message_type(message_type)
        provider_template_id = tpl_resolved.get("provider_template_id")
        template_variables = tpl_resolved.get("template_variables", template_variables)
        estimated_cost = float(tpl_resolved.get("estimated_cost", 0.0))
        currency = tpl_resolved.get("currency", settings.FAST2SMS_CURRENCY or "INR")

        if tpl_resolved.get("blocked"):
            log = WhatsAppMessageLog(
                tenant_id=tenant_id or "default",
                salon_id=salon_id,
                customer_id=customer_id or "",
                phone_number=normalized_phone,
                original_customer_phone=recipient_phone,
                test_override_used=is_override,
                provider=creds.provider,
                connection_mode=creds.connection_mode,
                connection_type=creds.connection_type,
                direction="OUTBOUND",
                sender_type=creds.sender_type,
                sender_number=creds.sender_number,
                sender_phone_number_id=creds.phone_number_id,
                waba_id=creds.waba_id,
                message_type=message_type,
                message_purpose=effective_purpose,
                status="FAILED",
                delivery_status="failed",
                error_code=tpl_resolved.get("error_code"),
                error_message=tpl_resolved.get("error_message"),
                template_id=provider_template_id,
                template_name=effective_template_name,
                template_category=resolved_category,
                template_language=effective_language,
                template_variables=template_variables,
                reference_type=reference_type,
                reference_id=reference_id,
                deduplication_key=deduplication_key,
                idempotency_key=idempotency_key,
                invoice_id=reference_id if reference_type == "BILL" else None,
                bill_id=reference_id if reference_type == "BILL" else None,
                appointment_id=reference_id if reference_type == "APPOINTMENT" else None,
                attachment_type=attachment_type,
                failed_at=now_utc(),
            )
            await log.insert()
            await self._upsert_usage_ledger(log, creds, resolved_category, effective_purpose, 0.0, currency, False, "FAILED")
            return log

        # Handle named template parameter expansion
        if effective_template_name in ("service_completion_thank_you", "service_completion_thank_you_with_bill"):
            if components is None:
                c_name = str((template_variables or {}).get("client_name") or "").strip()
                s_name = str((template_variables or {}).get("salon_name") or "").strip()
                s_repeat = str((template_variables or {}).get("salon_name_repeat") or "").strip()

                if not c_name and customer_id:
                    try:
                        cust = await Customer.find_one({"_id": PydanticObjectId(customer_id), "is_deleted": False})
                        if cust:
                            c_name = (cust.full_name or cust.first_name or "").strip()
                    except Exception:
                        pass

                if not s_name and salon_id:
                    try:
                        from app.models.salon import Salon
                        sal = await Salon.find_one({"_id": PydanticObjectId(salon_id), "is_deleted": False})
                        if sal and sal.name:
                            s_name = sal.name.strip()
                    except Exception:
                        pass

                c_name = c_name or "Valued Customer"
                s_name = s_name or "Salon"
                s_repeat = s_repeat or s_name

                template_variables = {
                    "client_name": c_name,
                    "salon_name": s_name,
                    "salon_name_repeat": s_repeat,
                }
                components = [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "parameter_name": "client_name", "text": c_name},
                            {"type": "text", "parameter_name": "salon_name", "text": s_name},
                            {"type": "text", "parameter_name": "salon_name_repeat", "text": s_repeat},
                        ],
                    }
                ]
        elif effective_template_name == "hello_world":
            components = None

        # 7. Insert SENDING message log & QUEUED ledger entry (or reuse existing log on ARQ retry)
        if existing_retry_log is not None:
            log = existing_retry_log
            log.status = "SENDING"
            log.retry_count = int(getattr(log, "retry_count", 0) or 0) + 1
            await log.save()
        else:
            log = WhatsAppMessageLog(
                tenant_id=tenant_id or "default",
                salon_id=salon_id,
                customer_id=customer_id or "",
                phone_number=normalized_phone,
                original_customer_phone=recipient_phone,
                test_override_used=is_override,
                provider=creds.provider,
                connection_mode=creds.connection_mode,
                connection_type=creds.connection_type,
                direction="OUTBOUND",
                sender_type=creds.sender_type,
                sender_number=creds.sender_number,
                sender_phone_number_id=creds.phone_number_id,
                waba_id=creds.waba_id,
                message_type=message_type,
                message_purpose=effective_purpose,
                status="SENDING",
                template_id=provider_template_id,
                template_name=effective_template_name,
                template_category=resolved_category,
                template_language=effective_language,
                template_variables=template_variables,
                reference_type=reference_type,
                reference_id=reference_id,
                deduplication_key=deduplication_key,
                idempotency_key=idempotency_key,
                invoice_id=reference_id if reference_type == "BILL" else None,
                bill_id=reference_id if reference_type == "BILL" else None,
                appointment_id=reference_id if reference_type == "APPOINTMENT" else None,
                attachment_type=attachment_type,
                estimated_cost=estimated_cost,
                currency=currency,
                max_retries=max_retries,
            )
            await log.insert()
        await self._upsert_usage_ledger(log, creds, resolved_category, effective_purpose, estimated_cost, currency, False, "QUEUED")

        # 8. Dispatch via active provider; offload retries to ARQ when available, else bounded retry
        active_provider = self._select_provider(creds.provider)
        msg_id_str = str(getattr(log, "id", "") or "")

        attempts_allowed = max(1, int(max_retries) + 1)
        last_res: Dict[str, Any] = {}
        queued_in_arq = False

        for attempt in range(1, attempts_allowed + 1):
            attempt_no = (int(getattr(log, "retry_count", 0) or 0) + attempt) if existing_retry_log else attempt
            try:
                if isinstance(active_provider, Fast2SMSProvider):
                    res = await active_provider.send_template_message(
                        phone_number_id=creds.phone_number_id,  # type: ignore[arg-type]
                        access_token=creds.access_token,  # type: ignore[arg-type]
                        to_phone=normalized_phone,
                        template_name=effective_template_name,
                        language_code=effective_language,
                        components=components,
                        provider_template_id=provider_template_id,
                        template_variables=template_variables,
                        udf1=msg_id_str or idempotency_key,
                        udf2=salon_id,
                        udf3=f"{reference_type}:{reference_id}" if reference_type and reference_id else effective_purpose,
                    )
                else:
                    res = await active_provider.send_template_message(
                        phone_number_id=creds.phone_number_id,  # type: ignore[arg-type]
                        access_token=creds.access_token,  # type: ignore[arg-type]
                        to_phone=normalized_phone,
                        template_name=effective_template_name,
                        language_code=effective_language,
                        components=components,
                    )
            except Exception as exc:
                safe_err = f"Provider dispatch error: {type(exc).__name__}: {str(exc)[:150]}"
                res = {
                    "success": False,
                    "status_code": 503,
                    "wamid": None,
                    "provider_message_id": None,
                    "provider_request_id": None,
                    "error_category": "PROVIDER_ERROR",
                    "error_code": type(exc).__name__,
                    "retryable": True,
                    "error_message": safe_err,
                    "response_body": None,
                }

            last_res = res
            retryable = bool(res.get("retryable", False))
            should_retry = (not res.get("success")) and retryable and (attempt < attempts_allowed)
            next_retry_at = (now_utc() + timedelta(seconds=15 * attempt)) if should_retry else None

            await self._record_attempt(
                log=log,
                attempt_number=attempt_no,
                provider_name=creds.provider,
                idempotency_key=idempotency_key,
                request_summary={
                    "to": normalized_phone,
                    "phone_number_id": creds.phone_number_id,
                    "template": effective_template_name,
                    "connection_mode": creds.connection_mode,
                },
                res=res,
                next_retry_at=next_retry_at,
            )

            if res.get("success") or not should_retry:
                if existing_retry_log is None:
                    log.retry_count = attempt - 1
                break

            if retry_via_arq and await self._enqueue_arq_retry(log, delay_seconds=15 * attempt):
                queued_in_arq = True
                break

            log.retry_count = attempt
            await asyncio.sleep(0.05 * attempt)

        # 9. Persist final dispatch state & ledger
        if last_res.get("success"):
            wamid = last_res.get("wamid")
            prov_msg_id = last_res.get("provider_message_id") or wamid or last_res.get("provider_request_id")
            req_id = last_res.get("provider_request_id")
            log.status = "SENT"
            log.delivery_status = "sent"
            log.wamid = wamid or prov_msg_id
            log.meta_message_id = wamid
            log.provider_message_id = prov_msg_id
            log.provider_request_id = req_id
            log.sent_at = now_utc()
            log.api_response = last_res.get("response_body")
            await log.save()

            await self._upsert_usage_ledger(
                log, creds, resolved_category, effective_purpose, estimated_cost, currency, True, "SENT"
            )
            await self._upsert_conversation_thread(
                salon_id=salon_id,
                tenant_id=tenant_id,
                customer_id=customer_id,
                customer_phone=normalized_phone,
                sender_phone_number_id=creds.phone_number_id,
                sender_number=creds.sender_number,
                connection_mode=creds.connection_mode,
                outbound_log_id=msg_id_str,
                provider_message_id=prov_msg_id,
                reference_type=reference_type,
                reference_id=reference_id,
                message_purpose=effective_purpose,
                is_inbound=False,
            )
            logger.info(
                "WhatsApp message sent salon=%s mode=%s sender=%s provider_id=%s",
                salon_id,
                creds.connection_mode,
                creds.sender_type,
                prov_msg_id,
            )
        elif queued_in_arq:
            log.status = "QUEUED"
            log.delivery_status = "queued"
            log.error_code = str(last_res.get("error_code")) if last_res.get("error_code") is not None else None
            log.error_message = last_res.get("error_message")
            await log.save()
            await self._upsert_usage_ledger(
                log, creds, resolved_category, effective_purpose, estimated_cost, currency, False, "QUEUED"
            )
        else:
            log.status = "FAILED"
            log.delivery_status = "failed"
            log.error_code = str(last_res.get("error_code")) if last_res.get("error_code") is not None else None
            log.error_message = last_res.get("error_message") or "WhatsApp API error"
            log.failed_at = now_utc()
            log.api_response = last_res.get("response_body")
            try:
                await log.save()
            except Exception as save_err:
                logger.error("Failed to save failed WhatsApp message log: %s", save_err)

            await self._upsert_usage_ledger(
                log, creds, resolved_category, effective_purpose, estimated_cost, currency, False, "FAILED"
            )
            logger.error("WhatsApp message send failed salon=%s err=%s", salon_id, log.error_message)

        return log

    async def send_session_message(
        self,
        salon_id: str,
        customer_id: Optional[str],
        recipient_phone: str,
        message_body: str,
        tenant_id: Optional[str] = None,
        require_active_session: bool = True,
    ) -> WhatsAppMessageLog:
        """
        Sends a free-form session reply within an active 24h customer conversation window
        through the salon's resolved sender (own number or central number).
        """
        normalized_phone = normalize_phone_number(recipient_phone)
        creds = await self.resolve_sender_credentials(salon_id)

        if not is_valid_whatsapp_phone(recipient_phone) or not normalized_phone:
            raise ValueError("Invalid recipient phone number.")
        if not await self.check_customer_opt_in(customer_id):
            raise ValueError("Customer has opted out of WhatsApp messages.")
        if not creds.is_valid:
            raise ValueError(creds.error_reason or "WhatsApp sender credentials are not configured.")

        if require_active_session and _beanie_ready(WhatsAppConversationThread):
            thread = await WhatsAppConversationThread.find_one(
                {
                    "salon_id": salon_id,
                    "sender_phone_number_id": creds.phone_number_id,
                    "customer_phone": normalized_phone,
                    "is_deleted": False,
                }
            )
            exp = getattr(thread, "session_window_expires_at", None) if thread else None
            if exp and exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if not thread or not exp or exp < now_utc():
                raise ValueError("24-hour customer service window is closed. Use an approved template message.")

        provider_cfg = await self.get_provider_config()
        rates, currency = await self._get_category_rates(provider_cfg)
        est_cost = float(rates.get("SERVICE", 0.0))

        log = WhatsAppMessageLog(
            tenant_id=tenant_id or "default",
            salon_id=salon_id,
            customer_id=customer_id or "",
            phone_number=normalized_phone,
            original_customer_phone=recipient_phone,
            provider=creds.provider,
            connection_mode=creds.connection_mode,
            connection_type=creds.connection_type,
            direction="OUTBOUND",
            sender_type=creds.sender_type,
            sender_number=creds.sender_number,
            sender_phone_number_id=creds.phone_number_id,
            waba_id=creds.waba_id,
            message_type="SESSION_REPLY",
            message_purpose="SESSION_REPLY",
            status="SENDING",
            template_category="SERVICE",
            message_payload={"body": message_body},
            estimated_cost=est_cost,
            currency=currency,
        )
        await log.insert()

        active_provider = self._select_provider(creds.provider)
        msg_id_str = str(getattr(log, "id", "") or "")
        if isinstance(active_provider, Fast2SMSProvider):
            res = await active_provider.send_text_message(
                phone_number_id=creds.phone_number_id,  # type: ignore[arg-type]
                access_token=creds.access_token,  # type: ignore[arg-type]
                to_phone=normalized_phone,
                message_body=message_body,
                udf1=msg_id_str,
                udf2=salon_id,
            )
        else:
            res = await active_provider.send_text_message(
                phone_number_id=creds.phone_number_id,  # type: ignore[arg-type]
                access_token=creds.access_token,  # type: ignore[arg-type]
                to_phone=normalized_phone,
                message_body=message_body,
            )

        if res.get("success"):
            prov_id = res.get("provider_message_id") or res.get("wamid") or res.get("provider_request_id")
            log.status = "SENT"
            log.delivery_status = "sent"
            log.wamid = res.get("wamid") or prov_id
            log.provider_message_id = prov_id
            log.provider_request_id = res.get("provider_request_id")
            log.sent_at = now_utc()
            log.api_response = res.get("response_body")
            await log.save()
            await self._upsert_usage_ledger(log, creds, "SERVICE", "SESSION_REPLY", est_cost, currency, True, "SENT")
        else:
            log.status = "FAILED"
            log.delivery_status = "failed"
            log.error_code = str(res.get("error_code")) if res.get("error_code") is not None else None
            log.error_message = res.get("error_message")
            log.failed_at = now_utc()
            log.api_response = res.get("response_body")
            await log.save()
            await self._upsert_usage_ledger(log, creds, "SERVICE", "SESSION_REPLY", 0.0, currency, False, "FAILED")

        return log

    async def send_test_message(self, salon_id: str, test_phone: str) -> WhatsAppMessageLog:
        """Sends a test message using resolved credentials to verify integration."""
        creds = await self.resolve_sender_credentials(salon_id)
        account = creds.salon_account or await self.get_salon_account(salon_id)
        template_name = "hello_world"
        if account and account.templates and "bill_receipt" in account.templates:
            template_name = account.templates.get("bill_receipt", "hello_world")

        return await self.send_template_message(
            salon_id=salon_id,
            customer_id=None,
            recipient_phone=test_phone,
            message_type="TEST_MESSAGE",
            template_name=template_name,
            reference_type="TEST",
            reference_id=f"test-{now_utc().strftime('%Y%m%d%H%M%S')}",
        )

    async def verify_incoming_webhook(
        self,
        headers: Dict[str, str],
        body: bytes,
    ) -> Tuple[bool, str]:
        """
        Verifies incoming webhook authenticity against Fast2SMS `webhook_secret_key`
        and/or Meta `X-Hub-Signature-256`.
        Returns (is_valid, provider_detected).
        """
        lower_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        meta_sig = lower_headers.get("x-hub-signature-256", "")
        if meta_sig and settings.WHATSAPP_APP_SECRET:
            import hmac
            if not meta_sig.startswith("sha256="):
                return False, "meta"
            expected = hmac.new(settings.WHATSAPP_APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
            return hmac.compare_digest(f"sha256={expected}", meta_sig), "meta"

        cfg = await self.get_provider_config()
        f2s_secret = await self._resolve_fast2sms_webhook_secret(cfg)
        if f2s_secret:
            valid = self.fast2sms_provider.verify_webhook(headers, body, f2s_secret)
            return valid, "fast2sms"

        if settings.is_production:
            logger.error("Webhook rejected: no webhook secret configured in production.")
            return False, settings.resolved_whatsapp_provider

        return True, settings.resolved_whatsapp_provider

    @staticmethod
    def _compute_webhook_event_key(provider_name: str, item: Dict[str, Any]) -> str:
        event_type = str(item.get("event_type") or "unknown")
        msg_id = str(item.get("provider_message_id") or item.get("wamid") or item.get("provider_request_id") or "")
        status_val = str(item.get("status") or "")
        ts = str(item.get("timestamp") or "")
        if msg_id:
            raw_sig = f"{provider_name}:{event_type}:{msg_id}:{status_val}:{ts}"
        else:
            raw_sig = f"{provider_name}:{json.dumps(item.get('raw') or item, sort_keys=True, default=str)}"
        return hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()

    async def _resolve_inbound_salon(
        self,
        item: Dict[str, Any],
    ) -> Tuple[str, str, Optional[str], str, str, str]:
        """
        Resolves incoming customer reply to the right salon safely.
        Returns (salon_id, tenant_id, customer_id, routing_status, confidence, reason).

        Rules:
          1. If receiving phone_number_id matches an active OWN_NUMBER salon registration -> deterministic HIGH confidence.
          2. If reply context (reply_to_message_id or udf1) matches an outbound WhatsAppMessageLog -> HIGH confidence.
          3. On shared central number: inspect recent outbound conversation threads / logs to `from_phone`.
             - Exactly 1 distinct salon -> ASSIGNED (HIGH within 24h, MEDIUM within 7d).
             - 0 or >= 2 distinct salons -> UNASSIGNED (quarantined for manual admin resolution).
        """
        from_phone = normalize_phone_number(item.get("from_phone"))
        phone_number_id = str(item.get("phone_number_id") or "").strip() or None
        reply_to = str(item.get("reply_to_message_id") or "").strip() or None
        udf1 = str(item.get("udf1") or "").strip() or None

        # 1. Own-number lookup
        if phone_number_id and _beanie_ready(SalonWhatsAppAccount):
            own_accs = await SalonWhatsAppAccount.find(
                {
                    "phone_number_id": phone_number_id,
                    "connection_mode": "OWN_NUMBER",
                    "is_deleted": False,
                }
            ).to_list()
            if len(own_accs) == 1:
                acc = own_accs[0]
                cust_id = await self._find_customer_id_for_salon_phone(acc.salon_id, from_phone)
                return acc.salon_id, acc.tenant_id or "default", cust_id, "ASSIGNED", "HIGH", "OWN_NUMBER_PHONE_ID_MATCH"

        if phone_number_id and _beanie_ready(WhatsAppNumberRegistration):
            own_regs = await WhatsAppNumberRegistration.find(
                {
                    "phone_number_id": phone_number_id,
                    "owner_scope": "SALON",
                    "is_deleted": False,
                }
            ).to_list()
            if len(own_regs) == 1:
                reg = own_regs[0]
                if reg.salon_id:
                    cust_id = await self._find_customer_id_for_salon_phone(reg.salon_id, from_phone)
                    return reg.salon_id, reg.tenant_id or "default", cust_id, "ASSIGNED", "HIGH", "OWN_NUMBER_REG_MATCH"

        # 2. Reply context or UDF match
        if reply_to:
            ref_log = await WhatsAppMessageLog.find_one(
                {
                    "$or": [
                        {"wamid": reply_to},
                        {"provider_message_id": reply_to},
                        {"meta_message_id": reply_to},
                    ],
                    "direction": "OUTBOUND",
                    "is_deleted": False,
                }
            )
            if ref_log and ref_log.salon_id not in {"", "UNASSIGNED", "incoming"}:
                cust_id = ref_log.customer_id or await self._find_customer_id_for_salon_phone(ref_log.salon_id, from_phone)
                return ref_log.salon_id, ref_log.tenant_id or "default", cust_id, "ASSIGNED", "HIGH", "REPLY_CONTEXT_MATCH"

        if udf1:
            try:
                udf_log = await WhatsAppMessageLog.find_one({"_id": PydanticObjectId(udf1), "is_deleted": False})
            except Exception:
                udf_log = None
            if udf_log and udf_log.salon_id not in {"", "UNASSIGNED", "incoming"}:
                cust_id = udf_log.customer_id or await self._find_customer_id_for_salon_phone(udf_log.salon_id, from_phone)
                return udf_log.salon_id, udf_log.tenant_id or "default", cust_id, "ASSIGNED", "HIGH", "UDF_MESSAGE_MATCH"

        # 3. Shared central number active-thread / recent-outbound attribution
        if from_phone:
            cutoff_7d = now_utc() - timedelta(days=7)
            cutoff_24h = now_utc() - timedelta(hours=24)

            if _beanie_ready(WhatsAppConversationThread):
                thread_filter: Dict[str, Any] = {
                    "customer_phone": from_phone,
                    "last_outbound_at": {"$gte": cutoff_7d},
                    "is_deleted": False,
                }
                if phone_number_id:
                    thread_filter["sender_phone_number_id"] = phone_number_id
                threads = await WhatsAppConversationThread.find(thread_filter).to_list()
                distinct_salons = {t.salon_id: t for t in threads if t.salon_id not in {"", "UNASSIGNED", "incoming"}}
                if len(distinct_salons) == 1:
                    t = next(iter(distinct_salons.values()))
                    last_out = t.last_outbound_at
                    if last_out and last_out.tzinfo is None:
                        last_out = last_out.replace(tzinfo=timezone.utc)
                    conf = "HIGH" if (last_out and last_out >= cutoff_24h) else "MEDIUM"
                    cust_id = t.customer_id or await self._find_customer_id_for_salon_phone(t.salon_id, from_phone)
                    return t.salon_id, t.tenant_id or "default", cust_id, "ASSIGNED", conf, "UNIQUE_CONVERSATION_THREAD"
                if len(distinct_salons) > 1:
                    return "UNASSIGNED", "platform", None, "UNASSIGNED", "NONE", "AMBIGUOUS_MULTI_SALON_THREAD"

            # Fallback check against recent outbound WhatsAppMessageLog directly
            outbound_filter: Dict[str, Any] = {
                "phone_number": from_phone,
                "direction": "OUTBOUND",
                "status": {"$in": ["SENT", "DELIVERED", "READ"]},
                "sent_at": {"$gte": cutoff_7d},
                "is_deleted": False,
            }
            if phone_number_id:
                outbound_filter["sender_phone_number_id"] = phone_number_id
            recent_logs = await WhatsAppMessageLog.find(outbound_filter).sort("-sent_at").to_list()
            distinct_log_salons = {}
            for rl in recent_logs:
                if rl.salon_id not in {"", "UNASSIGNED", "incoming"} and rl.salon_id not in distinct_log_salons:
                    distinct_log_salons[rl.salon_id] = rl
            if len(distinct_log_salons) == 1:
                rl = next(iter(distinct_log_salons.values()))
                cust_id = rl.customer_id or await self._find_customer_id_for_salon_phone(rl.salon_id, from_phone)
                return rl.salon_id, rl.tenant_id or "default", cust_id, "ASSIGNED", "MEDIUM", "UNIQUE_RECENT_OUTBOUND"
            if len(distinct_log_salons) > 1:
                return "UNASSIGNED", "platform", None, "UNASSIGNED", "NONE", "AMBIGUOUS_MULTI_SALON_OUTBOUND"

        return "UNASSIGNED", "platform", None, "UNASSIGNED", "NONE", "NO_MATCHING_OUTBOUND_THREAD"

    @staticmethod
    async def _find_customer_id_for_salon_phone(salon_id: str, normalized_phone: str) -> Optional[str]:
        if not salon_id or not normalized_phone or not _beanie_ready(Customer):
            return None
        tail = normalized_phone[-10:]
        cust = await Customer.find_one(
            {
                "$or": [{"tenant_id": salon_id}, {"salon_id": salon_id}],
                "phone": {"$regex": f"{re.escape(tail)}$"},
                "is_deleted": False,
            }
        )
        return str(cust.id) if cust else None

    async def process_status_webhook(self, payload: Dict[str, Any]) -> int:
        """Alias for process_webhook_payload to handle webhook status callbacks."""
        return await self.process_webhook_payload(payload)

    async def process_webhook_payload(
        self,
        payload: Dict[str, Any],
        provider_hint: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> int:
        """
        Processes Fast2SMS and Meta incoming webhooks idempotently:
          - Stores raw webhook event in `whatsapp_webhook_events`
          - Prevents duplicate webhook processing via deterministic `event_key`
          - Updates message delivery status & usage ledger without regressions or duplicates
          - Routes incoming replies safely per salon or quarantines as UNASSIGNED
        """
        # Use Fast2SMS parser first for Fast2SMS format; fall back to self.provider for Meta/mocked tests
        if isinstance(payload, dict) and ("webhook_type" in payload or "request_id" in payload or "event" in payload):
            parsed_items = self.fast2sms_provider.parse_webhook_payload(payload)
            prov_name = "fast2sms"
        else:
            parsed_items = self.provider.parse_webhook_payload(payload)
            prov_name = provider_hint or getattr(self.provider, "provider_name", "meta")

        safe_headers = {
            k: v
            for k, v in (headers or {}).items()
            if k.lower() in {"content-type", "user-agent", "x-forwarded-for"}
        }

        if not parsed_items:
            if _beanie_ready(WhatsAppWebhookEvent):
                unk_key = f"{self._compute_webhook_event_key(prov_name, {'raw': payload})}:unk:{uuid.uuid4().hex[:12]}"
                ev = WhatsAppWebhookEvent(
                    provider=prov_name,
                    event_key=unk_key,
                    event_type="unknown",
                    processing_status="IGNORED_UNKNOWN",
                    error_message="No recognizable status or incoming message items in payload.",
                    raw_payload=payload if isinstance(payload, dict) else {"raw": str(payload)},
                    headers_summary=safe_headers,
                    processed_at=now_utc(),
                )
                try:
                    await ev.insert()
                except DuplicateKeyError:
                    pass
            return 0

        updated_count = 0

        for item in parsed_items:
            event_type = item.get("event_type") or "unknown"
            event_key = self._compute_webhook_event_key(prov_name, item)

            # Atomic idempotency claim on raw webhook events (safe under concurrent duplicate deliveries)
            claimed_event: Optional[WhatsAppWebhookEvent] = None
            if _beanie_ready(WhatsAppWebhookEvent):
                claimed_event = WhatsAppWebhookEvent(
                    provider=prov_name,
                    event_key=event_key,
                    event_type=event_type,
                    webhook_type=item.get("webhook_type"),
                    provider_message_id=item.get("provider_message_id") or item.get("wamid"),
                    provider_request_id=item.get("provider_request_id"),
                    phone_number_id=item.get("phone_number_id"),
                    signature_valid=True,
                    processing_status="RECEIVED",
                    raw_payload=item.get("raw") or payload,
                    headers_summary=safe_headers,
                )
                try:
                    await claimed_event.insert()
                except DuplicateKeyError:
                    dup_log = WhatsAppWebhookEvent(
                        provider=prov_name,
                        event_key=f"{event_key}:dup:{uuid.uuid4().hex[:12]}",
                        event_type=event_type,
                        webhook_type=item.get("webhook_type"),
                        provider_message_id=item.get("provider_message_id") or item.get("wamid"),
                        provider_request_id=item.get("provider_request_id"),
                        phone_number_id=item.get("phone_number_id"),
                        signature_valid=True,
                        processing_status="IGNORED_DUPLICATE",
                        raw_payload=item.get("raw") or payload,
                        headers_summary=safe_headers,
                        processed_at=now_utc(),
                    )
                    try:
                        await dup_log.insert()
                    except DuplicateKeyError:
                        pass
                    logger.info("Ignored duplicate WhatsApp webhook event_key=%s", event_key)
                    continue

            resolved_salon_id: Optional[str] = None
            processing_status = "PROCESSED"

            if event_type == "status":
                wamid = item.get("wamid")
                req_id = item.get("provider_request_id")
                prov_msg_id = item.get("provider_message_id")
                udf1 = item.get("udf1")
                status_val = (item.get("status") or "").lower().strip()
                if not (wamid or req_id or prov_msg_id or udf1) or not status_val:
                    continue

                lookup_ors: List[Dict[str, Any]] = []
                if wamid:
                    lookup_ors.extend([{"wamid": wamid}, {"meta_message_id": wamid}, {"provider_message_id": wamid}])
                if req_id:
                    lookup_ors.extend([{"provider_request_id": req_id}, {"provider_message_id": req_id}])
                if prov_msg_id and prov_msg_id not in {wamid, req_id}:
                    lookup_ors.append({"provider_message_id": prov_msg_id})

                log = None
                if lookup_ors:
                    log = await WhatsAppMessageLog.find_one({"$or": lookup_ors, "is_deleted": False})
                if not log and udf1:
                    try:
                        log = await WhatsAppMessageLog.find_one({"_id": PydanticObjectId(str(udf1)), "is_deleted": False})
                    except Exception:
                        log = None

                if log:
                    resolved_salon_id = log.salon_id
                    now = now_utc()
                    if wamid and not getattr(log, "wamid", None):
                        log.wamid = wamid
                    if prov_msg_id and not getattr(log, "provider_message_id", None):
                        log.provider_message_id = prov_msg_id

                    current_upper = (getattr(log, "status", "") or "").upper()
                    target_upper = status_val.upper()

                    # Prevent terminal delivered/read states from regressing back to SENT or FAILED wrongly
                    if target_upper == "SENT":
                        if not log.sent_at:
                            log.sent_at = now
                        if STATUS_RANK.get(current_upper, 0) < STATUS_RANK["SENT"]:
                            log.status = "SENT"
                            log.delivery_status = "sent"
                    elif target_upper == "DELIVERED":
                        if not log.delivered_at:
                            log.delivered_at = now
                        if STATUS_RANK.get(current_upper, 0) < STATUS_RANK["DELIVERED"] or current_upper == "FAILED":
                            log.status = "DELIVERED"
                            log.delivery_status = "delivered"
                    elif target_upper == "READ":
                        if not log.read_at:
                            log.read_at = now
                        if not log.delivered_at:
                            log.delivered_at = now
                        log.status = "READ"
                        log.delivery_status = "read"
                    elif target_upper == "REFUNDED":
                        if current_upper not in {"DELIVERED", "READ"}:
                            log.failed_at = log.failed_at or now
                            log.status = "FAILED"
                            log.delivery_status = "refunded"
                    elif target_upper == "FAILED":
                        if current_upper not in {"DELIVERED", "READ"}:
                            log.failed_at = now
                            log.status = "FAILED"
                            log.delivery_status = "failed"
                            errors = item.get("errors") or []
                            if isinstance(errors, list) and len(errors) > 0 and isinstance(errors[0], dict):
                                err_info = errors[0]
                                code = err_info.get("code")
                                log.error_code = str(code) if code else log.error_code
                                log.error_message = err_info.get("title") or err_info.get("message") or log.error_message

                    if item.get("actual_cost") is not None:
                        log.actual_cost = float(item["actual_cost"])

                    await log.save()
                    updated_count += 1

                    # Reconcile WhatsAppUsageLedger idempotently
                    if _beanie_ready(WhatsAppUsageLedger):
                        msg_id = str(getattr(log, "id", "") or "")
                        ledger = await WhatsAppUsageLedger.find_one({"message_id": msg_id, "is_deleted": False})
                        if ledger:
                            if wamid:
                                ledger.provider_message_id = wamid
                            if log.status == "FAILED":
                                refund_confirmed = bool(item.get("refund_confirmed"))
                                ledger.billable = False
                                ledger.failed_at = log.failed_at or now
                                if refund_confirmed:
                                    ledger.provider_status = "REFUNDED"
                                    ledger.refunded_at = now
                                    ledger.actual_cost = 0.0
                                else:
                                    ledger.provider_status = "FAILED"
                                    if item.get("actual_cost") is not None:
                                        ledger.actual_cost = float(item["actual_cost"])
                            else:
                                ledger.provider_status = log.status
                                ledger.billable = True
                                if log.sent_at:
                                    ledger.sent_at = log.sent_at
                                if log.delivered_at:
                                    ledger.delivered_at = log.delivered_at
                                if item.get("actual_cost") is not None:
                                    ledger.actual_cost = float(item["actual_cost"])
                            await ledger.save()

            elif event_type == "incoming_message":
                from_phone = normalize_phone_number(item.get("from_phone")) or (item.get("from_phone") or "")
                wamid = item.get("wamid") or item.get("provider_message_id")
                phone_number_id = item.get("phone_number_id")

                # Check duplicate inbound by wamid
                if wamid:
                    existing_in = await WhatsAppMessageLog.find_one(
                        {"wamid": wamid, "direction": "INBOUND", "is_deleted": False}
                    )
                    if existing_in:
                        continue

                salon_id, tenant_id, customer_id, routing_status, confidence, reason = await self._resolve_inbound_salon(item)
                resolved_salon_id = salon_id if routing_status == "ASSIGNED" else None
                processing_status = "PROCESSED" if routing_status == "ASSIGNED" else "UNASSIGNED"

                incoming_log = WhatsAppMessageLog(
                    tenant_id=tenant_id,
                    salon_id=salon_id,
                    customer_id=customer_id or "",
                    phone_number=from_phone,
                    original_customer_phone=item.get("from_phone"),
                    provider=prov_name,
                    connection_mode="OWN_NUMBER" if reason.startswith("OWN_NUMBER") else "MYCHAIR_NUMBER",
                    connection_type="API_ONLY" if reason.startswith("OWN_NUMBER") else "SHARED_CENTRAL",
                    direction="INBOUND",
                    sender_type="CUSTOMER",
                    sender_number=from_phone,
                    sender_phone_number_id=phone_number_id,
                    message_type="INCOMING",
                    message_purpose="INBOUND_REPLY",
                    status="DELIVERED",
                    delivery_status="delivered",
                    wamid=wamid,
                    meta_message_id=wamid,
                    provider_message_id=wamid,
                    reply_to_message_id=item.get("reply_to_message_id"),
                    routing_status=routing_status,
                    routing_confidence=confidence,
                    routing_reason=reason,
                    message_payload=item.get("raw") or {"text": item.get("text")},
                    sent_at=now_utc(),
                    delivered_at=now_utc(),
                )
                await incoming_log.insert()
                updated_count += 1

                if routing_status == "ASSIGNED" and phone_number_id:
                    await self._upsert_conversation_thread(
                        salon_id=salon_id,
                        tenant_id=tenant_id,
                        customer_id=customer_id,
                        customer_phone=from_phone,
                        sender_phone_number_id=phone_number_id,
                        sender_number=item.get("receiver_number"),
                        connection_mode="OWN_NUMBER" if reason.startswith("OWN_NUMBER") else "MYCHAIR_NUMBER",
                        is_inbound=True,
                    )

            if claimed_event is not None:
                claimed_event.resolved_salon_id = resolved_salon_id
                claimed_event.processing_status = processing_status
                claimed_event.processed_at = now_utc()
                await claimed_event.save()

        return updated_count

    async def assign_unassigned_incoming_message(
        self,
        message_id: str,
        target_salon_id: str,
        target_tenant_id: Optional[str] = None,
        customer_id: Optional[str] = None,
    ) -> WhatsAppMessageLog:
        """Manually assigns an UNASSIGNED shared-number incoming reply to a salon (Super Admin only)."""
        log = await WhatsAppMessageLog.find_one({"_id": PydanticObjectId(message_id), "is_deleted": False})
        if not log or log.direction != "INBOUND":
            raise ValueError("Incoming message not found.")
        if log.routing_status != "UNASSIGNED":
            raise ValueError("Message is already assigned.")

        resolved_cust_id = customer_id or await self._find_customer_id_for_salon_phone(target_salon_id, log.phone_number)
        log.salon_id = target_salon_id
        log.tenant_id = target_tenant_id or target_salon_id
        if resolved_cust_id:
            log.customer_id = resolved_cust_id
        log.routing_status = "MANUALLY_ASSIGNED"
        log.routing_confidence = "HIGH"
        log.routing_reason = "ADMIN_MANUAL_RESOLUTION"
        await log.save()

        if log.sender_phone_number_id:
            await self._upsert_conversation_thread(
                salon_id=target_salon_id,
                tenant_id=log.tenant_id,
                customer_id=resolved_cust_id,
                customer_phone=log.phone_number,
                sender_phone_number_id=log.sender_phone_number_id,
                sender_number=None,
                connection_mode="MYCHAIR_NUMBER",
                is_inbound=True,
            )
        return log

    async def resolve_salon_timezone(self, salon_id: Optional[str]) -> Tuple[Any, str]:
        """
        Resolves the salon's configured timezone from Salon / Tenant metadata.
        Falls back to MyChair default 'Asia/Kolkata' when unset or still at schema default 'UTC'.
        """
        raw_tz: Optional[str] = None
        if salon_id:
            sal = None
            if _beanie_ready(Salon):
                try:
                    sal = await Salon.find_one({"_id": PydanticObjectId(salon_id), "is_deleted": False})
                except Exception:
                    sal = None
                if sal and isinstance(getattr(sal, "timezone", None), str):
                    candidate = sal.timezone.strip()
                    if candidate and candidate.upper() != "UTC":
                        raw_tz = candidate
            if not raw_tz and _beanie_ready(Tenant):
                tenant_lookup_id = getattr(sal, "tenant_id", None) if sal else salon_id
                if tenant_lookup_id:
                    try:
                        ten = await Tenant.find_one({"_id": PydanticObjectId(tenant_lookup_id), "is_deleted": False})
                        if ten and isinstance(getattr(ten, "timezone", None), str):
                            candidate = ten.timezone.strip()
                            if candidate and candidate.upper() != "UTC":
                                raw_tz = candidate
                    except Exception:
                        pass

        if raw_tz:
            try:
                return ZoneInfo(raw_tz), raw_tz
            except Exception:
                logger.warning("Invalid timezone '%s' for salon %s; falling back to Asia/Kolkata", raw_tz, salon_id)

        return KOLKATA_TZ, "Asia/Kolkata"

    async def get_salon_usage_summary(
        self,
        salon_id: str,
        billing_period: Optional[str] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Aggregates WhatsApp usage, today/pending counts, and cost metrics strictly scoped to `salon_id`.
        Uses `WhatsAppUsageLedger` for period counts/costs and `WhatsAppMessageLog` for `sent_today`
        (calculated in the salon's configured timezone, defaulting to Asia/Kolkata) and `pending_messages`,
        with zero double counting between collections.
        """
        salon_tz, tz_name = await self.resolve_salon_timezone(salon_id)

        query: Dict[str, Any] = {"salon_id": salon_id, "is_deleted": False}
        if billing_period:
            query["billing_period"] = billing_period
        if start_date or end_date:
            date_filter: Dict[str, Any] = {}
            if start_date:
                date_filter["$gte"] = start_date
            if end_date:
                date_filter["$lte"] = end_date
            query["created_at"] = date_filter

        entries = await WhatsAppUsageLedger.find(query).to_list() if _beanie_ready(WhatsAppUsageLedger) else []
        summary = self._aggregate_ledger_entries(entries, salon_id=salon_id)

        sent_today = 0
        pending_messages = 0
        if _beanie_ready(WhatsAppMessageLog):
            local_now = now_utc().astimezone(salon_tz)
            local_day_start = datetime.combine(local_now.date(), time.min, tzinfo=salon_tz)
            local_next_day_start = local_day_start + timedelta(days=1)
            utc_day_start = local_day_start.astimezone(timezone.utc)
            utc_day_end = local_next_day_start.astimezone(timezone.utc)

            sent_today = await WhatsAppMessageLog.find(
                {
                    "salon_id": salon_id,
                    "direction": "OUTBOUND",
                    "is_deleted": False,
                    "status": {"$in": ["SENT", "DELIVERED", "READ"]},
                    "$or": [
                        {"sent_at": {"$gte": utc_day_start, "$lt": utc_day_end}},
                        {"sent_at": None, "created_at": {"$gte": utc_day_start, "$lt": utc_day_end}},
                    ],
                }
            ).count()

            pending_query: Dict[str, Any] = {
                "salon_id": salon_id,
                "direction": "OUTBOUND",
                "is_deleted": False,
                "status": {"$in": ["QUEUED", "SENDING"]},
            }
            if start_date or end_date:
                pending_date_filter: Dict[str, Any] = {}
                if start_date:
                    pending_date_filter["$gte"] = start_date
                if end_date:
                    pending_date_filter["$lte"] = end_date
                pending_query["created_at"] = pending_date_filter
            elif billing_period and re.match(r"^\d{4}-\d{2}$", billing_period):
                try:
                    yr_s, mo_s = billing_period.split("-", 1)
                    yr, mo = int(yr_s), int(mo_s)
                    period_start = datetime(yr, mo, 1, tzinfo=salon_tz).astimezone(timezone.utc)
                    next_m = datetime(yr + 1, 1, 1, tzinfo=salon_tz) if mo == 12 else datetime(yr, mo + 1, 1, tzinfo=salon_tz)
                    period_end = next_m.astimezone(timezone.utc)
                    pending_query["created_at"] = {"$gte": period_start, "$lt": period_end}
                except Exception:
                    pass
            pending_messages = await WhatsAppMessageLog.find(pending_query).count()

        summary["sent_today"] = sent_today
        summary["pending_messages"] = pending_messages
        summary["timezone"] = tz_name
        return summary

    async def get_admin_usage_overview(
        self,
        billing_period: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Platform-wide Super Admin usage summary broken down by salon, mode, and category."""
        query: Dict[str, Any] = {"is_deleted": False}
        if billing_period:
            query["billing_period"] = billing_period

        entries = await WhatsAppUsageLedger.find(query).to_list() if _beanie_ready(WhatsAppUsageLedger) else []
        overall = self._aggregate_ledger_entries(entries)

        by_salon: Dict[str, List[WhatsAppUsageLedger]] = {}
        for e in entries:
            by_salon.setdefault(e.salon_id, []).append(e)

        salon_summaries = [
            self._aggregate_ledger_entries(s_entries, salon_id=s_id)
            for s_id, s_entries in by_salon.items()
        ]
        return {
            "overall": overall,
            "salons": salon_summaries,
        }

    @staticmethod
    def _aggregate_ledger_entries(
        entries: List[WhatsAppUsageLedger],
        salon_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        total_messages = len(entries)
        sent = 0
        delivered = 0
        read = 0
        failed = 0
        billable_count = 0
        est_cost = 0.0
        act_cost = 0.0
        currency = "INR"
        by_category: Dict[str, Dict[str, Any]] = {}
        by_mode: Dict[str, Dict[str, Any]] = {
            "OWN_NUMBER": {"count": 0, "sent": 0, "delivered": 0, "failed": 0, "estimated_cost": 0.0, "actual_cost": 0.0},
            "MYCHAIR_NUMBER": {"count": 0, "sent": 0, "delivered": 0, "failed": 0, "estimated_cost": 0.0, "actual_cost": 0.0},
        }
        by_purpose: Dict[str, int] = {}

        for e in entries:
            currency = e.currency or currency
            st = (e.provider_status or "").upper()
            if st in {"SENT", "DELIVERED", "READ"}:
                sent += 1
            if st in {"DELIVERED", "READ"}:
                delivered += 1
            if st == "READ":
                read += 1
            if st in {"FAILED", "REFUNDED", "CANCELLED"}:
                failed += 1
            if e.billable:
                billable_count += 1
                est_cost += float(e.estimated_cost or 0.0)
                if e.actual_cost is not None:
                    act_cost += float(e.actual_cost)

            cat = (e.template_category or "UTILITY").upper()
            cat_bucket = by_category.setdefault(cat, {"count": 0, "billable": 0, "failed": 0, "estimated_cost": 0.0, "actual_cost": 0.0})
            cat_bucket["count"] += 1
            if e.billable:
                cat_bucket["billable"] += 1
                cat_bucket["estimated_cost"] = round(cat_bucket["estimated_cost"] + float(e.estimated_cost or 0.0), 4)
                if e.actual_cost is not None:
                    cat_bucket["actual_cost"] = round(cat_bucket["actual_cost"] + float(e.actual_cost), 4)
            if st in {"FAILED", "REFUNDED", "CANCELLED"}:
                cat_bucket["failed"] += 1

            mode = e.connection_mode if e.connection_mode in by_mode else "MYCHAIR_NUMBER"
            m_bucket = by_mode[mode]
            m_bucket["count"] += 1
            if st in {"SENT", "DELIVERED", "READ"}:
                m_bucket["sent"] += 1
            if st in {"DELIVERED", "READ"}:
                m_bucket["delivered"] += 1
            if st in {"FAILED", "REFUNDED", "CANCELLED"}:
                m_bucket["failed"] += 1
            if e.billable:
                m_bucket["estimated_cost"] = round(m_bucket["estimated_cost"] + float(e.estimated_cost or 0.0), 4)
                if e.actual_cost is not None:
                    m_bucket["actual_cost"] = round(m_bucket["actual_cost"] + float(e.actual_cost), 4)

            purpose = e.message_purpose or "GENERAL"
            by_purpose[purpose] = by_purpose.get(purpose, 0) + 1

        res: Dict[str, Any] = {
            "total_messages": total_messages,
            "sent_messages": sent,
            "delivered_messages": delivered,
            "read_messages": read,
            "failed_messages": failed,
            "billable_messages": billable_count,
            "estimated_cost": round(est_cost, 4),
            "actual_cost": round(act_cost, 4),
            "currency": currency,
            "by_category": by_category,
            "by_connection_mode": by_mode,
            "by_purpose": by_purpose,
        }
        if salon_id is not None:
            res["salon_id"] = salon_id
        return res

    @staticmethod
    def normalize_ui_status(raw_status: Optional[str]) -> str:
        if not raw_status:
            return "pending"
        s = str(raw_status).lower().strip()
        if s in ("queued", "sending", "pending"):
            return "pending"
        if s == "sent":
            return "sent"
        if s == "delivered":
            return "delivered"
        if s == "read":
            return "read"
        if s in ("failed", "cancelled"):
            return "failed"
        return s

    async def latest_status_for_bill(self, bill_id: str) -> str:
        log = await WhatsAppMessageLog.find(
            {
                "$or": [{"invoice_id": bill_id}, {"bill_id": bill_id}],
                "is_deleted": False,
            }
        ).sort("-created_at").first_or_none()
        if not log:
            return "pending"
        return self.normalize_ui_status(log.delivery_status or log.status)

    async def latest_status_for_invoice(self, invoice_id: str) -> str:
        log = await WhatsAppMessageLog.find(
            {
                "$or": [{"invoice_id": invoice_id}, {"bill_id": invoice_id}],
                "is_deleted": False,
            }
        ).sort("-created_at").first_or_none()
        if not log:
            return "pending"
        return self.normalize_ui_status(log.delivery_status or log.status)

    async def latest_statuses_for_invoices(self, invoice_ids: List[str]) -> Dict[str, str]:
        if not invoice_ids:
            return {}
        target_ids = [str(x) for x in invoice_ids if x]
        logs = await WhatsAppMessageLog.find(
            {
                "$or": [{"invoice_id": {"$in": target_ids}}, {"bill_id": {"$in": target_ids}}],
                "is_deleted": False,
            }
        ).sort("-created_at").to_list()
        statuses: Dict[str, str] = {}
        for log in logs:
            inv_id = getattr(log, "invoice_id", None)
            bill_id = getattr(log, "bill_id", None)
            if not isinstance(inv_id, str):
                inv_id = None
            if not isinstance(bill_id, str):
                bill_id = None

            ref = inv_id or bill_id
            norm_status = self.normalize_ui_status(log.delivery_status or log.status)
            if ref and ref in target_ids and ref not in statuses:
                statuses[ref] = norm_status
            if inv_id and inv_id in target_ids and inv_id not in statuses:
                statuses[inv_id] = norm_status
            if bill_id and bill_id in target_ids and bill_id not in statuses:
                statuses[bill_id] = norm_status
        return statuses

    async def latest_status_for_appointment(self, appointment_id: str) -> str:
        log = await WhatsAppMessageLog.find(
            {"appointment_id": appointment_id, "is_deleted": False}
        ).sort("-created_at").first_or_none()
        if not log:
            return "pending"
        return self.normalize_ui_status(log.delivery_status or log.status)

    async def latest_statuses_for_appointments(self, appointment_ids: List[str]) -> Dict[str, str]:
        if not appointment_ids:
            return {}
        target_ids = [str(x) for x in appointment_ids if x]
        logs = await WhatsAppMessageLog.find(
            {"appointment_id": {"$in": target_ids}, "is_deleted": False}
        ).sort("-created_at").to_list()
        statuses: Dict[str, str] = {}
        for log in logs:
            appt_id = getattr(log, "appointment_id", None)
            if not isinstance(appt_id, str):
                appt_id = None
            if appt_id and appt_id in target_ids and appt_id not in statuses:
                statuses[appt_id] = self.normalize_ui_status(log.delivery_status or log.status)
        return statuses

    async def send_on_appointment_submit(self, appointment_id: str) -> Optional[WhatsAppMessageLog]:
        """Sends an automatic WhatsApp confirmation when an appointment is submitted/booked."""
        try:
            from app.models.appointment import Appointment

            try:
                appt_obj_id = PydanticObjectId(appointment_id)
            except Exception:
                return None

            appt = await Appointment.find_one({"_id": appt_obj_id, "is_deleted": False})
            if not appt or not appt.salon_id or not appt.customer_phone:
                return None

            creds = await self.resolve_sender_credentials(appt.salon_id)
            if not creds.is_valid:
                return None

            account = creds.salon_account or await self.get_salon_account(appt.salon_id)
            if account and not account.features.get("appointment_confirmations_enabled", True):
                return None

            template_name = (settings.WHATSAPP_APPOINTMENT_TEMPLATE or "").strip()
            if account and account.templates and "appointment_booking" in account.templates:
                template_name = (account.templates.get("appointment_booking") or template_name).strip()

            if creds.connection_mode == "MYCHAIR_NUMBER" and (not template_name or template_name.lower() == "hello_world"):
                logger.info("Appointment WhatsApp skipped: no production-approved appointment template configured")
                return None

            cust_name = appt.customer_name or "Valued Customer"
            appt_time = appt.start_datetime.strftime("%Y-%m-%d %H:%M") if appt.start_datetime else ""

            return await self.send_template_message(
                salon_id=appt.salon_id,
                customer_id=appt.customer_id,
                recipient_phone=appt.customer_phone,
                message_type="APPOINTMENT_BOOKING",
                template_name=template_name,
                template_variables={"1": cust_name, "2": appt_time},
                reference_type="APPOINTMENT",
                reference_id=str(appt.id),
            )
        except Exception as exc:
            logging.getLogger("whatsapp").warning(
                "WhatsApp send_on_appointment_submit background task exception for appointment %s: %s",
                appointment_id,
                exc,
            )
            return None

    async def send_invoice_review_after_completion(self, appointment_id: str) -> Optional[WhatsAppMessageLog]:
        """Sends a WhatsApp feedback/review request after appointment completion."""
        try:
            from app.models.appointment import Appointment

            try:
                appt_obj_id = PydanticObjectId(appointment_id)
            except Exception:
                return None

            appt = await Appointment.find_one({"_id": appt_obj_id, "is_deleted": False})
            if not appt or not appt.salon_id or not appt.customer_phone:
                return None

            creds = await self.resolve_sender_credentials(appt.salon_id)
            if not creds.is_valid:
                return None

            account = creds.salon_account or await self.get_salon_account(appt.salon_id)
            if account and not account.features.get("feedback_requests_enabled", True):
                return None

            template_name = "hello_world"
            if account and account.templates and "feedback_request" in account.templates:
                template_name = account.templates.get("feedback_request", "hello_world")

            cust_name = appt.customer_name or "Valued Customer"

            return await self.send_template_message(
                salon_id=appt.salon_id,
                customer_id=appt.customer_id,
                recipient_phone=appt.customer_phone,
                message_type="FEEDBACK_REQUEST",
                template_name=template_name,
                template_variables={"1": cust_name},
                reference_type="APPOINTMENT",
                reference_id=str(appt.id),
            )
        except Exception as exc:
            logging.getLogger("whatsapp").warning(
                "WhatsApp send_invoice_review_after_completion background task exception for appointment %s: %s",
                appointment_id,
                exc,
            )
            return None


# Global singleton instance
whatsapp_service = WhatsAppService()
