"""Service layer for Custom Feature Lock PIN configuration, verification, and enforcement."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from beanie.exceptions import CollectionWasNotInitialized
from jose import JWTError

from app.auth.rbac_config import normalize_role
from app.constants.feature_lock_catalog import (
    ALL_FEATURE_LOCK_KEYS,
    ORDERED_FEATURE_LOCK_KEYS,
    expand_effective_locked_features,
    filter_catalog_for_role,
    get_feature_descendants,
    is_feature_effectively_locked,
    is_feature_lock_eligible_role,
)
from app.core.config import settings
from app.core.exceptions import (
    FeatureLockedException,
    FeatureLockRateLimitException,
    PermissionDeniedException,
    SalonERPException,
)
from app.core.rate_limit import is_rate_limited
from app.core.security import (
    create_feature_lock_token,
    decode_feature_lock_token,
    hash_pin,
    verify_pin,
)
from app.db.connection import is_db_initialized
from app.db.redis import redis_client
from app.models.feature_lock import FeatureLockConfig
from app.models.user import User
from app.schemas.feature_lock import (
    ChangeFeatureLockPinRequest,
    FeatureLockStatusResponse,
    SetFeatureLockPinRequest,
    UpdateFeatureLockSettingsRequest,
    VerifyFeatureLockPinRequest,
)
from app.utils.timezone import make_aware, now_utc, to_utc_iso

logger = logging.getLogger("feature_lock")
REDIS_OP_TIMEOUT_SECONDS = 2.0

# In-memory fallback stores for active JTIs and attempt tracking when Redis is unavailable (e.g. unit tests)
# _memory_active_jtis: { jti: (user_id, expire_epoch) }
_memory_active_jtis: Dict[str, Tuple[str, float]] = {}
# _memory_attempts: { user_id: (count, window_start_epoch, locked_until_epoch) }
_memory_attempts: Dict[str, Tuple[int, float, float]] = {}


def reset_in_memory_feature_lock_state() -> None:
    """Clear in-memory fallback state (primarily for test isolation)."""
    _memory_active_jtis.clear()
    _memory_attempts.clear()


class FeatureLockService:
    """Manages per-user PIN setup, locked module configuration, and short-lived scoped tokens."""

    @staticmethod
    def _redis_jti_key(jti: str) -> str:
        return f"feature_lock:jti:{jti}"

    @staticmethod
    def _redis_user_jtis_key(user_id: str) -> str:
        return f"feature_lock:user_jtis:{user_id}"

    @staticmethod
    def _redis_attempts_key(user_id: str) -> str:
        return f"feature_lock:attempts:{user_id}"

    @staticmethod
    def _redis_lockout_key(user_id: str) -> str:
        return f"feature_lock:lockout:{user_id}"

    def _assert_eligible(self, user: User) -> str:
        normalized = normalize_role(user.role)
        if not is_feature_lock_eligible_role(normalized):
            raise PermissionDeniedException(
                detail="Feature Lock is only available for Manager and Salon Owner accounts."
            )
        return normalized or ""

    async def _get_config(self, user: User) -> Optional[FeatureLockConfig]:
        user_id = str(user.id)
        try:
            return await FeatureLockConfig.find_one(
                {"user_id": user_id, "is_deleted": False}
            )
        except CollectionWasNotInitialized:
            if is_db_initialized():
                raise
            return None

    async def _get_or_create_config(self, user: User) -> FeatureLockConfig:
        normalized_role = self._assert_eligible(user)
        existing = await self._get_config(user)
        if existing:
            return existing
        config = FeatureLockConfig(
            tenant_id=user.tenant_id,
            user_id=str(user.id),
            role=normalized_role,
            locked_features=[],
            is_enabled=False,
        )
        await config.insert()
        return config

    async def _get_lockout_remaining_seconds(
        self, user_id: str, config: Optional[FeatureLockConfig]
    ) -> int:
        now_ts = time.time()
        max_remaining = 0

        if config and config.locked_until:
            locked_until_dt = make_aware(config.locked_until)
            diff = int((locked_until_dt - now_utc()).total_seconds())
            if diff > 0:
                max_remaining = max(max_remaining, diff)

        if redis_client.is_initialized and redis_client.redis is not None:
            try:
                ttl = await asyncio.wait_for(
                    redis_client.redis.ttl(self._redis_lockout_key(user_id)),
                    timeout=REDIS_OP_TIMEOUT_SECONDS,
                )
                if ttl and ttl > 0:
                    max_remaining = max(max_remaining, int(ttl))
            except Exception as exc:
                logger.warning("Redis lockout TTL lookup failed: %s", exc)
        else:
            entry = _memory_attempts.get(user_id)
            if entry and entry[2] > now_ts:
                max_remaining = max(max_remaining, int(entry[2] - now_ts))

        # Preserve in-memory fallback lockout if Redis timed out or failed while DB has no lockout
        if max_remaining == 0:
            entry = _memory_attempts.get(user_id)
            if entry and entry[2] > now_ts:
                max_remaining = max(max_remaining, int(entry[2] - now_ts))

        return max_remaining

    async def _assert_not_locked_out(
        self,
        user_id: str,
        config: Optional[FeatureLockConfig],
        client_ip: Optional[str] = None,
    ) -> None:
        if client_ip:
            ip_key = f"rate_limit:feature_lock:ip:{client_ip}"
            if await is_rate_limited(ip_key, max_requests=30, window_seconds=60):
                raise FeatureLockRateLimitException(
                    retry_after_seconds=60,
                    detail="Too many PIN verification requests from this IP. Please try again shortly.",
                )

        remaining = await self._get_lockout_remaining_seconds(user_id, config)
        if remaining > 0:
            minutes = max(1, (remaining + 59) // 60)
            raise FeatureLockRateLimitException(
                retry_after_seconds=remaining,
                detail=(
                    f"Too many incorrect PIN attempts. Feature unlock is temporarily locked. "
                    f"Try again in {minutes} minute(s)."
                ),
            )

    async def _record_failed_attempt(
        self, user_id: str, config: FeatureLockConfig
    ) -> None:
        now_dt = now_utc()
        now_ts = time.time()
        window_seconds = settings.FEATURE_LOCK_ATTEMPT_WINDOW_SECONDS
        max_attempts = settings.FEATURE_LOCK_MAX_ATTEMPTS
        lockout_seconds = settings.FEATURE_LOCK_LOCKOUT_SECONDS

        # Update persistent DB counters
        window_start = make_aware(config.failed_window_start) if config.failed_window_start else None
        if not window_start or (now_dt - window_start).total_seconds() > window_seconds:
            config.failed_attempts = 1
            config.failed_window_start = now_dt
        else:
            config.failed_attempts = (config.failed_attempts or 0) + 1

        locked_out_now = config.failed_attempts >= max_attempts
        if locked_out_now:
            config.locked_until = now_dt + timedelta(seconds=lockout_seconds)

        await config.save()

        # Mirror in Redis when available, else memory
        if redis_client.is_initialized and redis_client.redis is not None:
            try:
                r = redis_client.redis
                attempts_key = self._redis_attempts_key(user_id)
                count = await r.incr(attempts_key)
                if count == 1:
                    await r.expire(attempts_key, window_seconds)
                if count >= max_attempts or locked_out_now:
                    await r.set(self._redis_lockout_key(user_id), "1", ex=lockout_seconds)
                    locked_out_now = True
            except Exception as exc:
                logger.warning("Redis attempt counter update failed: %s", exc)
        else:
            prev = _memory_attempts.get(user_id)
            if not prev or (now_ts - prev[1]) > window_seconds:
                mem_count = 1
                mem_start = now_ts
            else:
                mem_count = prev[0] + 1
                mem_start = prev[1]
            mem_lock_until = (now_ts + lockout_seconds) if (mem_count >= max_attempts or locked_out_now) else 0.0
            _memory_attempts[user_id] = (mem_count, mem_start, mem_lock_until)
            if mem_lock_until > now_ts:
                locked_out_now = True

        if locked_out_now:
            minutes = max(1, (lockout_seconds + 59) // 60)
            raise FeatureLockRateLimitException(
                retry_after_seconds=lockout_seconds,
                detail=(
                    f"Too many incorrect PIN attempts. Feature unlock is temporarily locked "
                    f"for {minutes} minute(s)."
                ),
            )

    async def _clear_failed_attempts(
        self, user_id: str, config: Optional[FeatureLockConfig]
    ) -> None:
        if config and (config.failed_attempts or config.locked_until or config.failed_window_start):
            config.failed_attempts = 0
            config.failed_window_start = None
            config.locked_until = None
            await config.save()

        _memory_attempts.pop(user_id, None)
        if redis_client.is_initialized and redis_client.redis is not None:
            try:
                await redis_client.redis.delete(
                    self._redis_attempts_key(user_id),
                    self._redis_lockout_key(user_id),
                )
            except Exception as exc:
                logger.warning("Redis attempt reset failed: %s", exc)

    async def _register_jti(self, user_id: str, jti: str, ttl_seconds: int) -> None:
        if redis_client.is_initialized and redis_client.redis is not None:
            try:
                r = redis_client.redis
                await r.set(self._redis_jti_key(jti), user_id, ex=ttl_seconds)
                user_set_key = self._redis_user_jtis_key(user_id)
                await r.sadd(user_set_key, jti)
                await r.expire(user_set_key, ttl_seconds + 60)
                return
            except Exception as exc:
                logger.warning("Redis JTI registration failed, falling back to memory: %s", exc)

        _memory_active_jtis[jti] = (user_id, time.time() + ttl_seconds)

    async def _is_jti_active(self, user_id: str, jti: str) -> bool:
        if not jti:
            return False
        if redis_client.is_initialized and redis_client.redis is not None:
            try:
                stored = await asyncio.wait_for(
                    redis_client.redis.get(self._redis_jti_key(jti)),
                    timeout=REDIS_OP_TIMEOUT_SECONDS,
                )
                return stored == user_id
            except Exception as exc:
                logger.warning("Redis JTI lookup failed, checking memory fallback: %s", exc)

        entry = _memory_active_jtis.get(jti)
        if not entry:
            return False
        stored_uid, expires_at = entry
        if time.time() >= expires_at:
            _memory_active_jtis.pop(jti, None)
            return False
        return stored_uid == user_id

    async def _revoke_single_jti(self, user_id: str, jti: str) -> None:
        if not jti:
            return
        _memory_active_jtis.pop(jti, None)
        if redis_client.is_initialized and redis_client.redis is not None:
            try:
                r = redis_client.redis
                await r.delete(self._redis_jti_key(jti))
                await r.srem(self._redis_user_jtis_key(user_id), jti)
            except Exception as exc:
                logger.warning("Redis single JTI revoke failed: %s", exc)

    async def revoke_user_tokens(self, user: User) -> None:
        """Invalidate all existing feature-lock verification tokens for a user."""
        user_id = str(user.id)

        # Clear memory JTIs for this user
        for jti, (uid, _) in list(_memory_active_jtis.items()):
            if uid == user_id:
                _memory_active_jtis.pop(jti, None)

        # Clear Redis JTIs for this user
        if redis_client.is_initialized and redis_client.redis is not None:
            try:
                r = redis_client.redis
                user_set_key = self._redis_user_jtis_key(user_id)
                jtis = await r.smembers(user_set_key)
                if jtis:
                    await r.delete(*(self._redis_jti_key(j) for j in jtis))
                await r.delete(user_set_key)
            except Exception as exc:
                logger.warning("Redis user token revocation failed: %s", exc)

        # Increment token_version in DB so even cross-worker or fallback JWT checks fail
        user_role = getattr(user, "role", None)
        if user_role and is_feature_lock_eligible_role(user_role):
            config = await self._get_config(user)
            if config:
                config.token_version = (config.token_version or 1) + 1
                await config.save()

    async def revoke_from_request(
        self, user: User, raw_token: Optional[str], revoke_all: bool = False
    ) -> None:
        if revoke_all or not raw_token:
            await self.revoke_user_tokens(user)
            return

        try:
            claims = decode_feature_lock_token(raw_token.strip())
        except JWTError:
            return

        if claims.get("purpose") != "feature_lock":
            return
        if claims.get("sub") != str(user.id):
            return

        jti = claims.get("jti")
        if jti:
            await self._revoke_single_jti(str(user.id), str(jti))

    async def get_status(self, user: User) -> FeatureLockStatusResponse:
        started = time.perf_counter()
        normalized_role = normalize_role(user.role)
        if not is_feature_lock_eligible_role(normalized_role):
            return FeatureLockStatusResponse(
                is_eligible=False,
                has_pin=False,
                is_enabled=False,
                locked_features=[],
                effective_locked_features=[],
                catalog=[],
            )

        db_started = time.perf_counter()
        config = await self._get_config(user)
        db_ms = (time.perf_counter() - db_started) * 1000

        has_pin = bool(config and config.pin_hash)
        is_enabled = bool(config and config.is_enabled and has_pin)
        locked_features = list(config.locked_features) if config else []
        effective_locked = expand_effective_locked_features(locked_features) if is_enabled else []

        redis_started = time.perf_counter()
        lockout_remaining = await self._get_lockout_remaining_seconds(str(user.id), config)
        redis_ms = (time.perf_counter() - redis_started) * 1000
        total_ms = (time.perf_counter() - started) * 1000

        if total_ms > 500:
            logger.warning(
                "Slow feature_lock.get_status: total=%.1fms db=%.1fms redis=%.1fms role=%s",
                total_ms,
                db_ms,
                redis_ms,
                normalized_role,
            )
        else:
            logger.debug(
                "feature_lock.get_status: total=%.1fms db=%.1fms redis=%.1fms role=%s",
                total_ms,
                db_ms,
                redis_ms,
                normalized_role,
            )

        return FeatureLockStatusResponse(
            is_eligible=True,
            has_pin=has_pin,
            is_enabled=is_enabled,
            locked_features=locked_features,
            effective_locked_features=effective_locked,
            pin_updated_at=config.pin_updated_at if config else None,
            lockout_remaining_seconds=lockout_remaining,
            token_ttl_seconds=settings.FEATURE_LOCK_TOKEN_EXPIRE_SECONDS,
            catalog=filter_catalog_for_role(normalized_role),
        )

    async def set_initial_pin(
        self, user: User, payload: SetFeatureLockPinRequest
    ) -> FeatureLockStatusResponse:
        self._assert_eligible(user)
        config = await self._get_or_create_config(user)
        if config.pin_hash:
            raise SalonERPException(
                status_code=400,
                detail="A PIN is already configured. Please enter your current PIN to change it.",
            )

        config.pin_hash = hash_pin(payload.pin)
        config.pin_updated_at = now_utc()
        config.pin_version = (config.pin_version or 1) + 1
        config.token_version = (config.token_version or 1) + 1
        config.updated_by = str(user.id)
        await config.save()
        await self._clear_failed_attempts(str(user.id), config)
        return await self.get_status(user)

    async def change_pin(
        self,
        user: User,
        payload: ChangeFeatureLockPinRequest,
        client_ip: Optional[str] = None,
    ) -> FeatureLockStatusResponse:
        self._assert_eligible(user)
        config = await self._get_or_create_config(user)
        if not config.pin_hash:
            raise SalonERPException(
                status_code=400,
                detail="No PIN is configured yet. Please set a 4-digit PIN first.",
            )

        user_id = str(user.id)
        await self._assert_not_locked_out(user_id, config, client_ip=client_ip)

        if not verify_pin(payload.current_pin, config.pin_hash):
            await self._record_failed_attempt(user_id, config)
            raise SalonERPException(
                status_code=403,
                detail="Current PIN is incorrect. Please try again.",
            )

        await self._clear_failed_attempts(user_id, config)
        config.pin_hash = hash_pin(payload.new_pin)
        config.pin_updated_at = now_utc()
        config.pin_version = (config.pin_version or 1) + 1
        config.updated_by = user_id
        await config.save()
        await self.revoke_user_tokens(user)
        return await self.get_status(user)

    async def update_settings(
        self, user: User, payload: UpdateFeatureLockSettingsRequest
    ) -> FeatureLockStatusResponse:
        normalized_role = self._assert_eligible(user)
        config = await self._get_or_create_config(user)

        if payload.is_enabled is True and not config.pin_hash:
            raise SalonERPException(
                status_code=400,
                detail="Please configure a 4-digit PIN before enabling feature locking.",
            )

        if payload.locked_features is not None:
            role_catalog = filter_catalog_for_role(normalized_role)
            allowed_keys = self._collect_keys(role_catalog)
            invalid_keys = [k for k in payload.locked_features if k not in ALL_FEATURE_LOCK_KEYS]
            if invalid_keys:
                raise SalonERPException(
                    status_code=400,
                    detail=f"Unknown feature key(s): {', '.join(invalid_keys)}",
                )
            disallowed = [k for k in payload.locked_features if k not in allowed_keys]
            if disallowed:
                raise PermissionDeniedException(
                    detail=f"Feature(s) not available for role '{normalized_role}': {', '.join(disallowed)}"
                )
            requested_set = set(payload.locked_features)
            config.locked_features = [k for k in ORDERED_FEATURE_LOCK_KEYS if k in requested_set]

        if payload.is_enabled is not None:
            config.is_enabled = bool(payload.is_enabled)

        config.updated_by = str(user.id)
        await config.save()
        await self.revoke_user_tokens(user)
        return await self.get_status(user)

    @staticmethod
    def _collect_keys(nodes: List[dict]) -> set[str]:
        keys: set[str] = set()
        for node in nodes:
            keys.add(node["key"])
            if node.get("children"):
                keys.update(FeatureLockService._collect_keys(node["children"]))
        return keys

    async def verify_pin_and_issue_token(
        self,
        user: User,
        payload: VerifyFeatureLockPinRequest,
        client_ip: Optional[str] = None,
    ) -> Tuple[dict, str]:
        normalized_role = self._assert_eligible(user)
        if payload.feature_key not in ALL_FEATURE_LOCK_KEYS:
            raise SalonERPException(status_code=400, detail="Invalid feature key.")

        config = await self._get_config(user)
        if not config or not config.pin_hash:
            raise SalonERPException(
                status_code=400,
                detail="No Feature Lock PIN is configured for this account.",
            )

        user_id = str(user.id)
        await self._assert_not_locked_out(user_id, config, client_ip=client_ip)

        if not verify_pin(payload.pin, config.pin_hash):
            await self._record_failed_attempt(user_id, config)
            raise SalonERPException(
                status_code=403,
                detail="Incorrect PIN. Please try again.",
            )

        await self._clear_failed_attempts(user_id, config)

        allowed_features = [payload.feature_key] + get_feature_descendants(payload.feature_key)
        ttl = settings.FEATURE_LOCK_TOKEN_EXPIRE_SECONDS
        jti = uuid.uuid4().hex
        await self._register_jti(user_id, jti, ttl)

        token = create_feature_lock_token(
            jti=jti,
            user_id=user_id,
            tenant_id=str(user.tenant_id or ""),
            role=normalized_role,
            feature_key=payload.feature_key,
            allowed_features=allowed_features,
            pin_version=config.pin_version or 1,
            token_version=config.token_version or 1,
            auth_session_version=user.refresh_token_version or 0,
            expires_seconds=ttl,
        )

        expires_at = now_utc() + timedelta(seconds=ttl)
        response_data = {
            "verified": True,
            "feature_key": payload.feature_key,
            "allowed_features": allowed_features,
            "expires_in": ttl,
            "expires_at": to_utc_iso(expires_at),
        }
        return response_data, token

    async def assert_feature_unlocked(
        self,
        *,
        user: User,
        feature_key: str,
        token: Optional[str],
    ) -> None:
        """
        Server-side enforcement check for a protected feature/endpoint.
        Raises HTTP 403 FeatureLockedException whenever the feature (or an ancestor)
        is locked for this user and no valid scoped verification token is present.
        """
        normalized_role = normalize_role(user.role)
        if not is_feature_lock_eligible_role(normalized_role):
            return

        config = await self._get_config(user)
        if not config or not config.is_enabled or not config.pin_hash:
            return

        if not is_feature_effectively_locked(feature_key, config.locked_features):
            return

        if not token or not token.strip():
            raise FeatureLockedException(
                feature_key=feature_key,
                detail="This feature is protected. Enter your 4-digit PIN to continue.",
            )

        try:
            claims = decode_feature_lock_token(token.strip())
        except JWTError as exc:
            raise FeatureLockedException(
                feature_key=feature_key,
                detail="PIN verification session is invalid or expired. Please verify your PIN again.",
            ) from exc

        user_id = str(user.id)
        if claims.get("purpose") != "feature_lock":
            raise FeatureLockedException(feature_key=feature_key)
        if claims.get("sub") != user_id:
            raise FeatureLockedException(feature_key=feature_key)
        if claims.get("tenant_id", "") != str(user.tenant_id or ""):
            raise FeatureLockedException(feature_key=feature_key)
        if normalize_role(claims.get("role")) != normalized_role:
            raise FeatureLockedException(feature_key=feature_key)
        if claims.get("pin_version") != (config.pin_version or 1):
            raise FeatureLockedException(
                feature_key=feature_key,
                detail="PIN was updated. Please verify your new PIN to continue.",
            )
        if claims.get("token_version") != (config.token_version or 1):
            raise FeatureLockedException(
                feature_key=feature_key,
                detail="Verification session is no longer valid. Please enter your PIN again.",
            )
        if claims.get("auth_session_version") != (user.refresh_token_version or 0):
            raise FeatureLockedException(
                feature_key=feature_key,
                detail="Session expired. Please verify your PIN again.",
            )

        allowed_features = claims.get("allowed_features") or []
        if feature_key not in allowed_features:
            raise FeatureLockedException(
                feature_key=feature_key,
                detail="Verification token is not authorized for this feature.",
            )

        jti = str(claims.get("jti") or "")
        if not await self._is_jti_active(user_id, jti):
            raise FeatureLockedException(
                feature_key=feature_key,
                detail="PIN verification session has expired or been revoked. Please verify your PIN again.",
            )


feature_lock_service = FeatureLockService()
