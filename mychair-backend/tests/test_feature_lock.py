"""Comprehensive tests for the Custom Feature Lock System (backend + API routes)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.feature_lock import FEATURE_LOCK_TOKEN_HEADER
from app.auth.rbac_config import ROLE_EMPLOYEE, ROLE_SALON_ADMIN, ROLE_SALON_MANAGER, ROLE_SALON_OWNER, ROLE_SUPER_ADMIN
from app.core.security import create_feature_lock_token, hash_pin, verify_pin
from app.main import app
from app.services import feature_lock_service as fl_module
from app.services.feature_lock_service import (
    feature_lock_service,
    reset_in_memory_feature_lock_state,
)


@dataclass
class FakeFeatureLockConfig:
    user_id: str
    tenant_id: Optional[str]
    role: str
    pin_hash: Optional[str] = None
    pin_updated_at: Optional[datetime] = None
    pin_version: int = 1
    token_version: int = 1
    is_enabled: bool = False
    locked_features: List[str] = field(default_factory=list)
    failed_attempts: int = 0
    failed_window_start: Optional[datetime] = None
    locked_until: Optional[datetime] = None
    updated_by: Optional[str] = None
    is_deleted: bool = False

    async def save(self) -> None:
        return None

    async def insert(self) -> None:
        return None


def make_fake_user(
    *,
    user_id: str,
    role: str,
    tenant_id: str = "salon-1",
    refresh_token_version: int = 1,
) -> Any:
    user = SimpleNamespace(
        id=user_id,
        email=f"{user_id}@salon.test",
        role=role,
        tenant_id=tenant_id,
        salon_id=tenant_id,
        refresh_token_version=refresh_token_version,
        is_active=True,
        is_deleted=False,
        password_hash="hashed",
    )

    async def _save() -> None:
        return None

    user.save = _save
    return user


@pytest.fixture
def feature_lock_env(monkeypatch):
    """Isolate feature lock DB/Redis state in memory for deterministic fast tests."""
    reset_in_memory_feature_lock_state()
    store: Dict[str, FakeFeatureLockConfig] = {}

    async def fake_get_config(user: Any) -> Optional[FakeFeatureLockConfig]:
        cfg = store.get(str(user.id))
        if cfg and not cfg.is_deleted:
            return cfg
        return None

    async def fake_get_or_create_config(user: Any) -> FakeFeatureLockConfig:
        feature_lock_service._assert_eligible(user)
        existing = await fake_get_config(user)
        if existing:
            return existing
        created = FakeFeatureLockConfig(
            user_id=str(user.id),
            tenant_id=getattr(user, "tenant_id", None),
            role=user.role,
        )
        store[str(user.id)] = created
        return created

    monkeypatch.setattr(feature_lock_service, "_get_config", fake_get_config)
    monkeypatch.setattr(feature_lock_service, "_get_or_create_config", fake_get_or_create_config)

    # Force in-memory Redis fallback even if container has Redis running
    monkeypatch.setattr(
        fl_module,
        "redis_client",
        SimpleNamespace(is_initialized=False, redis=None),
    )

    async def no_ip_limit(*args, **kwargs):
        return False

    monkeypatch.setattr(fl_module, "is_rate_limited", no_ip_limit)

    yield store

    app.dependency_overrides.clear()
    reset_in_memory_feature_lock_state()


@pytest.fixture
def api_client(feature_lock_env):
    client = TestClient(app)
    yield client, feature_lock_env


def _set_active_user(user: Any) -> None:
    async def _override_user():
        return user

    app.dependency_overrides[get_current_user] = _override_user


def _mock_protected_backends(monkeypatch) -> None:
    """Stub RBAC/subscription/service queries downstream of Feature Lock checks."""
    from app.api.dependencies import rbac as rbac_dep
    from app.api.v1.endpoints import appointments as appt_ep
    from app.api.v1.endpoints import bulk_billing as bulk_ep
    from app.api.v1.endpoints import dashboard as dash_ep
    from app.api.v1.endpoints import employees as emp_ep
    from app.api.v1.endpoints import expenses as exp_ep
    from app.api.v1.endpoints import inventory as inv_ep
    from app.api.v1.endpoints import payroll as payroll_ep
    from app.auth.module_permission_registry import ALL_PERMISSION_KEYS
    from app.services.plan_service import PlanService

    async def fake_user_perms(user: Any) -> Dict[str, bool]:
        return {k: True for k in ALL_PERMISSION_KEYS}

    monkeypatch.setattr(rbac_dep._permission_service, "get_merged_permissions", fake_user_perms)
    monkeypatch.setattr(
        PlanService,
        "is_feature_enabled_for_tenant",
        AsyncMock(return_value=True),
    )

    class _DummyQuery:
        def sort(self, *args, **kwargs):
            return self

        async def to_list(self):
            return []

    monkeypatch.setattr(
        appt_ep,
        "Service",
        SimpleNamespace(is_deleted=False, find=lambda *a, **kw: _DummyQuery()),
    )
    monkeypatch.setattr(
        dash_ep.dashboard_service,
        "get_dashboard",
        AsyncMock(return_value=SimpleNamespace(model_dump=lambda mode="json": {"total_revenue": 12500})),
    )
    monkeypatch.setattr(
        inv_ep,
        "_resolve_salon_scope",
        AsyncMock(return_value="salon-1"),
    )
    monkeypatch.setattr(
        inv_ep.inventory_service,
        "list_stocks",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        inv_ep.inventory_service,
        "reports",
        AsyncMock(return_value={"summary": {}}),
    )
    monkeypatch.setattr(
        bulk_ep.bulk_import_billing_service,
        "resolve_salon",
        AsyncMock(return_value=SimpleNamespace(id="salon-1", tenant_id="salon-1", name="Test Salon")),
    )
    monkeypatch.setattr(
        bulk_ep.bulk_import_billing_service,
        "build_service_billing_template",
        AsyncMock(return_value=b"xlsx-template"),
    )
    monkeypatch.setattr(
        payroll_ep.payroll_service,
        "list_payroll",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        exp_ep.expense_service,
        "list_expenses",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        emp_ep.employee_service,
        "list_employees",
        AsyncMock(return_value=[]),
    )


class TestPinHashingAndValidation:
    def test_pin_hash_uses_salted_bcrypt_never_plaintext(self):
        h1 = hash_pin("4829")
        h2 = hash_pin("4829")
        assert h1 != "4829"
        assert h1 != h2
        assert h1.startswith("$2")
        assert verify_pin("4829", h1) is True
        assert verify_pin("0000", h1) is False

    def test_invalid_pin_formats_rejected(self, api_client):
        client, _ = api_client
        manager = make_fake_user(user_id="mgr-1", role=ROLE_SALON_MANAGER)
        _set_active_user(manager)

        for bad in ("123", "12345", "abcd", "12 4", ""):
            res = client.post(
                "/api/v1/profile/feature-lock/pin",
                json={"pin": bad, "confirm_pin": bad},
            )
            assert res.status_code == 422

        mismatch = client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "1234", "confirm_pin": "5678"},
        )
        assert mismatch.status_code == 422


class TestRoleEligibility:
    def test_ineligible_roles_cannot_configure_or_break_existing_flows(self, api_client):
        client, _ = api_client
        for role in (ROLE_EMPLOYEE, ROLE_SALON_ADMIN, ROLE_SUPER_ADMIN):
            user = make_fake_user(user_id=f"user-{role}", role=role)
            _set_active_user(user)

            status_res = client.get("/api/v1/profile/feature-lock")
            assert status_res.status_code == 200
            assert status_res.json()["data"]["is_eligible"] is False

            pin_res = client.post(
                "/api/v1/profile/feature-lock/pin",
                json={"pin": "1234", "confirm_pin": "1234"},
            )
            assert pin_res.status_code == 403


class TestFeatureLockEndToEndScenarios:
    def test_scenarios_1_to_6_setup_prompt_grant_and_direct_api_denial(
        self, api_client, monkeypatch, caplog
    ):
        client, store = api_client
        _mock_protected_backends(monkeypatch)
        manager = make_fake_user(user_id="mgr-1", role=ROLE_SALON_MANAGER)
        _set_active_user(manager)

        with caplog.at_level(logging.DEBUG):
            # Scenario 10: User without a configured PIN cannot enable feature locking
            enable_no_pin = client.put(
                "/api/v1/profile/feature-lock/settings",
                json={"is_enabled": True, "locked_features": ["billing"]},
            )
            assert enable_no_pin.status_code == 400

            # Scenario 1: Manager sets a PIN and locks Billing
            set_pin_res = client.post(
                "/api/v1/profile/feature-lock/pin",
                json={"pin": "4829", "confirm_pin": "4829"},
            )
            assert set_pin_res.status_code == 200
            assert set_pin_res.json()["data"]["has_pin"] is True
            assert "4829" not in set_pin_res.text
            assert "pin_hash" not in set_pin_res.text
            assert store["mgr-1"].pin_hash != "4829"

            lock_res = client.put(
                "/api/v1/profile/feature-lock/settings",
                json={"is_enabled": True, "locked_features": ["billing"]},
            )
            assert lock_res.status_code == 200
            assert lock_res.json()["data"]["is_enabled"] is True
            assert lock_res.json()["data"]["locked_features"] == ["billing"]

            # Scenarios 5 & 6: Direct API request to Billing without verification or with bogus token -> 403
            denied_res = client.get("/api/v1/appointments/services")
            assert denied_res.status_code == 403
            assert denied_res.json()["data"]["error_code"] == "FEATURE_LOCKED"
            assert denied_res.json()["data"]["feature_key"] == "billing"

            forged_res = client.get(
                "/api/v1/appointments/services",
                headers={
                    FEATURE_LOCK_TOKEN_HEADER: "tampered.jwt.token",
                    "X-Is-Pin-Verified": "true",
                },
            )
            assert forged_res.status_code == 403

            # Scenario 4: Incorrect PIN denies access
            wrong_pin_res = client.post(
                "/api/v1/profile/feature-lock/verify",
                json={"pin": "0000", "feature_key": "billing"},
            )
            assert wrong_pin_res.status_code == 403
            assert wrong_pin_res.json()["message"] == "Incorrect PIN. Please try again."
            assert FEATURE_LOCK_TOKEN_HEADER not in wrong_pin_res.headers

            # Scenarios 2 & 3: Correct PIN issues scoped verification token ONLY in response header
            verify_res = client.post(
                "/api/v1/profile/feature-lock/verify",
                json={"pin": "4829", "feature_key": "billing"},
            )
            assert verify_res.status_code == 200
            token = verify_res.headers.get(FEATURE_LOCK_TOKEN_HEADER)
            assert token and len(token) > 20
            # Never expose token or pin_hash in JSON body
            body_dump = json.dumps(verify_res.json())
            assert token not in body_dump
            assert "4829" not in body_dump
            assert "pin_hash" not in body_dump

            # Correct scoped token grants access to Billing endpoint
            allowed_res = client.get(
                "/api/v1/appointments/services",
                headers={FEATURE_LOCK_TOKEN_HEADER: token},
            )
            assert allowed_res.status_code == 200

            # Never expose raw PIN or verification token in application logs
            assert "4829" not in caplog.text
            assert token not in caplog.text

    def test_scenario_7_independent_manager_and_salon_owner_configs(
        self, api_client, monkeypatch
    ):
        client, store = api_client
        _mock_protected_backends(monkeypatch)

        manager = make_fake_user(user_id="mgr-1", role=ROLE_SALON_MANAGER, tenant_id="salon-1")
        owner = make_fake_user(user_id="owner-1", role=ROLE_SALON_OWNER, tenant_id="salon-1")

        # Manager sets PIN 1111 and locks employees + billing_expenses
        _set_active_user(manager)
        assert client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "1111", "confirm_pin": "1111"},
        ).status_code == 200
        assert client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["employees", "billing_expenses"]},
        ).status_code == 200

        # Salon Owner sets PIN 9999 and locks billing_bills + my_earnings
        _set_active_user(owner)
        assert client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "9999", "confirm_pin": "9999"},
        ).status_code == 200
        assert client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["billing_bills", "my_earnings"]},
        ).status_code == 200

        # Manager configuration remained intact and isolated
        assert store["mgr-1"].locked_features == ["billing_expenses", "employees"]
        assert store["owner-1"].locked_features == ["billing_bills", "my_earnings"]

        # Salon Owner verifies PIN for billing_bills -> cannot unlock Manager's employees or even cross-account
        verify_owner = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "9999", "feature_key": "billing_bills"},
        )
        owner_token = verify_owner.headers[FEATURE_LOCK_TOKEN_HEADER]
        assert client.get(
            "/api/v1/billing/bulk-upload/templates/service?salon_id=salon-1",
            headers={FEATURE_LOCK_TOKEN_HEADER: owner_token},
        ).status_code == 200

        # Owner has NOT locked employees -> accessible to Owner normally
        assert client.get("/api/v1/employees").status_code == 200

        # Manager attempts to reuse Owner's token or access employees -> strictly 403
        _set_active_user(manager)
        assert client.get(
            "/api/v1/employees",
            headers={FEATURE_LOCK_TOKEN_HEADER: owner_token},
        ).status_code == 403

        # Manager verifies Manager's OWN PIN -> can unlock employees, still denied on unverified billing_expenses
        verify_mgr = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "1111", "feature_key": "employees"},
        )
        mgr_token = verify_mgr.headers[FEATURE_LOCK_TOKEN_HEADER]
        assert client.get(
            "/api/v1/employees",
            headers={FEATURE_LOCK_TOKEN_HEADER: mgr_token},
        ).status_code == 200
        assert client.get(
            "/api/v1/expenses",
            headers={FEATURE_LOCK_TOKEN_HEADER: mgr_token},
        ).status_code == 403

    def test_scenario_8_disable_feature_lock_restores_normal_access(
        self, api_client, monkeypatch
    ):
        client, _ = api_client
        _mock_protected_backends(monkeypatch)
        owner = make_fake_user(user_id="owner-2", role=ROLE_SALON_OWNER)
        _set_active_user(owner)

        client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "2468", "confirm_pin": "2468"},
        )
        client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["billing_bills", "billing_expenses"]},
        )
        assert client.get("/api/v1/billing/bills").status_code == 403
        assert client.get("/api/v1/expenses").status_code == 403

        # Unlock only billing_bills by removing it from locked_features
        client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"locked_features": ["billing_expenses"]},
        )
        assert client.get("/api/v1/billing/bulk-upload/templates/service?salon_id=salon-1").status_code == 200
        assert client.get("/api/v1/expenses").status_code == 403

        # Disable feature lock completely -> expenses accessible normally
        client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": False},
        )
        assert client.get("/api/v1/expenses/categories").status_code == 200

    def test_scenario_9_change_pin_invalidates_old_pin_and_existing_tokens(
        self, api_client, monkeypatch
    ):
        client, _ = api_client
        _mock_protected_backends(monkeypatch)
        manager = make_fake_user(user_id="mgr-9", role=ROLE_SALON_MANAGER)
        _set_active_user(manager)

        client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "1357", "confirm_pin": "1357"},
        )
        client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["dashboard"]},
        )

        verify_res = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "1357", "feature_key": "dashboard"},
        )
        old_token = verify_res.headers[FEATURE_LOCK_TOKEN_HEADER]
        assert client.get(
            "/api/v1/dashboard",
            headers={FEATURE_LOCK_TOKEN_HEADER: old_token},
        ).status_code == 200

        # Wrong current PIN rejected
        bad_change = client.put(
            "/api/v1/profile/feature-lock/pin",
            json={"current_pin": "0000", "new_pin": "8642", "confirm_pin": "8642"},
        )
        assert bad_change.status_code == 403

        # Correct current PIN updates PIN and revokes active tokens
        ok_change = client.put(
            "/api/v1/profile/feature-lock/pin",
            json={"current_pin": "1357", "new_pin": "8642", "confirm_pin": "8642"},
        )
        assert ok_change.status_code == 200

        # Old token must no longer work
        assert client.get(
            "/api/v1/dashboard",
            headers={FEATURE_LOCK_TOKEN_HEADER: old_token},
        ).status_code == 403

        # Old PIN must no longer verify
        assert client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "1357", "feature_key": "dashboard"},
        ).status_code == 403

        # New PIN works and unlocks Dashboard
        new_verify = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "8642", "feature_key": "dashboard"},
        )
        assert new_verify.status_code == 200
        new_token = new_verify.headers[FEATURE_LOCK_TOKEN_HEADER]
        assert client.get(
            "/api/v1/dashboard",
            headers={FEATURE_LOCK_TOKEN_HEADER: new_token},
        ).status_code == 200

    def test_scenario_11_parent_module_lock_blocks_all_child_pages(
        self, api_client, monkeypatch
    ):
        client, _ = api_client
        _mock_protected_backends(monkeypatch)
        owner = make_fake_user(user_id="owner-parent", role=ROLE_SALON_OWNER)
        _set_active_user(owner)

        client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "5555", "confirm_pin": "5555"},
        )
        # Lock ONLY parent modules products_inventory and billing_finance
        settings_res = client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["products_inventory", "billing_finance"]},
        )
        effective = settings_res.json()["data"]["effective_locked_features"]
        assert "inventory_stocks" in effective
        assert "inventory_reports" in effective
        assert "billing_bills" in effective
        assert "billing_payroll" in effective
        assert "billing_expenses" in effective

        # Direct child endpoints rejected without verification
        assert client.get("/api/v1/inventory/stocks?salon_id=s1").status_code == 403
        assert client.get("/api/v1/inventory/reports?salon_id=s1").status_code == 403
        assert client.get("/api/v1/billing/bills").status_code == 403
        assert client.get("/api/v1/payroll").status_code == 403
        assert client.get("/api/v1/expenses").status_code == 403

        # Verifying child inventory_stocks ONLY grants inventory_stocks, NOT inventory_reports
        child_verify = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "5555", "feature_key": "inventory_stocks"},
        )
        assert child_verify.status_code == 200
        child_token = child_verify.headers[FEATURE_LOCK_TOKEN_HEADER]
        assert client.get(
            "/api/v1/inventory/stocks?salon_id=s1",
            headers={FEATURE_LOCK_TOKEN_HEADER: child_token},
        ).status_code == 200
        assert client.get(
            "/api/v1/inventory/reports?salon_id=s1",
            headers={FEATURE_LOCK_TOKEN_HEADER: child_token},
        ).status_code == 403

    def test_scenario_12_logout_and_account_switch_invalidate_tokens(
        self, api_client, monkeypatch
    ):
        client, _ = api_client
        _mock_protected_backends(monkeypatch)
        owner = make_fake_user(user_id="owner-logout", role=ROLE_SALON_OWNER, refresh_token_version=1)
        _set_active_user(owner)

        client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "3210", "confirm_pin": "3210"},
        )
        client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["billing_bills"]},
        )

        token = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "3210", "feature_key": "billing_bills"},
        ).headers[FEATURE_LOCK_TOKEN_HEADER]
        assert client.get(
            "/api/v1/billing/bulk-upload/templates/service?salon_id=salon-1",
            headers={FEATURE_LOCK_TOKEN_HEADER: token},
        ).status_code == 200

        # Logout invalidates auth session + all feature-lock tokens
        logout_res = client.post("/api/v1/auth/logout", json={"refresh_token": ""})
        assert logout_res.status_code == 200

        # Token must be rejected even if user later logs back in
        assert client.get(
            "/api/v1/billing/bulk-upload/templates/service?salon_id=salon-1",
            headers={FEATURE_LOCK_TOKEN_HEADER: token},
        ).status_code == 403

    def test_scenario_13_expired_token_rejected(self, api_client, monkeypatch):
        client, store = api_client
        _mock_protected_backends(monkeypatch)
        manager = make_fake_user(user_id="mgr-exp", role=ROLE_SALON_MANAGER)
        _set_active_user(manager)

        client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "7777", "confirm_pin": "7777"},
        )
        client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["dashboard"]},
        )

        cfg = store["mgr-exp"]
        expired_token = create_feature_lock_token(
            jti="expired-jti",
            user_id="mgr-exp",
            tenant_id="salon-1",
            role=ROLE_SALON_MANAGER,
            feature_key="dashboard",
            allowed_features=["dashboard"],
            pin_version=cfg.pin_version,
            token_version=cfg.token_version,
            auth_session_version=manager.refresh_token_version,
            expires_seconds=-10,
        )
        res = client.get(
            "/api/v1/dashboard",
            headers={FEATURE_LOCK_TOKEN_HEADER: expired_token},
        )
        assert res.status_code == 403

    def test_scenario_14_rate_limiting_and_lockout_on_wrong_attempts(
        self, api_client
    ):
        client, _ = api_client
        manager = make_fake_user(user_id="mgr-rate", role=ROLE_SALON_MANAGER)
        _set_active_user(manager)

        client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "4321", "confirm_pin": "4321"},
        )
        client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["dashboard"]},
        )

        # Attempts 1..4 -> 403 Incorrect PIN
        for _ in range(4):
            bad = client.post(
                "/api/v1/profile/feature-lock/verify",
                json={"pin": "0000", "feature_key": "dashboard"},
            )
            assert bad.status_code == 403
            assert bad.json()["message"] == "Incorrect PIN. Please try again."

        # 5th wrong attempt triggers temporary lockout -> 429
        fifth = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "0000", "feature_key": "dashboard"},
        )
        assert fifth.status_code == 429

        # Even valid PIN is blocked while temporary lockout is active
        blocked_valid = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "4321", "feature_key": "dashboard"},
        )
        assert blocked_valid.status_code == 429
        assert "retry_after_seconds" in blocked_valid.json()["data"]

    def test_legacy_manager_alias_and_cross_tenant_token_rejected(
        self, api_client, monkeypatch
    ):
        client, store = api_client
        _mock_protected_backends(monkeypatch)
        legacy_mgr = make_fake_user(user_id="mgr-legacy", role="manager", tenant_id="salon-a")
        _set_active_user(legacy_mgr)

        assert client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "6543", "confirm_pin": "6543"},
        ).status_code == 200
        assert client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["dashboard"]},
        ).status_code == 200

        token = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "6543", "feature_key": "dashboard"},
        ).headers[FEATURE_LOCK_TOKEN_HEADER]
        assert client.get(
            "/api/v1/dashboard",
            headers={FEATURE_LOCK_TOKEN_HEADER: token},
        ).status_code == 200

        # Same user context switched to a different tenant must reject the prior token
        other_tenant_mgr = make_fake_user(
            user_id="mgr-legacy",
            role="manager",
            tenant_id="salon-b",
            refresh_token_version=legacy_mgr.refresh_token_version,
        )
        _set_active_user(other_tenant_mgr)
        store["mgr-legacy"].tenant_id = "salon-b"
        assert client.get(
            "/api/v1/dashboard",
            headers={FEATURE_LOCK_TOKEN_HEADER: token},
        ).status_code == 403

    def test_revoke_endpoint_catalog_scoping_and_cors_header(
        self, api_client, monkeypatch
    ):
        client, _ = api_client
        _mock_protected_backends(monkeypatch)
        manager = make_fake_user(user_id="mgr-revoke", role=ROLE_SALON_MANAGER)
        _set_active_user(manager)

        client.post(
            "/api/v1/profile/feature-lock/pin",
            json={"pin": "2580", "confirm_pin": "2580"},
        )
        # Manager cannot lock owner-only features like roles_permissions
        disallowed_res = client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["roles_permissions"]},
        )
        assert disallowed_res.status_code == 403

        client.put(
            "/api/v1/profile/feature-lock/settings",
            json={"is_enabled": True, "locked_features": ["dashboard"]},
        )
        verify_res = client.post(
            "/api/v1/profile/feature-lock/verify",
            json={"pin": "2580", "feature_key": "dashboard"},
            headers={"Origin": "http://localhost:5173"},
        )
        assert verify_res.status_code == 200
        exposed = verify_res.headers.get("access-control-expose-headers", "")
        assert "X-Feature-Lock-Token" in exposed
        token = verify_res.headers[FEATURE_LOCK_TOKEN_HEADER]

        assert client.get(
            "/api/v1/dashboard",
            headers={FEATURE_LOCK_TOKEN_HEADER: token},
        ).status_code == 200

        # Explicit revoke (simulating user navigating away from protected page) invalidates token
        revoke_res = client.post(
            "/api/v1/profile/feature-lock/revoke",
            json={"revoke_all": False},
            headers={FEATURE_LOCK_TOKEN_HEADER: token},
        )
        assert revoke_res.status_code == 200
        assert client.get(
            "/api/v1/dashboard",
            headers={FEATURE_LOCK_TOKEN_HEADER: token},
        ).status_code == 403

    def test_stalled_redis_times_out_cleanly_and_preserves_db_lockout(
        self, api_client, monkeypatch
    ):
        import asyncio
        from datetime import timedelta
        from app.utils.timezone import now_utc

        client, store = api_client
        owner = make_fake_user(user_id="owner-redis-stall", role=ROLE_SALON_OWNER)
        _set_active_user(owner)

        store["owner-redis-stall"] = FakeFeatureLockConfig(
            user_id="owner-redis-stall",
            tenant_id="salon-1",
            role=ROLE_SALON_OWNER,
            pin_hash=hash_pin("1234"),
            is_enabled=True,
            locked_features=["dashboard"],
            locked_until=now_utc() + timedelta(minutes=3),
        )

        class HangingRedis:
            async def ttl(self, _key: str) -> int:
                await asyncio.sleep(5)
                return 0

            async def get(self, _key: str):
                await asyncio.sleep(5)
                return None

        monkeypatch.setattr(fl_module, "REDIS_OP_TIMEOUT_SECONDS", 0.05)
        monkeypatch.setattr(
            fl_module,
            "redis_client",
            SimpleNamespace(is_initialized=True, redis=HangingRedis()),
        )

        res = client.get("/api/v1/profile/feature-lock")
        assert res.status_code == 200
        payload = res.json()["data"]
        assert payload["is_enabled"] is True
        assert payload["lockout_remaining_seconds"] > 0

