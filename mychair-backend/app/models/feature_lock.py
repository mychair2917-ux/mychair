"""Per-user Custom Feature Lock configuration model."""

from datetime import datetime
from typing import List, Optional

from pymongo import IndexModel
from pydantic import Field

from app.models.base import BaseTenantDocument


class FeatureLockConfig(BaseTenantDocument):
    """
    Stores independent per-user 4-digit PIN hash and locked feature selection
    for Salon Owner and Manager roles.

    Never store plaintext PINs or expose pin_hash in API responses or logs.
    """

    user_id: str = Field(...)
    role: str = Field(...)
    pin_hash: Optional[str] = Field(default=None)
    pin_updated_at: Optional[datetime] = Field(default=None)
    pin_version: int = Field(default=1)
    token_version: int = Field(default=1)
    is_enabled: bool = Field(default=False)
    locked_features: List[str] = Field(default_factory=list)

    # Brute-force protection state (mirrored alongside Redis counters)
    failed_attempts: int = Field(default=0)
    failed_window_start: Optional[datetime] = Field(default=None)
    locked_until: Optional[datetime] = Field(default=None)

    class Settings:
        name = "feature_locks"
        indexes = [
            IndexModel([("user_id", 1)], unique=True, name="uq_feature_locks_user_id"),
            [("tenant_id", 1), ("user_id", 1)],
            [("tenant_id", 1), ("role", 1)],
            "is_deleted",
        ]
