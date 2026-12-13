from __future__ import annotations

from typing import Any, Optional, Tuple

from beanie import PydanticObjectId

from app.auth.rbac_config import (
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
    normalize_role,
)
from app.core import tenant_context
from app.core.exceptions import PermissionDeniedException
from app.models.salon import Salon
from app.models.tenant import Tenant
from app.models.user import User


def _clean_str(val: Any) -> str:
    return val.strip() if isinstance(val, str) else ""


def is_branch_restricted_user(current_user: User) -> Tuple[bool, str, str]:
    """
    Returns (is_restricted, user_tenant_id, user_branch_id).
    Non-owner, non-super-admin users assigned a branch_id distinct from their org tenant_id
    are strictly locked to that branch across billing and appointment APIs.
    """
    raw_role = _clean_str(getattr(current_user, "role", None))
    role = (normalize_role(raw_role) or raw_role) if raw_role else ""
    user_tenant = _clean_str(getattr(current_user, "tenant_id", None))
    user_branch = _clean_str(getattr(current_user, "branch_id", None))
    restricted = (
        role not in {ROLE_SUPER_ADMIN, ROLE_SALON_OWNER}
        and bool(user_branch)
        and user_branch != user_tenant
    )
    return restricted, user_tenant, user_branch


async def _assert_id_not_other_tenant(candidate_id: str, user_tenant: str) -> None:
    if not candidate_id or not user_tenant or candidate_id == user_tenant:
        return
    try:
        oid = PydanticObjectId(candidate_id)
    except Exception:
        return

    try:
        salon_doc = await Salon.find_one({"_id": oid, "is_deleted": False})
        if salon_doc is not None:
            doc_tenant = _clean_str(getattr(salon_doc, "tenant_id", None))
            if doc_tenant and doc_tenant != user_tenant:
                raise PermissionDeniedException(detail="Cross-salon access is not allowed")
    except PermissionDeniedException:
        raise
    except Exception:
        pass


async def resolve_branch_scope_or_raise(
    current_user: User,
    salon_id: Optional[str] = None,
    branch_id: Optional[str] = None,
    *,
    allow_consolidated_owner: bool = True,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Resolve authoritative (effective_tenant_id, effective_salon_filter, tz_scope_id).

    - Super Admin: uses requested branch_id / salon_id without restriction.
    - Branch-restricted user (e.g. salon_manager with branch_id != tenant_id):
      rejects explicit cross-branch query/body overrides (HTTP 403) and forces
      effective_salon_filter = user.branch_id (even when legacy frontend sends org tenant_id).
    - Org Owner / consolidated Admin:
      when requesting org tenant_id without a branch override, returns effective_salon_filter=None
      for consolidated org queries (or user_tenant for single-branch writes);
      when requesting a specific branch belonging to their tenant, returns that branch_id.
    """
    raw_role = _clean_str(getattr(current_user, "role", None))
    role = (normalize_role(raw_role) or raw_role) if raw_role else ""
    s_req = _clean_str(salon_id)
    b_req = _clean_str(branch_id)

    if role == ROLE_SUPER_ADMIN:
        ctx_tenant = _clean_str(tenant_context.get_tenant_id())
        effective_tenant = ctx_tenant if ctx_tenant and ctx_tenant != "system" else None
        chosen = b_req or s_req or None
        tz_scope = chosen or effective_tenant
        return effective_tenant, chosen, tz_scope

    restricted, user_tenant, user_branch = is_branch_restricted_user(current_user)
    if restricted:
        for explicit_val in (b_req, s_req):
            if not explicit_val:
                continue
            if explicit_val != user_branch and explicit_val != user_tenant:
                raise PermissionDeniedException(detail="Cross-branch access is not allowed")
        return user_tenant or None, user_branch, user_branch

    if b_req:
        await _assert_id_not_other_tenant(b_req, user_tenant)
    if s_req:
        await _assert_id_not_other_tenant(s_req, user_tenant)

    chosen = b_req or s_req
    if not chosen or (user_tenant and chosen == user_tenant):
        if allow_consolidated_owner and user_tenant:
            return user_tenant, None, user_tenant
        resolved = user_tenant or chosen or None
        return user_tenant or None, resolved, resolved

    return user_tenant or None, chosen, chosen


def assert_resource_branch_access(
    current_user: User,
    resource_salon_id: Optional[str],
    resource_tenant_id: Optional[str] = None,
) -> None:
    """Enforce tenant and branch ownership against a loaded Invoice, Appointment, or Bill."""
    raw_role = _clean_str(getattr(current_user, "role", None))
    role = (normalize_role(raw_role) or raw_role) if raw_role else ""
    if role == ROLE_SUPER_ADMIN:
        return

    restricted, user_tenant, user_branch = is_branch_restricted_user(current_user)
    res_tenant = _clean_str(resource_tenant_id)
    res_salon = _clean_str(resource_salon_id)

    if user_tenant and res_tenant and res_tenant != "system" and res_tenant != user_tenant:
        raise PermissionDeniedException(detail="Cross-salon access is not allowed")
    if user_tenant and not res_tenant and res_salon and res_salon != user_tenant and (
        not user_branch or res_salon != user_branch
    ):
        raise PermissionDeniedException(detail="Cross-salon access is not allowed")

    if restricted and res_salon and res_salon != user_branch:
        raise PermissionDeniedException(detail="Cross-branch access is not allowed")
