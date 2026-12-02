"""Pydantic schemas for Custom Feature Lock System."""

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

PIN_REGEX = re.compile(r"^\d{4}$")


def _validate_four_digit_pin(value: str, field_label: str = "PIN") -> str:
    if not isinstance(value, str) or not PIN_REGEX.fullmatch(value.strip()):
        raise ValueError(f"{field_label} must contain exactly 4 numeric digits")
    return value.strip()


class SetFeatureLockPinRequest(BaseModel):
    pin: str = Field(..., min_length=4, max_length=4)
    confirm_pin: str = Field(..., min_length=4, max_length=4)

    @field_validator("pin", mode="before")
    @classmethod
    def validate_pin(cls, value: str) -> str:
        return _validate_four_digit_pin(value, "PIN")

    @field_validator("confirm_pin", mode="before")
    @classmethod
    def validate_confirm_pin(cls, value: str) -> str:
        return _validate_four_digit_pin(value, "Confirm PIN")

    @model_validator(mode="after")
    def ensure_pins_match(self) -> "SetFeatureLockPinRequest":
        if self.pin != self.confirm_pin:
            raise ValueError("PIN and Confirm PIN must match")
        return self


class ChangeFeatureLockPinRequest(BaseModel):
    current_pin: str = Field(..., min_length=4, max_length=4)
    new_pin: str = Field(..., min_length=4, max_length=4)
    confirm_pin: str = Field(..., min_length=4, max_length=4)

    @field_validator("current_pin", mode="before")
    @classmethod
    def validate_current_pin(cls, value: str) -> str:
        return _validate_four_digit_pin(value, "Current PIN")

    @field_validator("new_pin", mode="before")
    @classmethod
    def validate_new_pin(cls, value: str) -> str:
        return _validate_four_digit_pin(value, "New PIN")

    @field_validator("confirm_pin", mode="before")
    @classmethod
    def validate_confirm_pin(cls, value: str) -> str:
        return _validate_four_digit_pin(value, "Confirm PIN")

    @model_validator(mode="after")
    def ensure_valid_change(self) -> "ChangeFeatureLockPinRequest":
        if self.new_pin != self.confirm_pin:
            raise ValueError("New PIN and Confirm PIN must match")
        if self.current_pin == self.new_pin:
            raise ValueError("New PIN must be different from Current PIN")
        return self


class UpdateFeatureLockSettingsRequest(BaseModel):
    is_enabled: Optional[bool] = None
    locked_features: Optional[List[str]] = None


class VerifyFeatureLockPinRequest(BaseModel):
    pin: str = Field(..., min_length=4, max_length=4)
    feature_key: str = Field(..., min_length=1, max_length=80)

    @field_validator("pin", mode="before")
    @classmethod
    def validate_pin(cls, value: str) -> str:
        return _validate_four_digit_pin(value, "PIN")

    @field_validator("feature_key", mode="before")
    @classmethod
    def clean_feature_key(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("feature_key is required")
        return cleaned


class RevokeFeatureLockRequest(BaseModel):
    revoke_all: bool = False


class FeatureLockStatusResponse(BaseModel):
    is_eligible: bool
    has_pin: bool
    is_enabled: bool
    locked_features: List[str] = Field(default_factory=list)
    effective_locked_features: List[str] = Field(default_factory=list)
    pin_updated_at: Optional[datetime] = None
    lockout_remaining_seconds: int = 0
    token_ttl_seconds: int = 300
    catalog: List[Dict[str, Any]] = Field(default_factory=list)
