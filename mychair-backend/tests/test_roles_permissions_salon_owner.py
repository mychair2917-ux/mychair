from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rbac import get_merged_permissions
from app.auth.module_permission_registry import (
    ALL_PERMISSION_KEYS,
    default_permissions_for_role,
)
from app.auth.rbac import can_create_role, can_manage_user
from app.auth.rbac_config import (
    ROLE_EMPLOYEE,
    ROLE_SALON_ADMIN,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
)
from app.core import tenant_context
from app.main import app
from app.schemas.employee import EmployeeUpdate
from app.services.employee_service import EmployeeService
from app.services.feature_lock_service import feature_lock_service
from app.services.permission_service import PermissionService
from app.services.plan_service import PlanService
from tests.conftest import make_user


def _make_record(tenant_id: str, permissions: dict, *, role=None, user_id=None):
    rec = SimpleNamespace(
        tenant_id=tenant_id,
        role=role,
        user_id=user_id,
        permissions=dict(permissions),
        is_deleted=False,
    )
    rec.save = AsyncMock(return_value=None)
    rec.insert = AsyncMock(return_value=None)
    return rec


@pytest.fixture
def permissions_api_env(monkeypatch):
    salon_a = "507f1f77bcf86cd799439001"
    salon_b = "507f1f77bcf86cd799439002"

    super_admin = make_user(
        ROLE_SUPER_ADMIN,
        user_id="507f1f77bcf86cd799439010",
        tenant_id=None,
        email="sa@mychair.test",
    )
    owner_a = make_user(
        ROLE_SALON_OWNER,
        user_id="507f1f77bcf86cd799439011",
        tenant_id=salon_a,
        email="owner-a@salon.test",
    )
    admin_a = make_user(
        ROLE_SALON_ADMIN,
        user_id="507f1f77bcf86cd799439012",
        tenant_id=salon_a,
        email="admin-a@salon.test",
    )
    manager_a = make_user(
        ROLE_SALON_MANAGER,
        user_id="507f1f77bcf86cd799439013",
        tenant_id=salon_a,
        email="mgr-a@salon.test",
    )
    staff_a = make_user(
        ROLE_EMPLOYEE,
        user_id="507f1f77bcf86cd799439014",
        tenant_id=salon_a,
        email="staff-a@salon.test",
    )
    manager_b = make_user(
        ROLE_SALON_MANAGER,
        user_id="507f1f77bcf86cd799439015",
        tenant_id=salon_b,
        email="mgr-b@salon.test",
    )

    for u in (super_admin, owner_a, admin_a, manager_a, staff_a, manager_b):
        u.is_deleted = False

    users_by_id = {
        str(u.id): u
        for u in (super_admin, owner_a, admin_a, manager_a, staff_a, manager_b)
    }

    role_templates: dict[tuple[str, str], SimpleNamespace] = {}
    user_overrides: dict[tuple[str, str], SimpleNamespace] = {}

    async def fake_user_get(user_id: str):
        return users_by_id.get(str(user_id))

    async def fake_find_one(query: dict):
        if query.get("user_id") is None and "role" in query:
            return role_templates.get((query["tenant_id"], query["role"]))
        if query.get("user_id") is not None:
            return user_overrides.get((query["tenant_id"], query["user_id"]))
        return None

    class FakePermissionRecord:
        def __init__(self, tenant_id: str, permissions: dict, role=None, user_id=None):
            self.tenant_id = tenant_id
            self.role = role
            self.user_id = user_id
            self.permissions = dict(permissions)
            self.is_deleted = False

        async def save(self):
            if self.user_id is None and self.role:
                role_templates[(self.tenant_id, self.role)] = self
            elif self.user_id is not None:
                user_overrides[(self.tenant_id, self.user_id)] = self

        async def insert(self):
            await self.save()

        @staticmethod
        async def find_one(query: dict):
            return await fake_find_one(query)

    monkeypatch.setattr("app.services.permission_service.User.get", fake_user_get)
    monkeypatch.setattr(
        "app.services.permission_service.PermissionRecord", FakePermissionRecord
    )
    monkeypatch.setattr(
        feature_lock_service,
        "assert_feature_unlocked",
        AsyncMock(return_value=None),
    )
    plan_enabled_mock = AsyncMock(return_value=True)
    monkeypatch.setattr(
        PlanService,
        "is_feature_enabled_for_tenant",
        plan_enabled_mock,
    )

    state = {
        "actor": owner_a,
        "plan_enabled": plan_enabled_mock,
        "role_templates": role_templates,
        "user_overrides": user_overrides,
        "users": SimpleNamespace(
            super_admin=super_admin,
            owner_a=owner_a,
            admin_a=admin_a,
            manager_a=manager_a,
            staff_a=staff_a,
            manager_b=manager_b,
        ),
        "salon_a": salon_a,
        "salon_b": salon_b,
    }

    app.dependency_overrides[get_current_user] = lambda: state["actor"]
    app.dependency_overrides[get_merged_permissions] = (
        lambda: {k: True for k in ALL_PERMISSION_KEYS}
        if state["actor"].role in (ROLE_SUPER_ADMIN, ROLE_SALON_OWNER)
        else default_permissions_for_role(state["actor"].role)
    )

    yield state

    tenant_context.clear_context()
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_salon_owner_can_manage_manager_and_staff_roles_and_users(permissions_api_env):
    env = permissions_api_env
    env["actor"] = env["users"].owner_a

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reg_res = await client.get("/api/v1/permissions/registry")
        assert reg_res.status_code == 200
        registry_keys = {item["key"] for item in reg_res.json()["data"]}
        assert "roles_permissions" not in registry_keys

        # Manager and Staff templates can be fetched and updated
        for role_name in (ROLE_SALON_MANAGER, ROLE_EMPLOYEE):
            get_res = await client.get(f"/api/v1/permissions/roles/{role_name}")
            assert get_res.status_code == 200
            assert get_res.json()["data"]["role"] == role_name

            put_res = await client.put(
                f"/api/v1/permissions/roles/{role_name}",
                json={
                    "permissions": {
                        "attendance": True,
                        "super_admin": True,
                        "roles_permissions": True,
                    }
                },
            )
            assert put_res.status_code == 200
            effective = put_res.json()["data"]["effective"]
            assert effective["attendance"] is True
            assert "super_admin" not in effective
            assert "roles_permissions" not in effective

        # Individual Manager and Staff overrides work within the salon
        for target in (env["users"].manager_a, env["users"].staff_a):
            get_user_res = await client.get(f"/api/v1/permissions/users/{target.id}")
            assert get_user_res.status_code == 200
            assert get_user_res.json()["data"]["role"] == target.role

            put_user_res = await client.put(
                f"/api/v1/permissions/users/{target.id}",
                json={"permissions": {"leave": False, "roles_permissions": True}},
            )
            assert put_user_res.status_code == 200
            effective = put_user_res.json()["data"]["effective"]
            assert effective["leave"] is False
            assert "roles_permissions" not in effective


@pytest.mark.asyncio
async def test_salon_owner_cannot_view_or_modify_super_admin_or_non_configurable_roles(
    permissions_api_env,
):
    env = permissions_api_env
    env["actor"] = env["users"].owner_a

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for forbidden_role in (
            ROLE_SUPER_ADMIN,
            "SUPER_ADMIN",
            ROLE_SALON_OWNER,
            ROLE_SALON_ADMIN,
            "admin",
            "owner",
        ):
            get_res = await client.get(f"/api/v1/permissions/roles/{forbidden_role}")
            assert get_res.status_code == 403, f"GET role {forbidden_role} must be 403"

            put_res = await client.put(
                f"/api/v1/permissions/roles/{forbidden_role}",
                json={"permissions": {"dashboard": True}},
            )
            assert put_res.status_code == 403, f"PUT role {forbidden_role} must be 403"

        # Direct user permission access to super_admin, salon_owner, salon_admin, or cross-salon manager
        for forbidden_user in (
            env["users"].super_admin,
            env["users"].owner_a,
            env["users"].admin_a,
            env["users"].manager_b,
        ):
            get_u = await client.get(f"/api/v1/permissions/users/{forbidden_user.id}")
            assert get_u.status_code == 403, f"GET user {forbidden_user.role} must be 403"

            put_u = await client.put(
                f"/api/v1/permissions/users/{forbidden_user.id}",
                json={"permissions": {"dashboard": False}},
            )
            assert put_u.status_code == 403, f"PUT user {forbidden_user.role} must be 403"


@pytest.mark.asyncio
async def test_salon_owner_cannot_spoof_tenant_context_to_access_other_salon(
    permissions_api_env,
):
    env = permissions_api_env
    env["actor"] = env["users"].owner_a

    # Even if X-Tenant-ID header or tenant_context holds salon_b, Salon Owner remains locked to their own tenant_id
    token = tenant_context._current_tenant_id.set(env["salon_b"])
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get(
                f"/api/v1/permissions/users/{env['users'].manager_b.id}",
                headers={"X-Tenant-ID": env["salon_b"]},
            )
            assert res.status_code == 403

            put_res = await client.put(
                f"/api/v1/permissions/roles/{ROLE_SALON_MANAGER}",
                json={"permissions": {"attendance": False}},
                headers={"X-Tenant-ID": env["salon_b"]},
            )
            assert put_res.status_code == 200
            assert (env["salon_b"], ROLE_SALON_MANAGER) not in env["role_templates"]
            assert (env["salon_a"], ROLE_SALON_MANAGER) in env["role_templates"]
    finally:
        tenant_context._current_tenant_id.reset(token)


@pytest.mark.asyncio
async def test_non_owner_roles_and_disabled_subscription_are_blocked(permissions_api_env):
    env = permissions_api_env

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for actor in (env["users"].admin_a, env["users"].manager_a, env["users"].staff_a):
            env["actor"] = actor
            assert (await client.get("/api/v1/permissions/registry")).status_code == 403
            assert (
                await client.get(f"/api/v1/permissions/roles/{ROLE_EMPLOYEE}")
            ).status_code == 403
            assert (
                await client.put(
                    f"/api/v1/permissions/roles/{ROLE_EMPLOYEE}",
                    json={"permissions": {"dashboard": True}},
                )
            ).status_code == 403
            assert (
                await client.get(f"/api/v1/permissions/users/{env['users'].staff_a.id}")
            ).status_code == 403
            assert (
                await client.put(
                    f"/api/v1/permissions/users/{env['users'].staff_a.id}",
                    json={"permissions": {"dashboard": True}},
                )
            ).status_code == 403
            # /permissions/me remains available to authenticated users
            assert (await client.get("/api/v1/permissions/me")).status_code == 200

        # Subscription feature gate: ROLE_PERMISSIONS disabled for salon_owner's plan
        env["actor"] = env["users"].owner_a
        env["plan_enabled"].return_value = False
        assert (await client.get("/api/v1/permissions/registry")).status_code == 403
        assert (
            await client.get(f"/api/v1/permissions/roles/{ROLE_SALON_MANAGER}")
        ).status_code == 403
        assert (
            await client.put(
                f"/api/v1/permissions/roles/{ROLE_SALON_MANAGER}",
                json={"permissions": {"attendance": True}},
            )
        ).status_code == 403
        assert (
            await client.get(f"/api/v1/permissions/users/{env['users'].staff_a.id}")
        ).status_code == 403


@pytest.mark.asyncio
async def test_super_admin_permissions_management_preserved(permissions_api_env):
    env = permissions_api_env
    env["actor"] = env["users"].super_admin
    env["plan_enabled"].return_value = False  # Super Admin bypasses plan checks

    headers = {"X-Tenant-ID": env["salon_a"]}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (
            await client.get("/api/v1/permissions/registry", headers=headers)
        ).status_code == 200
        assert (
            await client.get(
                f"/api/v1/permissions/roles/{ROLE_SALON_MANAGER}", headers=headers
            )
        ).status_code == 200
        assert (
            await client.put(
                f"/api/v1/permissions/roles/{ROLE_SALON_MANAGER}",
                json={"permissions": {"attendance": True}},
                headers=headers,
            )
        ).status_code == 200
        assert (
            await client.get(
                f"/api/v1/permissions/users/{env['users'].staff_a.id}", headers=headers
            )
        ).status_code == 200
        assert (
            await client.put(
                f"/api/v1/permissions/users/{env['users'].staff_a.id}",
                json={"permissions": {"leave": True}},
                headers=headers,
            )
        ).status_code == 200


@pytest.mark.asyncio
async def test_salon_owner_cannot_assign_super_admin_via_employee_update():
    salon_a = "507f1f77bcf86cd799439001"
    owner = make_user(ROLE_SALON_OWNER, tenant_id=salon_a)
    staff = make_user(ROLE_EMPLOYEE, user_id="507f1f77bcf86cd799439014", tenant_id=salon_a)

    service = EmployeeService()
    service.repo = MagicMock()
    service.repo.get = AsyncMock(return_value=staff)
    service.repo.update_fields = AsyncMock()

    with pytest.raises(Exception) as exc_info:
        await service.update_employee(
            owner,
            str(staff.id),
            EmployeeUpdate(role=ROLE_SUPER_ADMIN),
        )
    assert getattr(exc_info.value, "status_code", None) == 403
    service.repo.update_fields.assert_not_awaited()

    with pytest.raises(Exception) as exc_info_owner:
        await service.update_employee(
            owner,
            str(staff.id),
            EmployeeUpdate(role=ROLE_SALON_OWNER),
        )
    assert getattr(exc_info_owner.value, "status_code", None) == 403
    service.repo.update_fields.assert_not_awaited()


def test_rbac_helpers_block_salon_owner_from_super_admin_actions():
    assert can_create_role(ROLE_SALON_OWNER, ROLE_SUPER_ADMIN) is False
    assert can_create_role(ROLE_SALON_OWNER, ROLE_SALON_OWNER) is False
    assert can_create_role(ROLE_SALON_OWNER, ROLE_SALON_ADMIN) is False
    assert can_create_role(ROLE_SALON_OWNER, ROLE_SALON_MANAGER) is True
    assert can_create_role(ROLE_SALON_OWNER, ROLE_EMPLOYEE) is True

    for action in ("create", "update", "delete"):
        assert can_manage_user(ROLE_SALON_OWNER, ROLE_SUPER_ADMIN, action) is False
        assert can_manage_user(ROLE_SALON_OWNER, ROLE_SALON_OWNER, action) is False
        assert can_manage_user(ROLE_SALON_OWNER, ROLE_SALON_ADMIN, action) is False
