import hmac
import inspect
import logging
import re
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings
from app.services.whatsapp.base_provider import WhatsAppProvider
from app.services.whatsapp.meta_provider import MetaCloudApiProvider, mask_phone_number

logger = logging.getLogger("whatsapp.fast2sms")


async def _safe_json(response: Any) -> Dict[str, Any]:
    try:
        body = response.json()
        if inspect.isawaitable(body):
            body = await body
        return body if isinstance(body, dict) else {"data": body}
    except (ValueError, TypeError):
        return {"raw": getattr(response, "text", "")}


def _to_fast2sms_number(phone: str) -> str:
    """
    Normalizes destination number for Fast2SMS.
    Fast2SMS accepts 10-digit Indian mobile numbers or international E.164 digits without '+'.
    """
    digits = re.sub(r"\D+", "", str(phone or ""))
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    return digits


def _extract_pipe_variables(
    variables_values: Optional[Any] = None,
    template_variables: Optional[Dict[str, Any]] = None,
    components: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Builds pipe-separated variable string (`a|b|c`) for Fast2SMS `/dev/whatsapp`."""
    if isinstance(variables_values, str) and variables_values.strip():
        return variables_values.strip()
    if isinstance(variables_values, (list, tuple)):
        return "|".join(str(v if v is not None else "").strip() for v in variables_values)

    if components:
        extracted: List[str] = []
        for comp in components:
            if not isinstance(comp, dict):
                continue
            if comp.get("type") == "body":
                for param in comp.get("parameters", []) or []:
                    if isinstance(param, dict) and "text" in param:
                        extracted.append(str(param.get("text") or "").strip())
        if extracted:
            return "|".join(extracted)

    if isinstance(template_variables, dict) and template_variables:
        # Sort numeric keys ("1", "2", ...) numerically; preserve insertion order otherwise
        keys = list(template_variables.keys())
        if all(str(k).isdigit() for k in keys):
            keys.sort(key=lambda k: int(str(k)))
        return "|".join(str(template_variables[k] if template_variables[k] is not None else "").strip() for k in keys)

    return ""


class Fast2SMSProvider(WhatsAppProvider):
    """
    Fast2SMS WhatsApp Business API Provider.

    Implements Fast2SMS's documented REST endpoints:
      - POST {base_url}/whatsapp              (Send approved template message)
      - POST {base_url}/whatsapp-session      (Send 24h session reply message)
      - GET  {base_url}/dlt_manager/whatsapp  (Fetch registered WABA numbers & approved templates)
      - POST {base_url}/wallet                (Check Fast2SMS wallet balance)
    And verifies Fast2SMS `webhook_secret_key` header + parses documented webhook events.
    """

    provider_name: str = "fast2sms"

    def __init__(self, base_url: Optional[str] = None):
        self.base_url = (base_url or settings.FAST2SMS_BASE_URL or "https://www.fast2sms.com/dev").rstrip("/")
        self._meta_fallback_parser = MetaCloudApiProvider()

    @staticmethod
    def _headers(api_key: str) -> Dict[str, str]:
        return {
            "Authorization": api_key,
            "Content-Type": "application/json",
            "accept": "application/json",
        }

    def verify_webhook(self, headers: Dict[str, str], body: bytes, secret: Optional[str]) -> bool:
        """
        Verifies Fast2SMS webhook authenticity via `webhook_secret_key` header
        using constant-time string comparison.
        Fails closed in production whenever the webhook secret is missing.
        """
        expected = (secret or "").strip()
        if not expected:
            if settings.is_production:
                logger.error("Fast2SMS webhook rejected: FAST2SMS_WEBHOOK_SECRET is missing in production.")
                return False
            return True
        lower_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        received = (lower_headers.get("webhook_secret_key") or "").strip()
        if not received:
            return False
        return hmac.compare_digest(received, expected)

    def classify_error(self, status_code: int, response_body: Dict[str, Any]) -> Dict[str, Any]:
        """Classifies Fast2SMS error responses accurately for failure handling & controlled retries."""
        body_text = ""
        error_code = None
        if isinstance(response_body, dict):
            msg = response_body.get("message")
            if isinstance(msg, list):
                body_text = " ".join(str(x) for x in msg)
            elif msg:
                body_text = str(msg)
            elif response_body.get("error"):
                body_text = str(response_body.get("error"))
            else:
                body_text = str(response_body)
            error_code = response_body.get("status_code") or response_body.get("code")

        lower = body_text.lower()
        if status_code in (401, 403) or "invalid api key" in lower or "unauthorized" in lower:
            return {
                "category": "AUTH_ERROR",
                "code": str(error_code or status_code),
                "retryable": False,
                "human_message": "Fast2SMS API authentication failed. Please verify provider API key.",
            }
        if "wallet" in lower or "balance" in lower or "insufficient" in lower or "credit" in lower:
            return {
                "category": "INSUFFICIENT_BALANCE",
                "code": str(error_code or "INSUFFICIENT_BALANCE"),
                "retryable": False,
                "human_message": "Fast2SMS wallet balance is insufficient to send WhatsApp messages.",
            }
        if "message_id" in lower or "template" in lower or "not approved" in lower:
            return {
                "category": "UNAPPROVED_TEMPLATE",
                "code": str(error_code or "UNAPPROVED_TEMPLATE"),
                "retryable": False,
                "human_message": "WhatsApp template is invalid, missing, or not approved on Fast2SMS.",
            }
        if "phone_number_id" in lower or "not connected" in lower or "disconnected" in lower or "sender" in lower:
            return {
                "category": "DISCONNECTED_NUMBER",
                "code": str(error_code or "DISCONNECTED_NUMBER"),
                "retryable": False,
                "human_message": "WhatsApp sender phone number is disconnected or invalid in Fast2SMS.",
            }
        if "number" in lower and ("invalid" in lower or "missing" in lower or "not valid" in lower):
            return {
                "category": "INVALID_PHONE",
                "code": str(error_code or "INVALID_PHONE"),
                "retryable": False,
                "human_message": "Recipient mobile number is invalid for WhatsApp delivery.",
            }
        if status_code == 429 or "rate limit" in lower or "too many" in lower:
            return {
                "category": "RATE_LIMITED",
                "code": str(error_code or 429),
                "retryable": True,
                "human_message": "Fast2SMS rate limit exceeded. Message queued for retry.",
            }
        if status_code in (408, 500, 502, 503, 504) or "timeout" in lower or "network error" in lower:
            return {
                "category": "TIMEOUT" if status_code in (408, 503, 504) or "timeout" in lower else "PROVIDER_ERROR",
                "code": str(error_code or status_code),
                "retryable": True,
                "human_message": "Temporary Fast2SMS service timeout or error. Eligible for controlled retry.",
            }

        return {
            "category": "PROVIDER_ERROR",
            "code": str(error_code or status_code),
            "retryable": False,
            "human_message": self.format_human_error(status_code, response_body),
        }

    def format_human_error(self, status_code: int, response_body: Dict[str, Any]) -> str:
        if not isinstance(response_body, dict):
            return f"Fast2SMS WhatsApp error (HTTP {status_code})."
        msg = response_body.get("message")
        if isinstance(msg, list) and msg:
            return f"Fast2SMS WhatsApp error: {'; '.join(str(m) for m in msg)}"
        if isinstance(msg, str) and msg.strip():
            return f"Fast2SMS WhatsApp error: {msg.strip()}"
        err = response_body.get("error")
        if isinstance(err, str) and err.strip():
            return f"Fast2SMS WhatsApp error: {err.strip()}"
        return f"Fast2SMS WhatsApp service error (HTTP {status_code})."

    async def send_template_message(
        self,
        phone_number_id: str,
        access_token: str,
        to_phone: str,
        template_name: str,
        language_code: Optional[str] = None,
        components: Optional[list] = None,
        document_header: Optional[Dict[str, Any]] = None,
        provider_template_id: Optional[str] = None,
        template_variables: Optional[Dict[str, Any]] = None,
        variables_values: Optional[Any] = None,
        udf1: Optional[str] = None,
        udf2: Optional[str] = None,
        udf3: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Sends a pre-approved WhatsApp template message via Fast2SMS `/dev/whatsapp`."""
        url = f"{self.base_url}/whatsapp"
        target_number = _to_fast2sms_number(to_phone)
        effective_message_id = str(provider_template_id or template_name or "").strip()

        pipe_vars = _extract_pipe_variables(
            variables_values=variables_values,
            template_variables=template_variables,
            components=components,
        )

        media_url = None
        document_filename = None
        if isinstance(document_header, dict):
            media_url = document_header.get("link") or document_header.get("url")
            document_filename = document_header.get("filename")
        elif components:
            for comp in components:
                if isinstance(comp, dict) and comp.get("type") == "header":
                    for param in comp.get("parameters", []) or []:
                        if isinstance(param, dict) and param.get("type") == "document":
                            doc = param.get("document") or {}
                            media_url = doc.get("link")
                            document_filename = doc.get("filename")

        payload: Dict[str, Any] = {
            "message_id": effective_message_id,
            "numbers": target_number,
            "phone_number_id": str(phone_number_id),
        }
        if pipe_vars:
            payload["variables_values"] = pipe_vars
        if media_url:
            payload["media_url"] = media_url
        if document_filename:
            payload["document_filename"] = document_filename
        if udf1:
            payload["udf1"] = str(udf1)[:100]
        if udf2:
            payload["udf2"] = str(udf2)[:100]
        if udf3:
            payload["udf3"] = str(udf3)[:100]

        logger.info(
            "[Fast2SMS] Outbound template send to=%s template_id=%s phone_number_id=%s",
            mask_phone_number(to_phone),
            effective_message_id,
            phone_number_id,
        )

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                response = await client.post(url, json=payload, headers=self._headers(access_token))
        except httpx.TimeoutException as exc:
            logger.warning("Fast2SMS timeout sending to %s: %s", mask_phone_number(to_phone), exc)
            return {
                "success": False,
                "status_code": 504,
                "wamid": None,
                "provider_message_id": None,
                "provider_request_id": None,
                "error_category": "TIMEOUT",
                "error_code": "TIMEOUT",
                "retryable": True,
                "error_message": "Timeout connecting to Fast2SMS WhatsApp API.",
                "response_body": {"error": str(exc)},
            }
        except httpx.HTTPError as exc:
            logger.exception("Fast2SMS HTTP error sending to %s: %s", mask_phone_number(to_phone), exc)
            return {
                "success": False,
                "status_code": 503,
                "wamid": None,
                "provider_message_id": None,
                "provider_request_id": None,
                "error_category": "PROVIDER_ERROR",
                "error_code": "HTTP_ERROR",
                "retryable": True,
                "error_message": "Network error connecting to Fast2SMS WhatsApp API.",
                "response_body": {"error": str(exc)},
            }

        body = await _safe_json(response)
        status_code = response.status_code

        # Fast2SMS returns {"status": true, "request_id": "..."} or {"return": false, "message": "..."}
        explicit_false = body.get("return") is False or body.get("status") is False
        explicit_true = body.get("return") is True or body.get("status") is True

        if 200 <= status_code < 300 and not explicit_false and (explicit_true or "request_id" in body or "message_id" in body):
            req_id = body.get("request_id")
            wamid = body.get("wamid") or body.get("message_id")
            provider_msg_id = str(wamid or req_id or "") or None
            return {
                "success": True,
                "status_code": status_code,
                "wamid": wamid,
                "provider_message_id": provider_msg_id,
                "provider_request_id": str(req_id) if req_id else None,
                "error_category": None,
                "error_code": None,
                "retryable": False,
                "error_message": None,
                "response_body": body,
            }

        classified = self.classify_error(status_code if not explicit_false else max(status_code, 400), body)
        logger.error("[Fast2SMS] Error HTTP %s (%s): %s", status_code, classified["category"], classified["human_message"])
        return {
            "success": False,
            "status_code": status_code,
            "wamid": None,
            "provider_message_id": None,
            "provider_request_id": body.get("request_id"),
            "error_category": classified["category"],
            "error_code": classified["code"],
            "retryable": classified["retryable"],
            "error_message": classified["human_message"],
            "response_body": body,
        }

    async def send_text_message(
        self,
        phone_number_id: str,
        access_token: str,
        to_phone: str,
        message_body: str,
        udf1: Optional[str] = None,
        udf2: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Sends a 24h session reply via Fast2SMS `/dev/whatsapp-session`."""
        url = f"{self.base_url}/whatsapp-session"
        params = {
            "phone_number_id": str(phone_number_id),
            "to": re.sub(r"\D+", "", str(to_phone or "")),
        }
        payload: Dict[str, Any] = {
            "type": "text",
            "text": {"text": message_body},
        }
        if udf1:
            payload["udf1"] = str(udf1)[:100]
        if udf2:
            payload["udf2"] = str(udf2)[:100]

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                response = await client.post(url, params=params, json=payload, headers=self._headers(access_token))
        except httpx.HTTPError as exc:
            return {
                "success": False,
                "status_code": 503,
                "wamid": None,
                "provider_message_id": None,
                "provider_request_id": None,
                "error_category": "TIMEOUT",
                "error_code": "TIMEOUT",
                "retryable": True,
                "error_message": "Network error connecting to Fast2SMS session API.",
                "response_body": {"error": str(exc)},
            }

        body = await _safe_json(response)
        status_code = response.status_code
        explicit_false = body.get("return") is False or body.get("status") is False

        if 200 <= status_code < 300 and not explicit_false:
            req_id = body.get("request_id")
            wamid = body.get("wamid") or body.get("message_id")
            return {
                "success": True,
                "status_code": status_code,
                "wamid": wamid,
                "provider_message_id": str(wamid or req_id or "") or None,
                "provider_request_id": str(req_id) if req_id else None,
                "error_category": None,
                "error_code": None,
                "retryable": False,
                "error_message": None,
                "response_body": body,
            }

        classified = self.classify_error(status_code if not explicit_false else max(status_code, 400), body)
        return {
            "success": False,
            "status_code": status_code,
            "wamid": None,
            "provider_message_id": None,
            "provider_request_id": body.get("request_id"),
            "error_category": classified["category"],
            "error_code": classified["code"],
            "retryable": classified["retryable"],
            "error_message": classified["human_message"],
            "response_body": body,
        }

    async def fetch_numbers(
        self,
        api_key: str,
        phone_number_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetches registered WABA numbers via Fast2SMS `GET /dev/dlt_manager/whatsapp?type=number`."""
        url = f"{self.base_url}/dlt_manager/whatsapp"
        params: Dict[str, str] = {"type": "number"}
        if phone_number_id:
            params["phone_number_id"] = str(phone_number_id)

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                response = await client.get(url, params=params, headers={"Authorization": api_key})
        except httpx.HTTPError as exc:
            return {"success": False, "numbers": [], "error_message": f"Fast2SMS network error: {exc}"}

        body = await _safe_json(response)
        if response.status_code >= 400 or body.get("return") is False or body.get("success") is False:
            return {
                "success": False,
                "numbers": [],
                "error_message": self.format_human_error(response.status_code, body),
                "response_body": body,
            }

        raw_list = body.get("data") or []
        if not isinstance(raw_list, list):
            raw_list = []

        numbers = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            numbers.append({
                "waba_id": str(item.get("waba_id") or "") or None,
                "phone_number_id": str(item.get("phone_number_id") or "") or None,
                "phone_number": str(item.get("number") or item.get("phone_number") or "") or None,
                "verified_name": item.get("verified_name") or item.get("display_name"),
                "name_status": item.get("name_status"),
                "quality_rating": item.get("quality_rating"),
                "messaging_limit": item.get("messaging_limit"),
                "platform_type": item.get("platform_type"),
                "connection_status": item.get("connection_status"),
                "fast2sms_sender_id": str(item.get("sender_id") or item.get("id") or "") or None,
                "raw": item,
            })

        return {"success": True, "numbers": numbers, "response_body": body}

    async def fetch_templates(
        self,
        api_key: str,
        phone_number_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetches approved/pending WhatsApp templates via Fast2SMS `GET /dev/dlt_manager/whatsapp?type=template`."""
        url = f"{self.base_url}/dlt_manager/whatsapp"
        params: Dict[str, str] = {"type": "template"}
        if phone_number_id:
            params["phone_number_id"] = str(phone_number_id)

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                response = await client.get(url, params=params, headers={"Authorization": api_key})
        except httpx.HTTPError as exc:
            return {"success": False, "templates": [], "error_message": f"Fast2SMS network error: {exc}"}

        body = await _safe_json(response)
        if response.status_code >= 400 or body.get("return") is False or body.get("success") is False:
            return {
                "success": False,
                "templates": [],
                "error_message": self.format_human_error(response.status_code, body),
                "response_body": body,
            }

        raw_data = body.get("data") or []
        if not isinstance(raw_data, list):
            raw_data = []

        templates: List[Dict[str, Any]] = []
        for entry in raw_data:
            if not isinstance(entry, dict):
                continue
            nested_templates = entry.get("templates")
            if isinstance(nested_templates, list):
                parent_waba = str(entry.get("waba_id") or "") or None
                parent_phone_id = str(entry.get("phone_number_id") or "") or None
                for tpl in nested_templates:
                    if isinstance(tpl, dict):
                        templates.append(self._normalize_template_item(tpl, parent_waba, parent_phone_id))
            elif "template_name" in entry or "message_id" in entry or "name" in entry:
                templates.append(self._normalize_template_item(entry))

        return {"success": True, "templates": templates, "response_body": body}

    @staticmethod
    def _normalize_template_item(
        tpl: Dict[str, Any],
        parent_waba_id: Optional[str] = None,
        parent_phone_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        raw_status = str(tpl.get("status") or "PENDING").strip().upper()
        if raw_status == "APPROVED":
            approval_status = "APPROVED"
        elif raw_status in ("REJECTED", "DECLINED"):
            approval_status = "REJECTED"
        elif raw_status in ("PAUSED", "DISABLED"):
            approval_status = raw_status
        else:
            approval_status = "PENDING"

        components = tpl.get("components") or []
        body_text = None
        header_type = "NONE"
        if isinstance(components, list):
            for comp in components:
                if not isinstance(comp, dict):
                    continue
                ctype = str(comp.get("type") or "").upper()
                if ctype == "BODY":
                    body_text = comp.get("text")
                elif ctype == "HEADER":
                    header_type = str(comp.get("format") or "TEXT").upper()

        return {
            "provider_template_id": str(tpl.get("message_id") or "") or None,
            "meta_template_id": str(tpl.get("template_id") or "") or None,
            "template_name": str(tpl.get("template_name") or tpl.get("name") or "").strip(),
            "waba_id": str(tpl.get("waba_id") or parent_waba_id or "") or None,
            "phone_number_id": str(tpl.get("phone_number_id") or parent_phone_id or "") or None,
            "sender_number": str(tpl.get("sender_number") or "") or None,
            "category": str(tpl.get("category") or "UTILITY").strip().upper(),
            "approval_status": approval_status,
            "language": str(tpl.get("language") or "en").strip(),
            "var_count": int(tpl.get("var_count") or 0),
            "header_type": header_type,
            "body_text": body_text,
            "components": components if isinstance(components, list) else [],
            "raw": tpl,
        }

    async def get_wallet_balance(self, api_key: str) -> Dict[str, Any]:
        """Queries Fast2SMS wallet balance via `POST /dev/wallet`."""
        url = f"{self.base_url}/wallet"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(url, headers={"authorization": api_key})
        except httpx.HTTPError as exc:
            return {"success": False, "balance": None, "error_message": f"Fast2SMS wallet network error: {exc}"}

        body = await _safe_json(response)
        if response.status_code >= 400 or body.get("return") is False:
            return {
                "success": False,
                "balance": None,
                "error_message": self.format_human_error(response.status_code, body),
                "response_body": body,
            }

        raw_bal = body.get("wallet") if "wallet" in body else body.get("balance")
        try:
            balance = float(raw_bal) if raw_bal is not None else None
        except (TypeError, ValueError):
            balance = None

        return {"success": True, "balance": balance, "response_body": body}

    def parse_webhook_payload(self, payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Parses Fast2SMS documented WhatsApp webhook payloads (`status_update`, `incoming_message`),
        as well as Meta-wrapped `entry[].changes[]` payloads if forwarded.
        """
        if not isinstance(payload, dict):
            return []

        # Support Meta Graph API format if forwarded verbatim
        if isinstance(payload.get("entry"), list):
            items = self._meta_fallback_parser.parse_webhook_payload(payload)
            # Enrich Meta items with phone_number_id and reply context if present
            enriched: List[Dict[str, Any]] = []
            idx = 0
            for entry in payload.get("entry", []):
                for change in entry.get("changes", []):
                    value = change.get("value", {})
                    meta_phone_id = str((value.get("metadata") or {}).get("phone_number_id") or "") or None
                    meta_display_phone = (value.get("metadata") or {}).get("display_phone_number")
                    for st in value.get("statuses", []):
                        item = dict(items[idx]) if idx < len(items) else {"event_type": "status", "raw": st}
                        item["phone_number_id"] = meta_phone_id
                        item["sender_number"] = meta_display_phone
                        item["provider_message_id"] = st.get("id")
                        enriched.append(item)
                        idx += 1
                    for msg in value.get("messages", []):
                        item = dict(items[idx]) if idx < len(items) else {"event_type": "incoming_message", "raw": msg}
                        item["phone_number_id"] = meta_phone_id
                        item["receiver_number"] = meta_display_phone
                        item["provider_message_id"] = msg.get("id")
                        item["reply_to_message_id"] = (msg.get("context") or {}).get("id")
                        enriched.append(item)
                        idx += 1
            return enriched if enriched else items

        webhook_type = str(payload.get("webhook_type") or payload.get("type") or "").strip().lower()
        event_val = str(payload.get("event") or payload.get("status") or "").strip().lower()
        known_statuses = {"sent", "delivered", "read", "failed", "refunded"}

        # 1. Incoming customer message (supports both `webhook_type='incoming_message'` and `event='received'`)
        is_incoming = (
            webhook_type in ("incoming_message", "incoming", "received")
            or (event_val == "received" and bool(payload.get("from") or payload.get("body") or payload.get("text")))
            or (bool(payload.get("from")) and event_val not in known_statuses)
        )
        if is_incoming:
            msg_type = str(payload.get("message_type") or payload.get("type") or "text").lower()
            text_val = payload.get("body")
            if text_val is None and isinstance(payload.get("text"), dict):
                text_val = payload["text"].get("body") or payload["text"].get("text")
            elif text_val is None and isinstance(payload.get("text"), str):
                text_val = payload.get("text")

            context_obj = payload.get("context") if isinstance(payload.get("context"), dict) else {}
            reply_to = (
                payload.get("reply_to_message_id")
                or payload.get("context_id")
                or context_obj.get("id")
                or context_obj.get("message_id")
            )
            wamid = payload.get("message_id") or payload.get("wamid") or payload.get("id")
            recv_phone_id = (
                payload.get("phone_number_id")
                or payload.get("recipient_phone_number_id")
                or ""
            )

            return [
                {
                    "event_type": "incoming_message",
                    "webhook_type": webhook_type or "incoming_message",
                    "wamid": str(wamid) if wamid else None,
                    "provider_message_id": str(wamid) if wamid else None,
                    "provider_request_id": str(payload.get("request_id")) if payload.get("request_id") else None,
                    "from_phone": str(payload.get("from") or "") or None,
                    "phone_number_id": str(recv_phone_id).strip() or None,
                    "receiver_number": str(payload.get("to") or payload.get("receiver") or "") or None,
                    "timestamp": payload.get("timestamp"),
                    "type": msg_type,
                    "text": text_val,
                    "reply_to_message_id": str(reply_to) if reply_to else None,
                    "udf1": payload.get("udf1"),
                    "udf2": payload.get("udf2"),
                    "udf3": payload.get("udf3"),
                    "raw": payload,
                }
            ]

        # 2. Outbound status update (strictly known statuses or explicit status webhook_type)
        if (webhook_type in ("status_update", "status", "delivery_report") and event_val in known_statuses) or (
            event_val in known_statuses
        ):
            wamid = payload.get("message_id") or payload.get("wamid")
            req_id = payload.get("request_id")
            raw_cost = payload.get("actual_cost")
            if raw_cost is None:
                raw_cost = payload.get("cost")
            if raw_cost is None:
                raw_cost = payload.get("price")
            if raw_cost is None:
                raw_cost = payload.get("charges")
            actual_cost = None
            if raw_cost is not None:
                try:
                    actual_cost = float(raw_cost)
                except (TypeError, ValueError):
                    actual_cost = None

            refund_confirmed = bool(
                event_val == "refunded"
                or payload.get("refunded") is True
                or str(payload.get("refund_status") or "").strip().lower() in {"refunded", "completed", "credited"}
            )

            errors = payload.get("errors")
            if not errors and (payload.get("error_message") or payload.get("reason") or payload.get("error_code")):
                errors = [
                    {
                        "code": payload.get("error_code"),
                        "message": payload.get("error_message") or payload.get("reason"),
                    }
                ]

            st_phone_id = payload.get("phone_number_id") or payload.get("recipient_phone_number_id") or ""
            return [
                {
                    "event_type": "status",
                    "webhook_type": webhook_type or "status_update",
                    "wamid": str(wamid) if wamid else None,
                    "provider_message_id": str(wamid or req_id or "") or None,
                    "provider_request_id": str(req_id) if req_id else None,
                    "status": event_val,
                    "recipient_id": str(payload.get("recipient") or payload.get("to") or payload.get("mobile") or "") or None,
                    "phone_number_id": str(st_phone_id).strip() or None,
                    "timestamp": payload.get("timestamp"),
                    "actual_cost": actual_cost,
                    "refund_confirmed": refund_confirmed,
                    "errors": errors,
                    "udf1": payload.get("udf1"),
                    "udf2": payload.get("udf2"),
                    "udf3": payload.get("udf3"),
                    "raw": payload,
                }
            ]

        return []
