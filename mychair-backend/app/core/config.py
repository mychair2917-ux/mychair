import hashlib
import json
import logging
from typing import Dict, List, Optional

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("config")

_DEFAULT_SECRET = "SUPER_SECRET_SECURITY_KEY_FOR_SALON_ERP_CHANGEME_IN_PRODUCTION"
_DEFAULT_REFRESH_SECRET = "SUPER_SECRET_REFRESH_SECURITY_KEY_CHANGEME_IN_PRODUCTION"

# UAT / local defaults only — production values must come from environment variables.
_UAT_CORS_ORIGINS = [
    "http://localhost:5173",
]
_UAT_FRONTEND_URL = "http://localhost:5173"
_UAT_BACKEND_PUBLIC_URL = "http://localhost:8000"
_UAT_MONGO_URI = "mongodb://localhost:27017"
_UAT_REDIS_URI = "redis://localhost:6379/0"


class Settings(BaseSettings):
    """
    Centralized configuration loaded entirely from environment variables.

    Supported environments (ENVIRONMENT or legacy ENV):
      - uat          → local infrastructure defaults when vars are unset
      - production   → all critical values required from the environment
      - development  → treated the same as uat (backward compatible)
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    PROJECT_NAME: str = "Salon ERP SaaS"
    API_V1_STR: str = "/api/v1"

    # Runtime — ENVIRONMENT is preferred; ENV remains a supported alias.
    ENV: str = Field(
        default="uat",
        validation_alias=AliasChoices("ENVIRONMENT", "ENV"),
    )
    PORT: int = Field(default=8000)

    # Security (JWT_SECRET is an alias for SECRET_KEY)
    SECRET_KEY: str = Field(
        default=_DEFAULT_SECRET,
        validation_alias=AliasChoices("JWT_SECRET", "SECRET_KEY"),
    )
    REFRESH_SECRET_KEY: str = Field(default=_DEFAULT_REFRESH_SECRET)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 1 day
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    ALGORITHM: str = "HS256"

    # Feature Lock Security
    FEATURE_LOCK_TOKEN_EXPIRE_SECONDS: int = 300  # 5 minutes short-lived unlock token
    FEATURE_LOCK_MAX_ATTEMPTS: int = 5
    FEATURE_LOCK_ATTEMPT_WINDOW_SECONDS: int = 300
    FEATURE_LOCK_LOCKOUT_SECONDS: int = 300

    # Database (MONGO_URL is the preferred name; MONGODB_URI kept for backward compatibility)
    MONGODB_URI: str = Field(
        default="",
        validation_alias=AliasChoices("MONGO_URL", "MONGODB_URI"),
    )
    MONGODB_DB_NAME: str = Field(default="Mychair")

    # Redis (REDIS_URL is the preferred name; REDIS_URI kept for backward compatibility)
    REDIS_URI: str = Field(
        default="",
        validation_alias=AliasChoices("REDIS_URL", "REDIS_URI"),
    )

    # CORS — never use wildcard when credentials are enabled
    BACKEND_CORS_ORIGINS: List[str] = Field(default_factory=list)

    # System Admin Credentials (for bootstrapping)
    SYSTEM_ADMIN_EMAIL: str = "admin@salonerp.com"
    SYSTEM_ADMIN_PASSWORD: str = "Admin@123456"

    # Email (Resend) — sender built as `{RESEND_FROM_NAME} <{RESEND_FROM_EMAIL}>`
    RESEND_API_KEY: str = Field(default="")
    FRONTEND_URL: str = Field(default="")
    RESEND_FROM_EMAIL: str = Field(default="")
    RESEND_FROM_NAME: str = Field(default="")
    # Legacy aliases (ignored by sender; kept so older env files don't crash)
    EMAIL_FROM: str = Field(default="")
    RESEND_TEST_EMAIL: str = Field(default="")

    # Invitation
    INVITATION_TOKEN_EXPIRE_HOURS: int = 72

    # Public URLs / generated assets
    BACKEND_PUBLIC_URL: str = Field(default="")
    PUBLIC_ASSET_DIR: str = Field(default="public")

    # Persistent shared object storage for uploaded avatars ("auto", "s3", or "gridfs")
    AVATAR_STORAGE_PROVIDER: str = Field(default="auto")
    AVATAR_GRIDFS_BUCKET: str = Field(default="avatars")
    S3_ENDPOINT_URL: str = Field(default="")
    S3_BUCKET: str = Field(default="")
    S3_REGION: str = Field(default="auto")
    S3_ACCESS_KEY_ID: str = Field(default="")
    S3_SECRET_ACCESS_KEY: str = Field(default="")
    S3_KEY_PREFIX: str = Field(default="avatars")
    S3_PUBLIC_BASE_URL: str = Field(default="")

    # WhatsApp Cloud API & Meta Embedded Signup
    WHATSAPP_API_VERSION: str = Field(default="v20.0")
    WHATSAPP_PHONE_NUMBER_ID: str = Field(default="")
    WHATSAPP_BUSINESS_ACCOUNT_ID: str = Field(default="")
    WHATSAPP_TOKEN: str = Field(default="")
    WHATSAPP_ACCESS_TOKEN: str = Field(default="")
    WHATSAPP_TEST_RECIPIENT_PHONE: str = Field(default="")
    WHATSAPP_APPOINTMENT_TEMPLATE: str = Field(
        default="hello_world",
        description="Meta-approved template for outbound appointment notifications",
    )
    WHATSAPP_TEMPLATE_MODE: str = Field(
        default="test",
        description="WhatsApp template mode (e.g. test or production)",
    )
    WHATSAPP_WEBHOOK_VERIFY_TOKEN: str = Field(default="mychair_whatsapp_verify")
    WHATSAPP_APP_SECRET: str = Field(
        default="",
        validation_alias=AliasChoices("META_APP_SECRET", "WHATSAPP_APP_SECRET"),
    )
    META_APP_ID: str = Field(
        default="",
        validation_alias=AliasChoices("META_APP_ID", "WHATSAPP_APP_ID"),
    )
    META_EMBEDDED_SIGNUP_CONFIG_ID: str = Field(
        default="",
        validation_alias=AliasChoices("META_EMBEDDED_SIGNUP_CONFIG_ID", "WHATSAPP_CONFIG_ID", "WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID"),
    )
    META_OAUTH_REDIRECT_URI: str = Field(
        default="https://mychair.co.in/admin/settings",
        validation_alias=AliasChoices("META_OAUTH_REDIRECT_URI", "META_REDIRECT_URI", "FACEBOOK_REDIRECT_URI", "OAUTH_REDIRECT_URI"),
    )
    WHATSAPP_REVIEW_URL: str = Field(default="")
    WHATSAPP_SENDER_MODE: str = Field(
        default="platform",
        description="WhatsApp sender mode: 'platform' (central MyChair number), 'hybrid', or 'salon'",
    )
    WHATSAPP_BILLING_TEMPLATE: str = Field(
        default="hello_world",
        description="Meta-approved template for outbound billing receipts (text-only)",
    )
    WHATSAPP_BILLING_PDF_TEMPLATE: str = Field(
        default="service_completion_thank_you_with_bill",
        description="Meta-approved template for outbound billing receipts with invoice PDF document header",
    )
    WHATSAPP_TEMPLATE_LANGUAGE: str = Field(
        default="en",
        description="Language code for Meta-approved templates (e.g. en or en_US)",
    )

    # Fast2SMS WhatsApp Business API (central multi-salon provider)
    WHATSAPP_PROVIDER: str = Field(
        default="auto",
        description="WhatsApp provider selector: 'auto', 'fast2sms', or 'meta'",
    )
    FAST2SMS_API_KEY: str = Field(default="")
    FAST2SMS_BASE_URL: str = Field(default="https://www.fast2sms.com/dev")
    FAST2SMS_WEBHOOK_SECRET: str = Field(default="")
    WHATSAPP_CREDENTIALS_KEY: str = Field(
        default="",
        description="Dedicated encryption key for provider credentials at rest (never reuse JWT SECRET_KEY in production)",
    )
    FAST2SMS_CENTRAL_PHONE_NUMBER: str = Field(default="")
    FAST2SMS_CENTRAL_PHONE_NUMBER_ID: str = Field(default="")
    FAST2SMS_CENTRAL_WABA_ID: str = Field(default="")
    FAST2SMS_CENTRAL_SENDER_ID: str = Field(default="")
    FAST2SMS_CURRENCY: str = Field(default="INR")
    FAST2SMS_RATE_UTILITY: float = Field(default=0.12)
    FAST2SMS_RATE_MARKETING: float = Field(default=0.80)
    FAST2SMS_RATE_AUTHENTICATION: float = Field(default=0.12)
    FAST2SMS_RATE_SERVICE: float = Field(default=0.0)

    def _evaluate_secret_presence(self, env_key: str, attr_val: Optional[str]) -> str:
        import os
        raw_val = (attr_val or "").strip()
        if raw_val:
            return "SET"
        candidates = [env_key]
        if env_key == "WHATSAPP_ACCESS_TOKEN":
            candidates.append("WHATSAPP_TOKEN")
        elif env_key == "WHATSAPP_BUSINESS_ACCOUNT_ID":
            candidates.append("WABA_ID")

        for key in candidates:
            if key in os.environ:
                val = os.environ[key]
                return "SET" if val and val.strip() else "EMPTY"

        return "MISSING"

    def get_whatsapp_runtime_diagnostics(self) -> Dict[str, str]:
        """
        Returns safe runtime diagnostics dictionary for WhatsApp configuration.
        Config values are returned as string literals, sensitive values only as SET/MISSING/EMPTY.
        Secrets are NEVER returned.
        """
        token_val = self.whatsapp_bearer_token
        return {
            "WHATSAPP_SENDER_MODE": str(self.WHATSAPP_SENDER_MODE or "platform"),
            "WHATSAPP_BILLING_TEMPLATE": str(self.WHATSAPP_BILLING_TEMPLATE or ""),
            "WHATSAPP_BILLING_PDF_TEMPLATE": str(self.WHATSAPP_BILLING_PDF_TEMPLATE or ""),
            "WHATSAPP_TEMPLATE_LANGUAGE": str(self.WHATSAPP_TEMPLATE_LANGUAGE or "en"),
            "WHATSAPP_PHONE_NUMBER_ID": self._evaluate_secret_presence("WHATSAPP_PHONE_NUMBER_ID", self.WHATSAPP_PHONE_NUMBER_ID),
            "WHATSAPP_BUSINESS_ACCOUNT_ID": self._evaluate_secret_presence("WHATSAPP_BUSINESS_ACCOUNT_ID", self.WHATSAPP_BUSINESS_ACCOUNT_ID),
            "WHATSAPP_ACCESS_TOKEN": self._evaluate_secret_presence("WHATSAPP_ACCESS_TOKEN", token_val),
            "WHATSAPP_TEST_RECIPIENT_PHONE": self._evaluate_secret_presence("WHATSAPP_TEST_RECIPIENT_PHONE", self.WHATSAPP_TEST_RECIPIENT_PHONE),
        }

    def get_fast2sms_runtime_diagnostics(self) -> Dict[str, str]:
        """
        Returns safe runtime diagnostics for Fast2SMS WhatsApp configuration.
        Secrets are NEVER returned.
        """
        return {
            "WHATSAPP_PROVIDER": str(self.WHATSAPP_PROVIDER or "auto"),
            "FAST2SMS_BASE_URL": str(self.FAST2SMS_BASE_URL or "https://www.fast2sms.com/dev"),
            "FAST2SMS_API_KEY": self._evaluate_secret_presence("FAST2SMS_API_KEY", self.FAST2SMS_API_KEY),
            "FAST2SMS_WEBHOOK_SECRET": self._evaluate_secret_presence("FAST2SMS_WEBHOOK_SECRET", self.FAST2SMS_WEBHOOK_SECRET),
            "WHATSAPP_CREDENTIALS_KEY": self._evaluate_secret_presence("WHATSAPP_CREDENTIALS_KEY", self.WHATSAPP_CREDENTIALS_KEY),
            "FAST2SMS_CENTRAL_PHONE_NUMBER_ID": self._evaluate_secret_presence(
                "FAST2SMS_CENTRAL_PHONE_NUMBER_ID",
                self.FAST2SMS_CENTRAL_PHONE_NUMBER_ID or self.WHATSAPP_PHONE_NUMBER_ID,
            ),
            "FAST2SMS_CENTRAL_WABA_ID": self._evaluate_secret_presence(
                "FAST2SMS_CENTRAL_WABA_ID",
                self.FAST2SMS_CENTRAL_WABA_ID or self.WHATSAPP_BUSINESS_ACCOUNT_ID,
            ),
            "FAST2SMS_CURRENCY": str(self.FAST2SMS_CURRENCY or "INR"),
        }

    def validate_whatsapp_platform_config(self) -> List[str]:
        """
        Validates platform mode credentials safely without leaking secrets.
        Returns a list of human-readable warnings if required vars are missing.
        """
        warnings: List[str] = []
        provider = (self.WHATSAPP_PROVIDER or "auto").lower().strip()
        if provider == "fast2sms" or (provider == "auto" and bool((self.FAST2SMS_API_KEY or "").strip())):
            if not (self.FAST2SMS_API_KEY or "").strip():
                warnings.append("Fast2SMS provider is enabled but FAST2SMS_API_KEY is missing.")
            if not (self.FAST2SMS_WEBHOOK_SECRET or "").strip():
                warnings.append("Fast2SMS provider is enabled but FAST2SMS_WEBHOOK_SECRET is missing.")
            if not (self.WHATSAPP_CREDENTIALS_KEY or "").strip():
                warnings.append("WHATSAPP_CREDENTIALS_KEY is not set; using legacy SECRET_KEY fallback in non-production.")
            central_phone_id = (self.FAST2SMS_CENTRAL_PHONE_NUMBER_ID or self.WHATSAPP_PHONE_NUMBER_ID or "").strip()
            if not central_phone_id:
                warnings.append("Fast2SMS central WhatsApp number ID is missing (FAST2SMS_CENTRAL_PHONE_NUMBER_ID).")
            return warnings

        mode = (self.WHATSAPP_SENDER_MODE or "platform").lower().strip()
        if mode == "platform":
            if not self.WHATSAPP_PHONE_NUMBER_ID or not self.WHATSAPP_PHONE_NUMBER_ID.strip():
                warnings.append("WhatsApp platform sender is enabled but WHATSAPP_PHONE_NUMBER_ID is missing.")
            if not self.whatsapp_bearer_token or not self.whatsapp_bearer_token.strip():
                warnings.append("WhatsApp platform sender is enabled but WHATSAPP_ACCESS_TOKEN is missing.")
            if not self.WHATSAPP_BUSINESS_ACCOUNT_ID or not self.WHATSAPP_BUSINESS_ACCOUNT_ID.strip():
                warnings.append("WhatsApp platform sender is enabled but WHATSAPP_BUSINESS_ACCOUNT_ID is missing.")
        if self.WHATSAPP_ACCESS_TOKEN and self.WHATSAPP_TOKEN:
            warnings.append(
                "Both WHATSAPP_ACCESS_TOKEN and legacy WHATSAPP_TOKEN are configured; WHATSAPP_ACCESS_TOKEN will be used."
            )
        return warnings


    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> List[str]:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                return json.loads(stripped)
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        return value  # type: ignore[return-value]

    @staticmethod
    def _is_local_uri(uri: str) -> bool:
        lowered = uri.lower()
        return "localhost" in lowered or "127.0.0.1" in lowered

    @staticmethod
    def _normalize_environment(raw: str) -> str:
        value = (raw or "uat").strip().lower()
        if value in {"development", "dev", "local"}:
            return "uat"
        if value in {"prod", "production"}:
            return "production"
        if value == "uat":
            return "uat"
        return value

    @model_validator(mode="after")
    def apply_environment_defaults(self) -> "Settings":
        normalized = self._normalize_environment(self.ENV)
        # Keep ENV attribute aligned with the two supported environments.
        self.ENV = normalized
        is_production = normalized == "production"

        if not self.MONGODB_URI:
            if is_production:
                raise ValueError("MONGO_URL (or MONGODB_URI) is required when ENVIRONMENT=production")
            self.MONGODB_URI = _UAT_MONGO_URI

        if not self.REDIS_URI:
            if is_production:
                raise ValueError("REDIS_URL (or REDIS_URI) is required when ENVIRONMENT=production")
            self.REDIS_URI = _UAT_REDIS_URI

        if not self.BACKEND_CORS_ORIGINS:
            if is_production:
                raise ValueError("BACKEND_CORS_ORIGINS is required when ENVIRONMENT=production")
            self.BACKEND_CORS_ORIGINS = list(_UAT_CORS_ORIGINS)

        if not self.FRONTEND_URL.strip():
            if is_production:
                raise ValueError("FRONTEND_URL is required when ENVIRONMENT=production")
            self.FRONTEND_URL = _UAT_FRONTEND_URL

        if not self.BACKEND_PUBLIC_URL.strip():
            if is_production:
                logger.warning(
                    "BACKEND_PUBLIC_URL is not set in production; "
                    "generated asset links (e.g. invoice PDFs) may be broken."
                )
            else:
                self.BACKEND_PUBLIC_URL = _UAT_BACKEND_PUBLIC_URL

        if not self.META_OAUTH_REDIRECT_URI or not self.META_OAUTH_REDIRECT_URI.strip():
            self.META_OAUTH_REDIRECT_URI = "https://mychair.co.in/admin/settings"

        normalized_storage = (self.AVATAR_STORAGE_PROVIDER or "auto").strip().lower()
        if normalized_storage not in {"auto", "s3", "gridfs"}:
            raise ValueError("AVATAR_STORAGE_PROVIDER must be one of: auto, s3, gridfs")
        self.AVATAR_STORAGE_PROVIDER = normalized_storage
        if normalized_storage == "s3":
            if not (self.S3_BUCKET and self.S3_ACCESS_KEY_ID and self.S3_SECRET_ACCESS_KEY):
                raise ValueError(
                    "S3_BUCKET, S3_ACCESS_KEY_ID, and S3_SECRET_ACCESS_KEY are required when AVATAR_STORAGE_PROVIDER=s3"
                )

        if is_production:
            if self.SECRET_KEY == _DEFAULT_SECRET:
                raise ValueError("JWT_SECRET (or SECRET_KEY) must be set when ENVIRONMENT=production")
            if self.REFRESH_SECRET_KEY == _DEFAULT_REFRESH_SECRET:
                raise ValueError("REFRESH_SECRET_KEY must be set when ENVIRONMENT=production")
            if "*" in self.BACKEND_CORS_ORIGINS:
                raise ValueError("Wildcard CORS origins are not allowed when ENVIRONMENT=production")
            if self._is_local_uri(self.MONGODB_URI):
                raise ValueError("Local MongoDB URIs are not allowed when ENVIRONMENT=production")
            if self._is_local_uri(self.REDIS_URI):
                raise ValueError("Local Redis URIs are not allowed when ENVIRONMENT=production")
            if self.resolved_whatsapp_provider == "fast2sms":
                if not (self.FAST2SMS_API_KEY or "").strip():
                    raise ValueError("FAST2SMS_API_KEY is required when ENVIRONMENT=production and WHATSAPP_PROVIDER=fast2sms")
                if not (self.FAST2SMS_WEBHOOK_SECRET or "").strip():
                    raise ValueError("FAST2SMS_WEBHOOK_SECRET is required when ENVIRONMENT=production and WHATSAPP_PROVIDER=fast2sms")
                if not (self.WHATSAPP_CREDENTIALS_KEY or "").strip():
                    raise ValueError("WHATSAPP_CREDENTIALS_KEY is required when ENVIRONMENT=production and WHATSAPP_PROVIDER=fast2sms")

        return self

    @property
    def is_production(self) -> bool:
        return self._normalize_environment(self.ENV) == "production"

    @property
    def is_uat(self) -> bool:
        return self._normalize_environment(self.ENV) == "uat"

    @property
    def resend_from(self) -> str:
        """Resend `from` header: Display Name <email@domain>."""
        name = (self.RESEND_FROM_NAME or "").strip()
        email = (self.RESEND_FROM_EMAIL or "").strip()
        if name and email:
            return f"{name} <{email}>"
        return email or name

    @property
    def whatsapp_bearer_token(self) -> str:
        return self.WHATSAPP_ACCESS_TOKEN or self.WHATSAPP_TOKEN

    @property
    def resolved_whatsapp_provider(self) -> str:
        explicit = (self.WHATSAPP_PROVIDER or "auto").lower().strip()
        if explicit in {"fast2sms", "meta"}:
            return explicit
        if (self.FAST2SMS_API_KEY or "").strip():
            return "fast2sms"
        return "meta"

    @staticmethod
    def mask_uri(uri: str) -> str:
        """Redact credentials from connection strings for safe logging."""
        if "@" not in uri:
            return uri
        scheme, rest = uri.split("://", 1)
        if "@" in rest:
            _creds, host = rest.rsplit("@", 1)
            return f"{scheme}://***@{host}"
        return uri

    @staticmethod
    def secret_fingerprint(secret: str) -> str:
        """
        Non-reversible 12-char fingerprint for verifying shared secrets
        across API and worker without logging the raw value.
        """
        return hashlib.sha256(secret.encode()).hexdigest()[:12]


settings = Settings()
