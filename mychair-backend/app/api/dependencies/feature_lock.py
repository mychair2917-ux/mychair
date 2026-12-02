"""FastAPI dependencies for server-side Custom Feature Lock enforcement."""

from typing import Callable

from fastapi import Depends, Request

from app.api.dependencies.auth import get_current_user
from app.core.exceptions import FeatureLockedException
from app.models.user import User
from app.services.feature_lock_service import feature_lock_service

FEATURE_LOCK_TOKEN_HEADER = "X-Feature-Lock-Token"


def require_feature_unlocked(
    feature_key: str,
    user_dependency: Callable = get_current_user,
) -> Callable:
    """
    FastAPI dependency factory that enforces Feature Lock PIN verification on the server.
    Never trusts client-side booleans; validates the user- and feature-scoped token
    from X-Feature-Lock-Token.
    """

    async def _checker(
        request: Request,
        current_user: User = Depends(user_dependency),
    ) -> User:
        token = request.headers.get(FEATURE_LOCK_TOKEN_HEADER)
        await feature_lock_service.assert_feature_unlocked(
            user=current_user,
            feature_key=feature_key,
            token=token,
        )
        return current_user

    return _checker


def require_any_feature_unlocked(
    *feature_keys: str,
    user_dependency: Callable = get_current_user,
) -> Callable:
    """
    Allows access if at least one of the specified feature keys is unlocked
    (either not locked or accompanied by a valid scoped verification token).
    """

    async def _checker(
        request: Request,
        current_user: User = Depends(user_dependency),
    ) -> User:
        token = request.headers.get(FEATURE_LOCK_TOKEN_HEADER)
        last_exc: FeatureLockedException | None = None
        for key in feature_keys:
            try:
                await feature_lock_service.assert_feature_unlocked(
                    user=current_user,
                    feature_key=key,
                    token=token,
                )
                return current_user
            except FeatureLockedException as exc:
                last_exc = exc
        if last_exc is not None:
            raise last_exc
        return current_user

    return _checker
