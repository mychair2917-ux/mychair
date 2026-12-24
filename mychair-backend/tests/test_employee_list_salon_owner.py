from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rbac import get_merged_permissions
from app.auth.module_permission_registry import default_permissions_for_role
from app.auth.rbac_config import (
    ROLE_EMPLOYEE,
    ROLE_SALON_ADMIN,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
)
from app.core.exceptions import PermissionDeniedException
from app.main import app
from app.models.user import User
from app.services.employee_service import EmployeeService
from tests.conftest import make_user


def _make_employee_doc(
    *,
    user_id: str,
    role: str,
    tenant_id: str,
    email: str,
    first_name: str,
    last_name: str,
    status: str = "ACTIVE",
    is_active: bool = True,
) -> User:
    doc = MagicMock(spec=User)
    doc.id = user_id
    doc.role = role
    doc.tenant_id = tenant_id
    doc.email = email
    doc.phone = "9876543210"
    doc.first_name = first_name
    doc.last_name = last_name
    doc.username = None
    doc.branch_name = "Main Branch"
    doc.status = status
    doc.is_active = is_active
    doc.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    doc.created_by = None
    doc.weekly_off = []
    doc.shift = None
    doc.refresh_token_version = 1
    return doc


@pytest.mark.asyncio
async def test_super_admin_lists_salon_owners_with_staff_and_managers():
    super_admin = make_user(ROLE_SUPER_ADMIN, tenant_id="system")
    owner = _make_employee_doc(
        user_id="507f1f77bcf86cd799439021",
        role=ROLE_SALON_OWNER,
        tenant_id="salon-1",
        email="owner@salon.test",
        first_name="Asha",
        last_name="Verma",
    )
    manager = _make_employee_doc(
        user_id="507f1f77bcf86cd799439022",
        role=ROLE_SALON_MANAGER,
        tenant_id="salon-1",
        email="manager@salon.test",
        first_name="Ravi",
        last_name="Sharma",
    )
    staff = _make_employee_doc(
        user_id="507f1f77bcf86cd799439023",
        role=ROLE_EMPLOYEE,
        tenant_id="salon-1",
        email="staff@salon.test",
        first_name="Neha",
        last_name="Patel",
    )

    service = EmployeeService()
    service.repo = MagicMock()
    service.repo.list_employees_all_tenants = AsyncMock(
        return_value=[owner, manager, staff]
    )
    service.repo.list_employees = AsyncMock(return_value=[owner, manager, staff])

    items = await service.list_employees(super_admin)

    called_roles = set(
        service.repo.list_employees_all_tenants.call_args.kwargs["roles"]
    )
    assert called_roles == {
        ROLE_SALON_OWNER,
        ROLE_SALON_ADMIN,
        ROLE_SALON_MANAGER,
        ROLE_EMPLOYEE,
    }
    assert ROLE_SUPER_ADMIN not in called_roles
    assert [item.role for item in items] == [
        ROLE_SALON_OWNER,
        ROLE_SALON_MANAGER,
        ROLE_EMPLOYEE,
    ]


@pytest.mark.asyncio
async def test_super_admin_can_filter_salon_owner_and_reset_password():
    super_admin = make_user(ROLE_SUPER_ADMIN, tenant_id="system")
    owner = _make_employee_doc(
        user_id="507f1f77bcf86cd799439021",
        role=ROLE_SALON_OWNER,
        tenant_id="salon-1",
        email="owner@salon.test",
        first_name="Asha",
        last_name="Verma",
    )

    service = EmployeeService()
    service.repo = MagicMock()
    service.repo.list_employees = AsyncMock(return_value=[owner])
    service.repo.get = AsyncMock(return_value=owner)
    service.repo.update_fields = AsyncMock(return_value=owner)

    filtered = await service.list_employees(
        super_admin, tenant_id="salon-1", role=ROLE_SALON_OWNER
    )
    assert len(filtered) == 1
    assert filtered[0].role == ROLE_SALON_OWNER
    assert service.repo.list_employees.call_args.kwargs["roles"] == [ROLE_SALON_OWNER]

    result = await service.reset_password(
        super_admin, owner.id, "NewPassword123", "NewPassword123"
    )
    assert result == {"id": owner.id, "email": owner.email}
    update_call = service.repo.update_fields.call_args
    assert update_call.args[0] == owner.id
    assert update_call.args[1] == "salon-1"
    assert update_call.args[2]["refresh_token_version"] == 2
    assert update_call.args[2]["hashed_password"]


@pytest.mark.asyncio
async def test_salon_owner_and_other_roles_cannot_see_or_manage_salon_owners():
    salon_owner_actor = make_user(ROLE_SALON_OWNER, tenant_id="salon-1")
    salon_admin_actor = make_user(ROLE_SALON_ADMIN, tenant_id="salon-1")
    manager_actor = make_user(ROLE_SALON_MANAGER, tenant_id="salon-1")
    other_owner = _make_employee_doc(
        user_id="507f1f77bcf86cd799439029",
        role=ROLE_SALON_OWNER,
        tenant_id="salon-1",
        email="coowner@salon.test",
        first_name="Other",
        last_name="Owner",
    )

    service = EmployeeService()
    service.repo = MagicMock()
    service.repo.list_employees = AsyncMock(return_value=[])
    service.repo.get = AsyncMock(return_value=other_owner)

    await service.list_employees(salon_owner_actor)
    owner_roles = set(service.repo.list_employees.call_args.kwargs["roles"])
    assert ROLE_SALON_OWNER not in owner_roles
    assert owner_roles == {ROLE_SALON_ADMIN, ROLE_SALON_MANAGER, ROLE_EMPLOYEE}

    for actor in (salon_owner_actor, salon_admin_actor, manager_actor):
        with pytest.raises(PermissionDeniedException):
            await service.list_employees(actor, role=ROLE_SALON_OWNER)
        with pytest.raises(PermissionDeniedException):
            await service.get_employee(actor, other_owner.id)
        with pytest.raises(PermissionDeniedException):
            await service.reset_password(
                actor, other_owner.id, "NewPassword123", "NewPassword123"
            )


@pytest.mark.asyncio
async def test_employees_api_super_admin_lists_salon_owner_and_resets_password():
    super_admin = make_user(
        ROLE_SUPER_ADMIN, user_id="507f1f77bcf86cd799439001", tenant_id="system"
    )
    owner = _make_employee_doc(
        user_id="507f1f77bcf86cd799439021",
        role=ROLE_SALON_OWNER,
        tenant_id="salon-1",
        email="owner@salon.test",
        first_name="Asha",
        last_name="Verma",
    )

    app.dependency_overrides[get_current_user] = lambda: super_admin
    app.dependency_overrides[get_merged_permissions] = (
        lambda: default_permissions_for_role(ROLE_SUPER_ADMIN)
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            with (
                patch(
                    "app.services.feature_lock_service.feature_lock_service.assert_feature_unlocked",
                    new_callable=AsyncMock,
                    return_value=None,
                ),
                patch(
                    "app.repositories.user_repository.UserRepository.list_employees_all_tenants",
                    new_callable=AsyncMock,
                    return_value=[owner],
                ),
                patch(
                    "app.repositories.user_repository.UserRepository.get",
                    new_callable=AsyncMock,
                    return_value=owner,
                ),
                patch(
                    "app.repositories.user_repository.UserRepository.update_fields",
                    new_callable=AsyncMock,
                    return_value=owner,
                ),
                patch(
                    "app.services.employee_service.EmployeeService._creator_names_by_id",
                    new_callable=AsyncMock,
                    return_value={},
                ),
            ):
                list_resp = await client.get(
                    "/api/v1/employees",
                    headers={"Authorization": "Bearer fake"},
                )
                assert list_resp.status_code == 200
                body = list_resp.json()
                assert body["success"] is True
                assert len(body["data"]) == 1
                assert body["data"][0]["role"] == ROLE_SALON_OWNER
                assert body["data"][0]["email"] == owner.email

                reset_resp = await client.post(
                    f"/api/v1/employees/{owner.id}/reset-password",
                    json={
                        "password": "NewPassword123",
                        "confirm_password": "NewPassword123",
                    },
                    headers={"Authorization": "Bearer fake"},
                )
                assert reset_resp.status_code == 200
                assert reset_resp.json()["data"]["email"] == owner.email
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_employees_api_rbac_for_salon_owner_visibility():
    salon_owner = make_user(
        ROLE_SALON_OWNER, user_id="507f1f77bcf86cd799439011", tenant_id="salon-1"
    )
    other_owner = _make_employee_doc(
        user_id="507f1f77bcf86cd799439029",
        role=ROLE_SALON_OWNER,
        tenant_id="salon-1",
        email="coowner@salon.test",
        first_name="Other",
        last_name="Owner",
    )

    app.dependency_overrides[get_current_user] = lambda: salon_owner
    app.dependency_overrides[get_merged_permissions] = (
        lambda: default_permissions_for_role(ROLE_SALON_OWNER)
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            with (
                patch(
                    "app.services.plan_service.PlanService.is_feature_enabled_for_tenant",
                    new_callable=AsyncMock,
                    return_value=True,
                ),
                patch(
                    "app.services.feature_lock_service.feature_lock_service.assert_feature_unlocked",
                    new_callable=AsyncMock,
                    return_value=None,
                ),
                patch(
                    "app.repositories.user_repository.UserRepository.get",
                    new_callable=AsyncMock,
                    return_value=other_owner,
                ),
            ):
                filter_resp = await client.get(
                    "/api/v1/employees?role=salon_owner",
                    headers={"Authorization": "Bearer fake"},
                )
                assert filter_resp.status_code == 403

                reset_resp = await client.post(
                    f"/api/v1/employees/{other_owner.id}/reset-password",
                    json={
                        "password": "NewPassword123",
                        "confirm_password": "NewPassword123",
                    },
                    headers={"Authorization": "Bearer fake"},
                )
                assert reset_resp.status_code == 403
    finally:
        app.dependency_overrides.clear()
