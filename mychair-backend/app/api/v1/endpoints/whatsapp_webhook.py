import hashlib
import hmac
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query, Request, status

from app.core.config import settings
from app.models.whatsapp_platform import WhatsAppWebhookEvent
from app.services.whatsapp import whatsapp_service
from app.utils.timezone import now_utc

logger = logging.getLogger("whatsapp.webhook")
router = APIRouter()


@router.get("/whatsapp")
async def verify_whatsapp_webhook(
    hub_mode: Optional[str] = Query(default=None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
):
    """Webhook verification handshake."""
    if hub_mode == "subscribe" and hub_verify_token == settings.WHATSAPP_WEBHOOK_VERIFY_TOKEN:
        return int(hub_challenge or 0)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Webhook verification failed")


async def _handle_webhook_post(request: Request) -> Dict[str, Any]:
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
    logger.info("WhatsApp webhook processed provider=%s updated_logs=%s", prov_detected, updated)
    return {"success": True, "updated": updated}


@router.post("/whatsapp")
async def receive_whatsapp_webhook(request: Request):
    """Receive WhatsApp status callbacks and incoming messages (Fast2SMS / Meta)."""
    return await _handle_webhook_post(request)


@router.post("/fast2sms")
async def receive_fast2sms_webhook(request: Request):
    """Dedicated Fast2SMS WhatsApp webhook endpoint."""
    return await _handle_webhook_post(request)


def _verify_signature(body: bytes, signature: str) -> bool:
    if not signature.startswith("sha256="):
        return False
    expected = hmac.new(
        settings.WHATSAPP_APP_SECRET.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(f"sha256={expected}", signature)
