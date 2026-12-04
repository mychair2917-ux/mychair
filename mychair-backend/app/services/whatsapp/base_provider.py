from abc import ABC, abstractmethod
from typing import Any, Dict, Optional


class WhatsAppProvider(ABC):
    """
    Abstract WhatsApp Provider Interface.
    Decouples business logic from specific WhatsApp API providers
    (e.g. Fast2SMS WhatsApp Business API, Meta Cloud API).
    """

    provider_name: str = "base"

    @abstractmethod
    async def send_template_message(
        self,
        phone_number_id: str,
        access_token: str,
        to_phone: str,
        template_name: str,
        language_code: Optional[str] = None,
        components: Optional[list] = None,
        document_header: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Send a WhatsApp template message."""
        pass

    @abstractmethod
    async def send_text_message(
        self,
        phone_number_id: str,
        access_token: str,
        to_phone: str,
        message_body: str,
    ) -> Dict[str, Any]:
        """Send a free-form WhatsApp text message (within 24h customer window)."""
        pass

    @abstractmethod
    def parse_webhook_payload(self, payload: Dict[str, Any]) -> list:
        """Parse incoming webhook event payload into standard status/message items."""
        pass

    @abstractmethod
    def format_human_error(self, status_code: int, response_body: Dict[str, Any]) -> str:
        """Translate provider raw API error responses into clean human-readable text."""
        pass

    async def fetch_numbers(
        self,
        api_key: str,
        phone_number_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Optional provider sync for registered WhatsApp numbers."""
        return {"success": False, "numbers": [], "error_message": "Not supported by provider"}

    async def fetch_templates(
        self,
        api_key: str,
        phone_number_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Optional provider sync for approved WhatsApp templates."""
        return {"success": False, "templates": [], "error_message": "Not supported by provider"}

    async def get_wallet_balance(self, api_key: str) -> Dict[str, Any]:
        """Optional provider wallet balance lookup."""
        return {"success": False, "balance": None, "error_message": "Not supported by provider"}

    def verify_webhook(self, headers: Dict[str, str], body: bytes, secret: Optional[str]) -> bool:
        """Verify incoming webhook authenticity."""
        return True

    def classify_error(self, status_code: int, response_body: Dict[str, Any]) -> Dict[str, Any]:
        """Classify provider error into category, code, retryability, and human message."""
        retryable = status_code in (408, 429, 500, 502, 503, 504)
        category = "RATE_LIMITED" if status_code == 429 else ("TIMEOUT" if status_code in (408, 503, 504) else "PROVIDER_ERROR")
        return {
            "category": category,
            "code": str(status_code),
            "retryable": retryable,
            "human_message": self.format_human_error(status_code, response_body),
        }
