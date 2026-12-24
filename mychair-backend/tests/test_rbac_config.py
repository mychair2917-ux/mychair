from app.auth.rbac_config import (
    EMPLOYEE_TABLE_ROLES,
    Module,
    ROLE_EMPLOYEE,
    ROLE_SALON_ADMIN,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
    can_access_module,
    employee_list_roles_visible,
    invite_list_roles_visible,
    invite_list_scoped_to_inviter,
    normalize_role,
)


class TestRbacConfig:
    def test_normalize_legacy_roles(self):
        assert normalize_role("admin") == "salon_admin"
        assert normalize_role("standard") == "employee"

    def test_super_admin_has_all_modules(self):
        assert can_access_module("super_admin", Module.SUBSCRIPTION_MANAGEMENT)

    def test_salon_owner_has_subscription(self):
        assert can_access_module("salon_owner", Module.SUBSCRIPTION_MANAGEMENT)
        assert can_access_module("salon_owner", Module.SALON_MANAGEMENT)

    def test_salon_manager_no_subscription(self):
        assert not can_access_module("salon_manager", Module.SUBSCRIPTION_MANAGEMENT)

    def test_salon_manager_limited_modules(self):
        assert can_access_module("salon_manager", Module.INVITE)
        assert can_access_module("salon_manager", Module.PRODUCTS_INVENTORY)
        assert not can_access_module("salon_manager", Module.USER_MANAGEMENT)

    def test_employee_dashboard_only(self):
        assert can_access_module("employee", Module.DASHBOARD)
        assert not can_access_module("employee", Module.INVITE)

    def test_invite_list_visibility(self):
        assert invite_list_roles_visible("super_admin") is None
        assert invite_list_roles_visible("salon_admin") == frozenset(
            {ROLE_SALON_MANAGER, ROLE_EMPLOYEE}
        )
        assert invite_list_roles_visible(ROLE_SALON_MANAGER) == frozenset({ROLE_EMPLOYEE})
        assert invite_list_roles_visible("employee") == frozenset()

    def test_invite_list_scoped_to_inviter(self):
        assert not invite_list_scoped_to_inviter("super_admin")
        assert not invite_list_scoped_to_inviter("salon_owner")
        assert not invite_list_scoped_to_inviter("salon_admin")
        assert invite_list_scoped_to_inviter("salon_manager")

    def test_employee_list_visibility_defaults_preserve_non_owner_roles(self):
        assert employee_list_roles_visible(ROLE_SUPER_ADMIN) == EMPLOYEE_TABLE_ROLES
        assert employee_list_roles_visible(ROLE_SALON_OWNER) == EMPLOYEE_TABLE_ROLES
        assert employee_list_roles_visible(ROLE_SALON_ADMIN) == EMPLOYEE_TABLE_ROLES
        assert employee_list_roles_visible(ROLE_SALON_MANAGER) == frozenset({ROLE_EMPLOYEE})
        assert employee_list_roles_visible(ROLE_EMPLOYEE) == frozenset()

    def test_employee_list_visibility_includes_salon_owner_for_super_admin_only(self):
        sa_roles = employee_list_roles_visible(ROLE_SUPER_ADMIN, include_salon_owner=True)
        assert sa_roles == (EMPLOYEE_TABLE_ROLES | {ROLE_SALON_OWNER})
        assert ROLE_SUPER_ADMIN not in sa_roles

        assert (
            employee_list_roles_visible(ROLE_SALON_OWNER, include_salon_owner=True)
            == EMPLOYEE_TABLE_ROLES
        )
        assert (
            employee_list_roles_visible(ROLE_SALON_ADMIN, include_salon_owner=True)
            == EMPLOYEE_TABLE_ROLES
        )
        assert employee_list_roles_visible(
            ROLE_SALON_MANAGER, include_salon_owner=True
        ) == frozenset({ROLE_EMPLOYEE})
        assert (
            employee_list_roles_visible(ROLE_EMPLOYEE, include_salon_owner=True)
            == frozenset()
        )
