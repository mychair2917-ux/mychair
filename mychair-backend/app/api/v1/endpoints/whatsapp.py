import hashlib
import hmac
import logging
import re
from datetime import datetime, time, timezone
from typing import Any, Dict, List, Optional

from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.api.dependencies.auth import PermissionChecker, get_current_user
from app.api.dependencies.feature_lock import require_feature_unlocked
from app.api.dependencies.super_admin import require_super_admin
from app.auth.rbac_config import (
    ROLE_EMPLOYEE,
    ROLE_SALON_ADMIN,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
    normalize_role,
)
from app.core.config import settings
from app.models.customer import Customer
from app.models.salon import Salon
from app.models.salon_whatsapp_account import SalonWhatsAppAccount
from app.models.user import User
from app.models.whatsapp_message import WhatsAppMessageLog
from app.models.whatsapp_platform import (
    WhatsAppConversationThread,
    WhatsAppNumberRegistration,
    WhatsAppTemplate,
    WhatsAppUsageLedger,
    WhatsAppWebhookEvent,
)
from app.schemas.whatsapp import (
    AdminAssignIncomingMessagePayload,
    AdminProviderConfigPayload,
    AdminTemplateUpsertPayload,
    SalonTemplateConfigPayload,
    WhatsAppConnectPayload,
    WhatsAppConnectionModePayload,
    WhatsAppEmbeddedSignupPayload,
    WhatsAppSendSessionMessagePayload,
    WhatsAppSettingsUpdatePayload,
    WhatsAppTestMessagePayload,
)
from app.services.whatsapp import (
    encrypt_provider_secret,
    is_real_value,
    normalize_phone_number,
    whatsapp_service,
)
from app.utils.api_response import success_response
from app.utils.timezone import KOLKATA_TZ, now_utc

logger = logging.getLogger("whatsapp.api")
router = APIRouter()


def _safe_str(val: Any, default: Optional[str] = None) -> Optional[str]:
    return val if isinstance(val, str) else default


def _safe_bool(val: Any, default: bool = False) -> bool:
    return val if isinstance(val, bool) else default


def _safe_iso(val: Any) -> Optional[str]:
    return val.isoformat() if isinstance(val, datetime) else None


async def _resolve_central_public_phone() -> Optional[str]:
    """Resolves the public display phone number for MyChair's shared central sender (never exposes secrets)."""
    cfg = await whatsapp_service.get_provider_config()
    raw = (
        (getattr(cfg, "central_phone_number", None) if cfg else None)
        or settings.FAST2SMS_CENTRAL_PHONE_NUMBER
        or None
    )
    if not raw or not is_real_value(raw):
        return None
    return normalize_phone_number(raw) or str(raw).strip()


def _parse_date_param(raw: Optional[str], end_of_day: bool = False, tz: Any = KOLKATA_TZ) -> Optional[datetime]:
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip()
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}$", cleaned):
            parsed_date = datetime.strptime(cleaned, "%Y-%m-%d").date()
            dt = datetime.combine(parsed_date, time.max if end_of_day else time.min, tzinfo=tz)
            return dt.astimezone(timezone.utc)
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid date format '{cleaned}'. Expected YYYY-MM-DD or ISO datetime.",
        )


def _extract_message_body(log: WhatsAppMessageLog) -> Optional[str]:
    payload = getattr(log, "message_payload", None)
    if isinstance(payload, dict):
        for key in ("body", "text", "message"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    tpl = getattr(log, "template_name", None)
    if isinstance(tpl, str) and tpl.strip():
        return f"[Template] {tpl.strip()}"
    return None


async def _resolve_customer_names(
    customer_ids: List[str],
    target_salon_id: str,
    user_tenant_id: Optional[str] = None,
) -> Dict[str, str]:
    """Batch-resolves safe customer full names strictly scoped to the salon/tenant."""
    if not customer_ids:
        return {}
    valid_oids: List[PydanticObjectId] = []
    for cid in set(customer_ids):
        try:
            valid_oids.append(PydanticObjectId(str(cid)))
        except Exception:
            continue
    if not valid_oids:
        return {}

    tenant_candidates = {target_salon_id}
    if user_tenant_id and user_tenant_id != "system":
        tenant_candidates.add(user_tenant_id)
    try:
        sal = await Salon.find_one({"_id": PydanticObjectId(target_salon_id), "is_deleted": False})
        if sal and getattr(sal, "tenant_id", None):
            tenant_candidates.add(sal.tenant_id)
    except Exception:
        pass

    try:
        customers = await Customer.find(
            {
                "_id": {"$in": valid_oids},
                "tenant_id": {"$in": list(tenant_candidates)},
                "is_deleted": False,
            }
        ).to_list()
    except Exception:
        return {}

    result: Dict[str, str] = {}
    for c in customers:
        full_name = f"{getattr(c, 'first_name', '') or ''} {getattr(c, 'last_name', '') or ''}".strip()
        if full_name:
            result[str(c.id)] = full_name
    return result


def _sanitize_account_dict(
    acc: Optional[SalonWhatsAppAccount],
    salon_id: str,
    central_phone_number: Optional[str] = None,
) -> Dict[str, Any]:
    """Formats safe salon WhatsApp account representation for the frontend (NEVER exposes secrets)."""
    default_features = {
        "billing_enabled": True,
        "appointment_confirmations_enabled": True,
        "appointment_reminders_enabled": True,
        "birthday_messages_enabled": True,
        "marketing_enabled": True,
    }
    default_templates = {
        "bill_receipt": "hello_world",
        "appointment_confirmation": "hello_world",
        "appointment_reminder": "hello_world",
        "birthday_wish": "hello_world",
    }

    if not acc:
        return {
            "salon_id": salon_id,
            "connected": False,
            "connection_mode": "MYCHAIR_NUMBER",
            "connection_type": "SHARED_CENTRAL",
            "provider": settings.resolved_whatsapp_provider,
            "status": "DISCONNECTED",
            "connection_status": "ACTIVE",
            "verification_status": "UNVERIFIED",
            "coexistence_eligible": False,
            "coexistence_status": "NOT_APPLICABLE",
            "waba_id": None,
            "phone_number_id": None,
            "business_phone_number": None,
            "sender_number": central_phone_number,
            "central_phone_number": central_phone_number,
            "fast2sms_sender_id": None,
            "display_name": None,
            "quality_rating": None,
            "messaging_limit": None,
            "connected_at": None,
            "disconnected_at": None,
            "created_at": None,
            "updated_at": None,
            "features": default_features,
            "templates": default_templates,
        }

    conn_mode = _safe_str(getattr(acc, "connection_mode", None), "MYCHAIR_NUMBER") or "MYCHAIR_NUMBER"
    conn_type = _safe_str(getattr(acc, "connection_type", None), "SHARED_CENTRAL") or "SHARED_CENTRAL"
    provider = _safe_str(getattr(acc, "provider", None), settings.resolved_whatsapp_provider) or "fast2sms"
    acc_status = _safe_str(getattr(acc, "status", None), "DISCONNECTED") or "DISCONNECTED"
    conn_status = _safe_str(getattr(acc, "connection_status", None), "ACTIVE") or "ACTIVE"

    if conn_mode == "MYCHAIR_NUMBER" and acc_status == "CONNECTED" and conn_status == "ACTIVE":
        is_connected = True
    else:
        is_connected = (
            acc_status == "CONNECTED"
            and is_real_value(_safe_str(getattr(acc, "phone_number_id", None)))
            and is_real_value(_safe_str(getattr(acc, "business_phone_number", None)))
            and (provider == "fast2sms" or is_real_value(_safe_str(getattr(acc, "waba_id", None))))
            and conn_status
            not in (
                "VERIFICATION_REQUIRED",
                "COEXISTENCE_REQUIRED",
                "PHONE_SETUP_REQUIRED",
                "AUTHORIZED",
                "PHONE_SELECTION_REQUIRED",
            )
        )

    own_biz_phone = _safe_str(getattr(acc, "business_phone_number", None))
    resolved_sender_number = (
        central_phone_number
        if conn_mode == "MYCHAIR_NUMBER"
        else own_biz_phone
    )

    return {
        "id": str(acc.id) if getattr(acc, "id", None) else None,
        "salon_id": _safe_str(getattr(acc, "salon_id", None), salon_id) or salon_id,
        "connected": is_connected,
        "connection_mode": conn_mode,
        "connection_type": conn_type,
        "provider": provider,
        "status": acc_status,
        "connection_status": conn_status,
        "verification_status": _safe_str(getattr(acc, "verification_status", None), "UNVERIFIED"),
        "coexistence_eligible": _safe_bool(getattr(acc, "coexistence_eligible", None), False),
        "coexistence_status": _safe_str(getattr(acc, "coexistence_status", None), "NOT_APPLICABLE"),
        "waba_id": _safe_str(getattr(acc, "waba_id", None)),
        "phone_number_id": _safe_str(getattr(acc, "phone_number_id", None)),
        "business_phone_number": own_biz_phone,
        "sender_number": resolved_sender_number,
        "central_phone_number": central_phone_number,
        "fast2sms_sender_id": _safe_str(getattr(acc, "fast2sms_sender_id", None)),
        "display_name": _safe_str(getattr(acc, "display_name", None)),
        "quality_rating": _safe_str(getattr(acc, "quality_rating", None)),
        "messaging_limit": _safe_str(getattr(acc, "messaging_limit", None)),
        "last_error": _safe_str(getattr(acc, "last_error", None)),
        "connected_at": _safe_iso(getattr(acc, "connected_at", None)),
        "disconnected_at": _safe_iso(getattr(acc, "disconnected_at", None)),
        "last_synced_at": _safe_iso(getattr(acc, "last_synced_at", None)),
        "created_at": _safe_iso(getattr(acc, "created_at", None)),
        "updated_at": _safe_iso(getattr(acc, "updated_at", None)),
        "features": acc.features if isinstance(getattr(acc, "features", None), dict) else default_features,
        "templates": acc.templates if isinstance(getattr(acc, "templates", None), dict) else default_templates,
    }


def _verify_salon_access(user: User, salon_id: str) -> None:
    """Enforces multi-tenant security rule: user must belong to salon_id unless super admin."""
    if not salon_id or not isinstance(salon_id, str):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid salon_id parameter.",
        )
    if normalize_role(getattr(user, "role", None)) == ROLE_SUPER_ADMIN:
        return

    user_salon_id = getattr(user, "salon_id", None) or getattr(user, "tenant_id", None)
    if not user_salon_id or user_salon_id != salon_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. You can only access your own salon's WhatsApp configuration.",
        )


async def _verify_salon_access_async(user: User, salon_id: str, require_write: bool = False) -> None:
    """
    Enforces strict multi-tenant salon ownership & role permissions:
      - Super Admin: allowed across salons.
      - Salon Owner / Salon Admin: allowed for their tenant_id or any Salon branch belonging to their tenant_id.
      - Salon Manager: read-only access allowed for their tenant/branch; blocked from mutating connection/credentials.
      - Employee: denied WhatsApp admin/settings/usage/messages access.
    """
    if not salon_id or not isinstance(salon_id, str):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid salon_id parameter.")

    role = normalize_role(getattr(user, "role", None))
    if role == ROLE_SUPER_ADMIN:
        return

    if role == ROLE_EMPLOYEE or role not in {ROLE_SALON_OWNER, ROLE_SALON_ADMIN, ROLE_SALON_MANAGER}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. Insufficient permissions for WhatsApp management.",
        )

    if require_write and role not in {ROLE_SALON_OWNER, ROLE_SALON_ADMIN}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. Only Salon Owner or Salon Admin can modify WhatsApp settings.",
        )

    user_tenant_id = getattr(user, "tenant_id", None)
    user_salon_id = getattr(user, "salon_id", None)
    user_branch_id = getattr(user, "branch_id", None)

    if role == ROLE_SALON_MANAGER:
        if user_branch_id:
            if salon_id != user_branch_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied. Branch managers can only access their assigned branch's WhatsApp data.",
                )
            return

    if user_salon_id == salon_id or user_tenant_id == salon_id:
        return

    # Check if salon_id is a Salon branch document owned by user.tenant_id
    if user_tenant_id:
        try:
            sal = await Salon.find_one({"_id": PydanticObjectId(salon_id), "is_deleted": False})
            if sal and sal.tenant_id == user_tenant_id:
                return
        except Exception:
            pass

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Access denied. You can only access your own salon's WhatsApp configuration.",
    )


async def _resolve_authorized_salon_id(
    user: User,
    requested_salon_id: Optional[str],
    require_write: bool = False,
) -> str:
    """
    Resolves salon_id from trusted authenticated user context when omitted,
    and strictly validates ownership when supplied.
    """
    role = normalize_role(getattr(user, "role", None))
    effective_salon_id = (requested_salon_id or "").strip() if isinstance(requested_salon_id, str) else None
    if not effective_salon_id:
        if role == ROLE_SUPER_ADMIN:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="salon_id is required for super_admin requests.",
            )
        effective_salon_id = (
            getattr(user, "branch_id", None)
            or getattr(user, "salon_id", None)
            or getattr(user, "tenant_id", None)
        )
    if not effective_salon_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. No salon context associated with authenticated user.",
        )
    await _verify_salon_access_async(user, effective_salon_id, require_write=require_write)
    return effective_salon_id


@router.get("/config", dependencies=[Depends(require_feature_unlocked("settings"))])
async def get_whatsapp_config(
    current_user: User = Depends(get_current_user),
):
    """
    Returns public WhatsApp configuration (safe flags only — NEVER exposes API keys or secrets).
    """
    app_id = settings.META_APP_ID or settings.WHATSAPP_PHONE_NUMBER_ID
    config_id = settings.META_EMBEDDED_SIGNUP_CONFIG_ID
    redirect_uri = settings.META_OAUTH_REDIRECT_URI or "https://mychair.co.in/admin/settings"

    cfg = await whatsapp_service.get_provider_config()
    central_phone_id = (cfg.central_phone_number_id if cfg else None) or settings.FAST2SMS_CENTRAL_PHONE_NUMBER_ID or settings.WHATSAPP_PHONE_NUMBER_ID
    central_phone = await _resolve_central_public_phone()

    return success_response(
        "WhatsApp configuration retrieved",
        data={
            "app_id": app_id if app_id else None,
            "config_id": config_id if config_id else None,
            "oauth_redirect_uri": redirect_uri,
            "configured": bool(app_id and config_id),
            "provider": (cfg.provider if cfg else settings.resolved_whatsapp_provider),
            "coexistence_supported": (cfg.coexistence_supported if cfg else True),
            "central_number_available": bool(is_real_value(central_phone_id)),
            "central_phone_number": central_phone,
        },
    )


@router.get("/status", dependencies=[Depends(require_feature_unlocked("settings"))])
async def get_whatsapp_status(
    salon_id: Optional[str] = Query(default=None, description="Optional Salon ID (derived from auth context if omitted)"),
    current_user: User = Depends(get_current_user),
):
    """Returns safe connection status and feature toggles for the salon's WhatsApp integration."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=False)

    try:
        account = await whatsapp_service.get_salon_account(target_salon_id)
        central_phone = await _resolve_central_public_phone()
        data = _sanitize_account_dict(account, target_salon_id, central_phone_number=central_phone)
        return success_response("WhatsApp status retrieved successfully", data=data)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Unhandled exception in WhatsApp status check for salon_id=%s: %s", salon_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve WhatsApp status due to an internal server error.",
        )


@router.put("/connection", dependencies=[Depends(require_feature_unlocked("settings"))])
async def configure_whatsapp_connection(
    payload: WhatsAppConnectionModePayload,
    current_user: User = Depends(get_current_user),
):
    """
    Configures a salon's WhatsApp connection choice:
      1. Connect My Own WhatsApp Number (OWN_NUMBER -> COEXISTENCE or API_ONLY)
      2. Use MyChair WhatsApp Number (MYCHAIR_NUMBER -> SHARED_CENTRAL)
    """
    target_salon_id = await _resolve_authorized_salon_id(current_user, payload.salon_id, require_write=True)

    try:
        account = await whatsapp_service.configure_salon_connection(
            salon_id=target_salon_id,
            tenant_id=current_user.tenant_id or target_salon_id,
            connection_mode=payload.connection_mode,
            connection_type=payload.connection_type,
            phone_number=payload.phone_number,
            phone_number_id=payload.phone_number_id,
            waba_id=payload.waba_id,
            fast2sms_sender_id=payload.fast2sms_sender_id,
            display_name=payload.display_name,
            verify_with_provider=payload.verify_with_provider,
        )
        central_phone = await _resolve_central_public_phone()
        return success_response(
            "Salon WhatsApp connection settings updated",
            data=_sanitize_account_dict(account, target_salon_id, central_phone_number=central_phone),
        )
    except ValueError as exc:
        code = status.HTTP_409_CONFLICT if "already connected" in str(exc).lower() else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=str(exc))


@router.post("/own-number/verify", dependencies=[Depends(require_feature_unlocked("settings"))])
async def verify_own_whatsapp_number(
    salon_id: Optional[str] = Query(default=None, description="Optional Salon ID"),
    current_user: User = Depends(get_current_user),
):
    """Verifies a salon's own connected number against Fast2SMS `dlt_manager` API."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=True)
    try:
        account = await whatsapp_service.verify_own_number_with_provider(target_salon_id)
        central_phone = await _resolve_central_public_phone()
        return success_response(
            "Own WhatsApp number verification check completed",
            data=_sanitize_account_dict(account, target_salon_id, central_phone_number=central_phone),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/embedded-signup/exchange", dependencies=[Depends(require_feature_unlocked("settings"))])
async def exchange_embedded_signup(
    payload: WhatsAppEmbeddedSignupPayload,
    current_user: User = Depends(get_current_user),
):
    """Onboarding exchange endpoint for Meta Embedded Signup."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, payload.salon_id, require_write=True)

    try:
        account = await whatsapp_service.exchange_embedded_signup_code(
            salon_id=target_salon_id,
            tenant_id=current_user.tenant_id or target_salon_id,
            code=payload.code,
            waba_id=payload.waba_id,
            phone_number_id=payload.phone_number_id,
        )
    except ValueError as exc:
        code = status.HTTP_409_CONFLICT if "already connected" in str(exc).lower() else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=str(exc))
    except Exception as exc:
        logger.exception("Error in embedded signup exchange for salon %s: %s", target_salon_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to complete Meta Embedded Signup onboarding: {str(exc)}",
        )

    central_phone = await _resolve_central_public_phone()
    return success_response(
        "Meta WhatsApp onboarding completed successfully",
        data=_sanitize_account_dict(account, target_salon_id, central_phone_number=central_phone),
    )


@router.post("/connect", dependencies=[Depends(require_feature_unlocked("settings"))])
async def connect_whatsapp(
    payload: WhatsAppConnectPayload,
    current_user: User = Depends(get_current_user),
):
    """Connects or updates salon's own WhatsApp Business Account credentials."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, payload.salon_id, require_write=True)

    try:
        account = await whatsapp_service.connect_salon_waba(
            salon_id=target_salon_id,
            tenant_id=current_user.tenant_id or target_salon_id,
            waba_id=payload.waba_id,
            phone_number_id=payload.phone_number_id,
            business_phone_number=payload.business_phone_number,
            display_name=payload.display_name or "Salon WhatsApp",
            access_token=payload.access_token,
            connection_status=payload.connection_status or "ACTIVE",
            connection_type=payload.connection_type or "API_ONLY",
            fast2sms_sender_id=payload.fast2sms_sender_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    central_phone = await _resolve_central_public_phone()
    return success_response(
        "WhatsApp connected successfully",
        data=_sanitize_account_dict(account, target_salon_id, central_phone_number=central_phone),
    )


@router.post("/disconnect", dependencies=[Depends(require_feature_unlocked("settings"))])
async def disconnect_whatsapp(
    salon_id: Optional[str] = Query(default=None, description="Optional Salon ID"),
    current_user: User = Depends(get_current_user),
):
    """Disconnects salon WhatsApp Business Account."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=True)
    account = await whatsapp_service.disconnect_salon_waba(target_salon_id)
    central_phone = await _resolve_central_public_phone()
    return success_response(
        "WhatsApp disconnected successfully",
        data=_sanitize_account_dict(account, target_salon_id, central_phone_number=central_phone),
    )


@router.patch("/settings", dependencies=[Depends(require_feature_unlocked("settings"))])
async def update_whatsapp_settings(
    payload: WhatsAppSettingsUpdatePayload,
    current_user: User = Depends(get_current_user),
):
    """Updates feature toggles and template mappings for a salon's WhatsApp integration."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, payload.salon_id, require_write=True)
    account = await whatsapp_service.get_or_create_salon_account(target_salon_id, current_user.tenant_id)

    if payload.features is not None:
        updated_features = account.features or {}
        updated_features.update(payload.features)
        account.features = updated_features

    if payload.templates is not None:
        updated_templates = account.templates or {}
        updated_templates.update(payload.templates)
        account.templates = updated_templates

    await account.save()
    central_phone = await _resolve_central_public_phone()
    return success_response(
        "WhatsApp settings updated successfully",
        data=_sanitize_account_dict(account, target_salon_id, central_phone_number=central_phone),
    )


@router.post("/test", dependencies=[Depends(require_feature_unlocked("settings"))])
async def send_test_whatsapp_message(
    payload: WhatsAppTestMessagePayload,
    current_user: User = Depends(get_current_user),
):
    """Sends a test WhatsApp message using the salon's resolved sender."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, payload.salon_id, require_write=True)

    log = await whatsapp_service.send_test_message(
        salon_id=target_salon_id,
        test_phone=payload.recipient_phone,
    )

    return success_response(
        "Test message dispatch completed",
        data={
            "id": str(log.id),
            "status": log.status,
            "delivery_status": log.delivery_status,
            "phone_number": log.phone_number,
            "connection_mode": getattr(log, "connection_mode", "MYCHAIR_NUMBER"),
            "sender_type": log.sender_type,
            "provider_message_id": getattr(log, "provider_message_id", None) or log.wamid,
            "wamid": log.wamid,
            "error_message": log.error_message,
        },
    )


@router.post("/session-message", dependencies=[Depends(require_feature_unlocked("settings"))])
async def send_session_whatsapp_message(
    payload: WhatsAppSendSessionMessagePayload,
    current_user: User = Depends(get_current_user),
):
    """Sends a 24h customer-window session reply scoped strictly to the salon."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, payload.salon_id, require_write=True)
    try:
        log = await whatsapp_service.send_session_message(
            salon_id=target_salon_id,
            customer_id=payload.customer_id,
            recipient_phone=payload.recipient_phone,
            message_body=payload.message_body,
            tenant_id=current_user.tenant_id or target_salon_id,
            require_active_session=True,
        )
        return success_response(
            "Session message processed",
            data={
                "id": str(log.id),
                "status": log.status,
                "provider_message_id": log.provider_message_id or log.wamid,
                "error_message": log.error_message,
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/templates", dependencies=[Depends(require_feature_unlocked("settings"))])
async def list_salon_whatsapp_templates(
    salon_id: Optional[str] = Query(default=None, description="Optional Salon ID"),
    current_user: User = Depends(get_current_user),
):
    """Lists approved/available templates and salon-specific template configurations."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=False)
    result = await whatsapp_service.list_templates_for_salon(target_salon_id)

    return success_response(
        "WhatsApp templates retrieved",
        data={
            "connection_mode": result["connection_mode"],
            "templates": [
                {
                    "id": str(t.id),
                    "owner_scope": t.owner_scope,
                    "provider": t.provider,
                    "provider_template_id": t.provider_template_id,
                    "meta_template_id": t.meta_template_id,
                    "template_name": t.template_name,
                    "language": t.language,
                    "category": t.category,
                    "approval_status": t.approval_status,
                    "var_count": t.var_count,
                    "variable_names": t.variable_names,
                    "header_type": t.header_type,
                    "body_text": t.body_text,
                    "allow_salon_customization": t.allow_salon_customization,
                }
                for t in result["templates"]
            ],
            "salon_configs": [
                {
                    "id": str(c.id),
                    "purpose": c.purpose,
                    "template_name": c.template_name,
                    "provider_template_id": c.provider_template_id,
                    "language": c.language,
                    "custom_variables": c.custom_variables,
                    "is_enabled": c.is_enabled,
                }
                for c in result["salon_configs"]
            ],
        },
    )


@router.put("/templates/salon-config", dependencies=[Depends(require_feature_unlocked("settings"))])
async def update_salon_template_config(
    payload: SalonTemplateConfigPayload,
    current_user: User = Depends(get_current_user),
):
    """Maps an approved WhatsApp template to a salon purpose and saves safe variable overrides."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, payload.salon_id, require_write=True)
    try:
        cfg = await whatsapp_service.set_salon_template_config(
            salon_id=target_salon_id,
            tenant_id=current_user.tenant_id or target_salon_id,
            purpose=payload.purpose,
            template_name=payload.template_name,
            language=payload.language,
            custom_variables=payload.custom_variables,
            is_enabled=payload.is_enabled,
        )
        return success_response(
            "Salon WhatsApp template configuration saved",
            data={
                "id": str(cfg.id),
                "salon_id": cfg.salon_id,
                "purpose": cfg.purpose,
                "template_name": cfg.template_name,
                "provider_template_id": cfg.provider_template_id,
                "language": cfg.language,
                "custom_variables": cfg.custom_variables,
                "is_enabled": cfg.is_enabled,
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/templates/sync", dependencies=[Depends(require_feature_unlocked("settings"))])
async def sync_salon_templates(
    salon_id: Optional[str] = Query(default=None, description="Salon ID"),
    current_user: User = Depends(get_current_user),
):
    """Syncs templates from Fast2SMS for a salon's own WABA (or central WABA for Super Admin)."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=True)
    account = await whatsapp_service.get_salon_account(target_salon_id)
    role = normalize_role(getattr(current_user, "role", None))
    is_own = account and getattr(account, "connection_mode", None) == "OWN_NUMBER" and is_real_value(account.phone_number_id)

    if not is_own and role != ROLE_SUPER_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Salons using MyChair's shared WhatsApp number cannot mutate shared WABA templates.",
        )

    try:
        synced = await whatsapp_service.sync_provider_templates(
            salon_id=target_salon_id if is_own else None,
            phone_number_id=account.phone_number_id if is_own else None,
            owner_scope="SALON" if is_own else "CENTRAL_PLATFORM",
        )
        return success_response(
            "Templates synced successfully",
            data={"synced_count": len(synced)},
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/messages", dependencies=[Depends(require_feature_unlocked("settings"))])
async def list_whatsapp_messages(
    salon_id: Optional[str] = Query(default=None, description="Salon ID"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    message_type: Optional[str] = Query(default=None),
    direction: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None, description="YYYY-MM-DD or ISO datetime"),
    end_date: Optional[str] = Query(default=None, description="YYYY-MM-DD or ISO datetime"),
    template_name: Optional[str] = Query(default=None),
    connection_mode: Optional[str] = Query(default=None),
    customer_phone: Optional[str] = Query(default=None),
    current_user: User = Depends(get_current_user),
):
    """Retrieves paginated audit log of WhatsApp messages strictly scoped to the authorized salon."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=False)
    salon_tz, _ = await whatsapp_service.resolve_salon_timezone(target_salon_id)

    start_dt = _parse_date_param(start_date, end_of_day=False, tz=salon_tz)
    end_dt = _parse_date_param(end_date, end_of_day=True, tz=salon_tz)
    if start_dt and end_dt and start_dt > end_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date cannot be after end_date.",
        )

    query: Dict[str, Any] = {"salon_id": target_salon_id, "is_deleted": False}
    if status_filter:
        query["status"] = status_filter.strip().upper()
    if message_type:
        query["message_type"] = message_type.strip().upper()
    if direction:
        query["direction"] = direction.strip().upper()
    if connection_mode:
        query["connection_mode"] = connection_mode.strip().upper()
    if template_name and template_name.strip():
        query["template_name"] = {"$regex": re.escape(template_name.strip()), "$options": "i"}
    if customer_phone and customer_phone.strip():
        digits = re.sub(r"\D+", "", customer_phone.strip())
        needle = digits if digits else customer_phone.strip()
        query["phone_number"] = {"$regex": re.escape(needle), "$options": "i"}
    if start_dt or end_dt:
        date_q: Dict[str, Any] = {}
        if start_dt:
            date_q["$gte"] = start_dt
        if end_dt:
            date_q["$lte"] = end_dt
        query["created_at"] = date_q

    total = await WhatsAppMessageLog.find(query).count()
    skip = (page - 1) * limit
    logs = await WhatsAppMessageLog.find(query).sort("-created_at").skip(skip).limit(limit).to_list()

    customer_names = await _resolve_customer_names(
        [str(l.customer_id) for l in logs if getattr(l, "customer_id", None)],
        target_salon_id=target_salon_id,
        user_tenant_id=getattr(current_user, "tenant_id", None),
    )

    items = [
        {
            "id": str(l.id),
            "salon_id": l.salon_id,
            "customer_id": l.customer_id,
            "customer_name": customer_names.get(str(l.customer_id)) if l.customer_id else None,
            "phone_number": l.phone_number,
            "direction": getattr(l, "direction", "OUTBOUND"),
            "connection_mode": getattr(l, "connection_mode", "MYCHAIR_NUMBER"),
            "sender_type": getattr(l, "sender_type", "PLATFORM"),
            "sender_number": getattr(l, "sender_number", None),
            "message_type": l.message_type,
            "message_purpose": getattr(l, "message_purpose", l.message_type),
            "message_body": _extract_message_body(l),
            "status": l.status,
            "delivery_status": l.delivery_status,
            "template_name": l.template_name,
            "template_category": getattr(l, "template_category", None),
            "provider_message_id": getattr(l, "provider_message_id", None) or l.wamid,
            "wamid": l.wamid,
            "reference_type": l.reference_type,
            "reference_id": l.reference_id,
            "estimated_cost": getattr(l, "estimated_cost", 0.0),
            "actual_cost": getattr(l, "actual_cost", None),
            "currency": getattr(l, "currency", "INR"),
            "routing_status": getattr(l, "routing_status", None),
            "error_message": l.error_message,
            "sent_at": l.sent_at.isoformat() if l.sent_at else None,
            "delivered_at": l.delivered_at.isoformat() if l.delivered_at else None,
            "read_at": l.read_at.isoformat() if l.read_at else None,
            "failed_at": l.failed_at.isoformat() if l.failed_at else None,
            "created_at": l.created_at.isoformat() if l.created_at else None,
        }
        for l in logs
    ]

    pages = max(1, (total + limit - 1) // limit) if total > 0 else 1
    return success_response(
        "WhatsApp message logs retrieved successfully",
        data={"items": items, "total": total, "page": page, "limit": limit, "pages": pages},
    )


@router.get("/conversations", dependencies=[Depends(require_feature_unlocked("settings"))])
async def list_salon_conversations(
    salon_id: Optional[str] = Query(default=None, description="Salon ID"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
):
    """Lists customer WhatsApp conversations strictly isolated to the authorized salon."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=False)

    query = {"salon_id": target_salon_id, "is_deleted": False}
    total = await WhatsAppConversationThread.find(query).count()
    skip = (page - 1) * limit
    threads = await WhatsAppConversationThread.find(query).sort("-updated_at").skip(skip).limit(limit).to_list()

    customer_names = await _resolve_customer_names(
        [str(t.customer_id) for t in threads if getattr(t, "customer_id", None)],
        target_salon_id=target_salon_id,
        user_tenant_id=getattr(current_user, "tenant_id", None),
    )

    items = [
        {
            "id": str(t.id),
            "salon_id": t.salon_id,
            "customer_id": t.customer_id,
            "customer_name": customer_names.get(str(t.customer_id)) if t.customer_id else None,
            "customer_phone": t.customer_phone,
            "connection_mode": t.connection_mode,
            "sender_number": t.sender_number,
            "last_message_purpose": t.last_message_purpose,
            "last_outbound_at": _safe_iso(t.last_outbound_at),
            "last_inbound_at": _safe_iso(t.last_inbound_at),
            "session_window_expires_at": _safe_iso(t.session_window_expires_at),
        }
        for t in threads
    ]
    pages = max(1, (total + limit - 1) // limit) if total > 0 else 1
    return success_response(
        "WhatsApp conversations retrieved",
        data={"items": items, "total": total, "page": page, "limit": limit, "pages": pages},
    )


@router.get("/conversations/{conversation_id}/messages", dependencies=[Depends(require_feature_unlocked("settings"))])
async def get_conversation_messages(
    conversation_id: str,
    salon_id: Optional[str] = Query(default=None, description="Salon ID"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    """Returns full chronological message history for an authorized salon's WhatsApp conversation thread."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=False)

    try:
        conv_oid = PydanticObjectId(conversation_id)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid conversation ID.")

    thread = await WhatsAppConversationThread.find_one({"_id": conv_oid, "is_deleted": False})
    if not thread:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    if thread.salon_id != target_salon_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. This conversation belongs to another salon.",
        )

    norm_phone = normalize_phone_number(thread.customer_phone) or thread.customer_phone
    tail = norm_phone[-10:] if norm_phone else ""
    msg_query: Dict[str, Any] = {
        "salon_id": target_salon_id,
        "is_deleted": False,
        "routing_status": {"$ne": "UNASSIGNED"},
    }
    if tail:
        msg_query["phone_number"] = {"$regex": f"{re.escape(tail)}$"}
    elif norm_phone:
        msg_query["phone_number"] = norm_phone

    total = await WhatsAppMessageLog.find(msg_query).count()
    skip = (page - 1) * limit
    logs = await WhatsAppMessageLog.find(msg_query).sort("created_at").skip(skip).limit(limit).to_list()

    cust_ids = [str(l.customer_id) for l in logs if getattr(l, "customer_id", None)]
    if thread.customer_id:
        cust_ids.append(str(thread.customer_id))
    customer_names = await _resolve_customer_names(
        cust_ids,
        target_salon_id=target_salon_id,
        user_tenant_id=getattr(current_user, "tenant_id", None),
    )

    items = [
        {
            "id": str(l.id),
            "salon_id": l.salon_id,
            "customer_id": l.customer_id,
            "customer_name": customer_names.get(str(l.customer_id)) if l.customer_id else None,
            "phone_number": l.phone_number,
            "direction": getattr(l, "direction", "OUTBOUND"),
            "connection_mode": getattr(l, "connection_mode", "MYCHAIR_NUMBER"),
            "sender_type": getattr(l, "sender_type", "PLATFORM"),
            "sender_number": getattr(l, "sender_number", None),
            "message_type": l.message_type,
            "message_purpose": getattr(l, "message_purpose", l.message_type),
            "message_body": _extract_message_body(l),
            "status": l.status,
            "delivery_status": l.delivery_status,
            "template_name": l.template_name,
            "provider_message_id": getattr(l, "provider_message_id", None) or l.wamid,
            "error_message": l.error_message,
            "sent_at": _safe_iso(l.sent_at),
            "delivered_at": _safe_iso(l.delivered_at),
            "read_at": _safe_iso(l.read_at),
            "failed_at": _safe_iso(l.failed_at),
            "created_at": _safe_iso(l.created_at),
        }
        for l in logs
    ]

    pages = max(1, (total + limit - 1) // limit) if total > 0 else 1
    return success_response(
        "Conversation messages retrieved",
        data={
            "thread": {
                "id": str(thread.id),
                "salon_id": thread.salon_id,
                "customer_id": thread.customer_id,
                "customer_name": customer_names.get(str(thread.customer_id)) if thread.customer_id else None,
                "customer_phone": thread.customer_phone,
                "connection_mode": thread.connection_mode,
                "sender_number": thread.sender_number,
                "last_outbound_at": _safe_iso(thread.last_outbound_at),
                "last_inbound_at": _safe_iso(thread.last_inbound_at),
                "session_window_expires_at": _safe_iso(thread.session_window_expires_at),
            },
            "items": items,
            "total": total,
            "page": page,
            "limit": limit,
            "pages": pages,
        },
    )


@router.get("/usage/summary", dependencies=[Depends(require_feature_unlocked("settings"))])
async def get_salon_usage_summary(
    salon_id: Optional[str] = Query(default=None, description="Salon ID"),
    billing_period: Optional[str] = Query(default=None, description="YYYY-MM"),
    start_date: Optional[str] = Query(default=None, description="YYYY-MM-DD or ISO datetime"),
    end_date: Optional[str] = Query(default=None, description="YYYY-MM-DD or ISO datetime"),
    current_user: User = Depends(get_current_user),
):
    """Returns salon-specific WhatsApp usage, today/pending counts, category breakdown, and cost totals."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=False)
    salon_tz, _ = await whatsapp_service.resolve_salon_timezone(target_salon_id)

    start_dt = _parse_date_param(start_date, end_of_day=False, tz=salon_tz)
    end_dt = _parse_date_param(end_date, end_of_day=True, tz=salon_tz)
    if start_dt and end_dt and start_dt > end_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date cannot be after end_date.",
        )

    summary = await whatsapp_service.get_salon_usage_summary(
        salon_id=target_salon_id,
        billing_period=billing_period,
        start_date=start_dt,
        end_date=end_dt,
    )
    account = await whatsapp_service.get_salon_account(target_salon_id)
    central_phone = await _resolve_central_public_phone()
    conn_mode = _safe_str(getattr(account, "connection_mode", None), "MYCHAIR_NUMBER") or "MYCHAIR_NUMBER"
    sender_num = (
        _safe_str(getattr(account, "business_phone_number", None))
        if conn_mode == "OWN_NUMBER"
        else central_phone
    )
    summary["connection_mode"] = conn_mode
    summary["sender_number"] = sender_num
    return success_response("Salon WhatsApp usage summary retrieved", data=summary)


@router.get("/usage/ledger", dependencies=[Depends(require_feature_unlocked("settings"))])
async def list_salon_usage_ledger(
    salon_id: Optional[str] = Query(default=None, description="Salon ID"),
    billing_period: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
):
    """Returns paginated per-message WhatsApp usage ledger entries strictly scoped to the authorized salon."""
    target_salon_id = await _resolve_authorized_salon_id(current_user, salon_id, require_write=False)

    query: Dict[str, Any] = {"salon_id": target_salon_id, "is_deleted": False}
    if billing_period:
        query["billing_period"] = billing_period

    total = await WhatsAppUsageLedger.find(query).count()
    skip = (page - 1) * limit
    entries = await WhatsAppUsageLedger.find(query).sort("-created_at").skip(skip).limit(limit).to_list()

    items = [
        {
            "id": str(e.id),
            "salon_id": e.salon_id,
            "message_id": e.message_id,
            "provider_message_id": e.provider_message_id,
            "connection_mode": e.connection_mode,
            "sender_type": e.sender_type,
            "sender_number": e.sender_number,
            "recipient_number": e.recipient_number,
            "template_name": e.template_name,
            "template_category": e.template_category,
            "message_purpose": e.message_purpose,
            "provider_status": e.provider_status,
            "billable": e.billable,
            "estimated_cost": e.estimated_cost,
            "actual_cost": e.actual_cost,
            "currency": e.currency,
            "billing_period": e.billing_period,
            "sent_at": _safe_iso(e.sent_at),
            "delivered_at": _safe_iso(e.delivered_at),
            "failed_at": _safe_iso(e.failed_at),
        }
        for e in entries
    ]
    pages = max(1, (total + limit - 1) // limit) if total > 0 else 1
    return success_response(
        "Salon WhatsApp usage ledger retrieved",
        data={"items": items, "total": total, "page": page, "limit": limit, "pages": pages},
    )


# ==============================================================================
# Super Admin Central Management & Platform Reporting Endpoints
# ==============================================================================

@router.get("/admin/salons")
async def get_admin_salons_whatsapp(
    current_user: User = Depends(require_super_admin),
):
    """(Super Admin only) Overview of WhatsApp connection status across all salons."""
    salons = await Salon.find({"is_deleted": False}).to_list()
    accounts = await SalonWhatsAppAccount.find({"is_deleted": False}).to_list()

    account_map = {acc.salon_id: acc for acc in accounts}

    items = []
    for s in salons:
        s_id = str(s.id)
        acc = account_map.get(s_id)
        last_log = await WhatsAppMessageLog.find({"salon_id": s_id, "is_deleted": False}).sort("-created_at").first_or_none()

        items.append({
            "salon_id": s_id,
            "salon_name": s.name,
            "connection_mode": acc.connection_mode if acc else "MYCHAIR_NUMBER",
            "connection_type": acc.connection_type if acc else "SHARED_CENTRAL",
            "provider": acc.provider if acc else settings.resolved_whatsapp_provider,
            "status": acc.status if acc else "DISCONNECTED",
            "connection_status": acc.connection_status if acc else "ACTIVE",
            "verification_status": acc.verification_status if acc else "UNVERIFIED",
            "phone_number": acc.business_phone_number if acc else s.phone,
            "display_name": acc.display_name if acc else None,
            "last_message_at": last_log.created_at.isoformat() if last_log and last_log.created_at else None,
            "connected_at": acc.connected_at.isoformat() if acc and acc.connected_at else None,
        })

    return success_response("Admin WhatsApp salon overview retrieved", data=items)


@router.get("/admin/provider-config")
async def get_admin_provider_config(
    current_user: User = Depends(require_super_admin),
):
    """(Super Admin only) Returns central Fast2SMS provider configuration (secrets masked)."""
    cfg = await whatsapp_service.get_or_create_provider_config()
    api_key = await whatsapp_service._resolve_central_fast2sms_api_key(cfg)
    webhook_secret = await whatsapp_service._resolve_fast2sms_webhook_secret(cfg)

    return success_response(
        "Central WhatsApp provider config retrieved",
        data={
            "id": str(cfg.id) if cfg else None,
            "provider": cfg.provider if cfg else settings.resolved_whatsapp_provider,
            "is_active": cfg.is_active if cfg else True,
            "central_waba_id": cfg.central_waba_id if cfg else None,
            "central_phone_number_id": cfg.central_phone_number_id if cfg else None,
            "central_phone_number": cfg.central_phone_number if cfg else None,
            "fast2sms_sender_id": cfg.fast2sms_sender_id if cfg else None,
            "display_name": cfg.display_name if cfg else "MyChair WhatsApp",
            "has_api_key": bool(api_key),
            "has_webhook_secret": bool(webhook_secret),
            "category_rates": cfg.category_rates if cfg else {},
            "currency": cfg.currency if cfg else "INR",
            "coexistence_supported": cfg.coexistence_supported if cfg else True,
            "last_wallet_balance": cfg.last_wallet_balance if cfg else None,
            "last_wallet_checked_at": _safe_iso(cfg.last_wallet_checked_at) if cfg else None,
        },
    )


@router.put("/admin/provider-config")
async def update_admin_provider_config(
    payload: AdminProviderConfigPayload,
    current_user: User = Depends(require_super_admin),
):
    """(Super Admin only) Updates central MyChair WhatsApp number & encrypted Fast2SMS credentials."""
    cfg = await whatsapp_service.get_or_create_provider_config()
    if not cfg:
        raise HTTPException(status_code=500, detail="Provider config store unavailable")

    cfg.provider = payload.provider
    cfg.is_active = payload.is_active
    if payload.central_waba_id is not None:
        cfg.central_waba_id = payload.central_waba_id.strip() or None
    if payload.central_phone_number_id is not None:
        cfg.central_phone_number_id = payload.central_phone_number_id.strip() or None
    if payload.central_phone_number is not None:
        cfg.central_phone_number = normalize_phone_number(payload.central_phone_number) or None
    if payload.fast2sms_sender_id is not None:
        cfg.fast2sms_sender_id = payload.fast2sms_sender_id.strip() or None
    cfg.display_name = payload.display_name
    if payload.category_rates is not None:
        cfg.category_rates = payload.category_rates
    cfg.currency = payload.currency
    cfg.coexistence_supported = payload.coexistence_supported

    enc_creds = dict(cfg.credentials_encrypted or {})
    if payload.api_key:
        enc_creds["api_key"] = encrypt_provider_secret(payload.api_key.strip())
    if payload.webhook_secret:
        enc_creds["webhook_secret"] = encrypt_provider_secret(payload.webhook_secret.strip())
    cfg.credentials_encrypted = enc_creds
    cfg.updated_at = now_utc()
    cfg.updated_by = str(current_user.id)
    await cfg.save()

    # Upsert central number registration
    if cfg.central_phone_number_id and cfg.central_phone_number:
        reg = await WhatsAppNumberRegistration.find_one(
            {"owner_scope": "CENTRAL_PLATFORM", "phone_number_id": cfg.central_phone_number_id, "is_deleted": False}
        )
        if not reg:
            reg = WhatsAppNumberRegistration(
                tenant_id="platform",
                salon_id=None,
                owner_scope="CENTRAL_PLATFORM",
                provider=cfg.provider,
                connection_type="SHARED_CENTRAL",
                phone_number=cfg.central_phone_number,
                phone_number_id=cfg.central_phone_number_id,
            )
        reg.waba_id = cfg.central_waba_id
        reg.fast2sms_sender_id = cfg.fast2sms_sender_id
        reg.display_name = cfg.display_name
        reg.registration_status = "CONNECTED" if cfg.is_active else "DISCONNECTED"
        reg.verification_status = "VERIFIED"
        reg.last_synced_at = now_utc()
        await reg.save()

    return success_response(
        "Central WhatsApp provider configuration saved",
        data={
            "provider": cfg.provider,
            "central_phone_number": cfg.central_phone_number,
            "central_phone_number_id": cfg.central_phone_number_id,
            "has_api_key": bool(await whatsapp_service._resolve_central_fast2sms_api_key(cfg)),
            "has_webhook_secret": bool(await whatsapp_service._resolve_fast2sms_webhook_secret(cfg)),
        },
    )


@router.post("/admin/provider-config/sync")
async def sync_admin_fast2sms_account(
    current_user: User = Depends(require_super_admin),
):
    """(Super Admin only) Syncs registered numbers, central templates, and wallet balance from Fast2SMS."""
    cfg = await whatsapp_service.get_or_create_provider_config()
    api_key = await whatsapp_service._resolve_central_fast2sms_api_key(cfg)
    if not api_key:
        raise HTTPException(status_code=400, detail="Fast2SMS API key is not configured.")

    wallet_res = await whatsapp_service.fast2sms_provider.get_wallet_balance(api_key)
    if wallet_res.get("success") and cfg:
        cfg.last_wallet_balance = wallet_res.get("balance")
        cfg.last_wallet_checked_at = now_utc()
        await cfg.save()

    numbers_res = await whatsapp_service.fast2sms_provider.fetch_numbers(api_key)
    synced_templates = []
    try:
        synced_templates = await whatsapp_service.sync_provider_templates(
            salon_id=None,
            phone_number_id=cfg.central_phone_number_id if cfg else None,
            owner_scope="CENTRAL_PLATFORM",
        )
    except ValueError:
        pass

    return success_response(
        "Fast2SMS account sync completed",
        data={
            "wallet_balance": wallet_res.get("balance"),
            "numbers_found": len(numbers_res.get("numbers") or []),
            "templates_synced": len(synced_templates),
        },
    )


@router.post("/admin/templates")
async def upsert_admin_whatsapp_template(
    payload: AdminTemplateUpsertPayload,
    current_user: User = Depends(require_super_admin),
):
    """(Super Admin only) Registers or updates an approved WhatsApp template in the platform registry."""
    query: Dict[str, Any] = {
        "owner_scope": payload.owner_scope,
        "template_name": payload.template_name,
        "language": payload.language,
        "is_deleted": False,
    }
    if payload.owner_scope == "SALON":
        if not payload.salon_id:
            raise HTTPException(status_code=400, detail="salon_id is required when owner_scope is SALON")
        query["salon_id"] = payload.salon_id

    tpl = await WhatsAppTemplate.find_one(query)
    if not tpl:
        tpl = WhatsAppTemplate(
            tenant_id=payload.salon_id or "platform",
            salon_id=payload.salon_id,
            owner_scope=payload.owner_scope,
            provider=payload.provider,
            template_name=payload.template_name,
            language=payload.language,
        )
    tpl.waba_id = payload.waba_id
    tpl.phone_number_id = payload.phone_number_id
    tpl.provider_template_id = payload.provider_template_id
    tpl.meta_template_id = payload.meta_template_id
    tpl.category = payload.category
    tpl.approval_status = payload.approval_status
    tpl.var_count = payload.var_count
    tpl.variable_names = payload.variable_names
    tpl.header_type = payload.header_type
    tpl.body_text = payload.body_text
    tpl.allow_salon_customization = payload.allow_salon_customization
    tpl.last_synced_at = now_utc()
    await tpl.save()

    return success_response(
        "WhatsApp template saved",
        data={
            "id": str(tpl.id),
            "template_name": tpl.template_name,
            "provider_template_id": tpl.provider_template_id,
            "category": tpl.category,
            "approval_status": tpl.approval_status,
            "owner_scope": tpl.owner_scope,
        },
    )


@router.get("/admin/usage/overview")
async def get_admin_usage_overview(
    billing_period: Optional[str] = Query(default=None),
    current_user: User = Depends(require_super_admin),
):
    """(Super Admin only) Platform-wide salon-by-salon WhatsApp usage and cost breakdown."""
    overview = await whatsapp_service.get_admin_usage_overview(billing_period=billing_period)
    return success_response("Admin WhatsApp usage overview retrieved", data=overview)


@router.get("/admin/unassigned-messages")
async def list_unassigned_incoming_messages(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(require_super_admin),
):
    """(Super Admin only) Lists incoming shared-number replies quarantined as UNASSIGNED."""
    query = {"direction": "INBOUND", "routing_status": "UNASSIGNED", "is_deleted": False}
    total = await WhatsAppMessageLog.find(query).count()
    skip = (page - 1) * limit
    logs = await WhatsAppMessageLog.find(query).sort("-created_at").skip(skip).limit(limit).to_list()

    items = [
        {
            "id": str(l.id),
            "from_phone": l.phone_number,
            "sender_phone_number_id": l.sender_phone_number_id,
            "wamid": l.wamid,
            "routing_reason": l.routing_reason,
            "message_payload": l.message_payload,
            "created_at": _safe_iso(l.created_at),
        }
        for l in logs
    ]
    pages = max(1, (total + limit - 1) // limit) if total > 0 else 1
    return success_response(
        "Unassigned WhatsApp incoming messages retrieved",
        data={"items": items, "total": total, "page": page, "limit": limit, "pages": pages},
    )


@router.post("/admin/unassigned-messages/{message_id}/assign")
async def assign_unassigned_incoming_message(
    message_id: str,
    payload: AdminAssignIncomingMessagePayload,
    current_user: User = Depends(require_super_admin),
):
    """(Super Admin only) Manually assigns an UNASSIGNED shared-number incoming reply to a salon."""
    try:
        log = await whatsapp_service.assign_unassigned_incoming_message(
            message_id=message_id,
            target_salon_id=payload.salon_id,
            customer_id=payload.customer_id,
        )
        return success_response(
            "Incoming message assigned to salon",
            data={
                "id": str(log.id),
                "salon_id": log.salon_id,
                "customer_id": log.customer_id,
                "routing_status": log.routing_status,
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# ==============================================================================
# Public Provider Webhook Endpoints (Fast2SMS + Meta)
# ==============================================================================

@router.get("/webhook")
async def verify_whatsapp_webhook(
    hub_mode: Optional[str] = Query(default=None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
):
    """Webhook verification handshake endpoint."""
    expected_token = settings.WHATSAPP_WEBHOOK_VERIFY_TOKEN or "mychair_whatsapp_verify"
    if hub_mode == "subscribe" and hub_verify_token == expected_token:
        return int(hub_challenge or 0)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Webhook verification failed")


@router.post("/webhook")
async def receive_whatsapp_webhook(request: Request):
    """Receive Fast2SMS / Meta message status callbacks & incoming customer replies."""
    body = await request.body()
    headers = dict(request.headers)

    is_valid, prov_detected = await whatsapp_service.verify_incoming_webhook(headers, body)
    if not is_valid:
        if getattr(WhatsAppWebhookEvent, "_document_settings", None) is not None:
            try:
                ev = WhatsAppWebhookEvent(
                    provider=prov_detected,
                    event_key=hashlib.sha256(body or b"invalid").hexdigest(),
                    event_type="unknown",
                    signature_valid=False,
                    processing_status="FAILED",
                    error_message="Invalid webhook signature/secret",
                    raw_payload={"raw_len": len(body)},
                    processed_at=now_utc(),
                )
                await ev.insert()
            except Exception:
                pass
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid webhook signature")

    try:
        payload: Dict[str, Any] = await request.json()
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed JSON webhook payload")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Webhook payload must be a JSON object")

    updated = await whatsapp_service.process_webhook_payload(payload, provider_hint=prov_detected, headers=headers)
    logger.info("WhatsApp webhook processed provider=%s updated_count=%s", prov_detected, updated)
    return {"success": True, "updated": updated}


def _verify_signature(body: bytes, signature: str) -> bool:
    if not signature.startswith("sha256="):
        return False
    expected = hmac.new(
        settings.WHATSAPP_APP_SECRET.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(f"sha256={expected}", signature)
