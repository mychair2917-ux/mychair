"""
Centralized hierarchical catalog for the Custom Feature Lock System.
Defines all lockable modules and subpages, role eligibility, and parent-child inheritance.
"""

from __future__ import annotations

from typing import Any, Dict, FrozenSet, Iterable, List, Optional

from app.auth.rbac_config import ROLE_SALON_MANAGER, ROLE_SALON_OWNER, normalize_role

FEATURE_LOCK_ELIGIBLE_ROLES: FrozenSet[str] = frozenset(
    {ROLE_SALON_OWNER, ROLE_SALON_MANAGER}
)


def is_feature_lock_eligible_role(role: Optional[str]) -> bool:
    normalized = normalize_role(role)
    return bool(normalized and normalized in FEATURE_LOCK_ELIGIBLE_ROLES)


FEATURE_LOCK_CATALOG: List[Dict[str, Any]] = [
    {
        "key": "dashboard",
        "label": "Dashboard",
        "description": "Overview KPIs, sales summary, and daily salon activity.",
        "category": "Core",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
    },
    {
        "key": "appointments",
        "label": "Appointments",
        "description": "Today's appointment register, quick scheduling, and calendar.",
        "category": "Operations",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
    },
    {
        "key": "billing",
        "label": "Billing (POS)",
        "description": "Point-of-sale checkout, front-desk billing, and appointment billing.",
        "category": "Operations",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
    },
    {
        "key": "billing_finance",
        "label": "Billing & Finance",
        "description": "History & billing, payroll processing, and business expenses.",
        "category": "Finance & Reports",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
        "children": [
            {
                "key": "billing_bills",
                "label": "History and Billing",
                "description": "Invoice history, payments, refunds, and bulk billing imports.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
            },
            {
                "key": "billing_payroll",
                "label": "Payroll",
                "description": "Salary structures, monthly payroll generation, and salary slips.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
            },
            {
                "key": "billing_expenses",
                "label": "Expenses",
                "description": "Expense entries, categories, payment modes, and receipts.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
            },
        ],
    },
    {
        "key": "my_earnings",
        "label": "My Earnings & Reports",
        "description": "Personal commission wallet, salon revenue reports, and transactions.",
        "category": "Finance & Reports",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
    },
    {
        "key": "customer_analytics",
        "label": "Customers & Analytics",
        "description": "Customer profiles, retention analytics, membership, and rewards.",
        "category": "Clients",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
        "children": [
            {
                "key": "customer_analytics_overview",
                "label": "Analytics Overview",
                "description": "Customer KPIs, retention trends, and loyalty insights.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
            },
            {
                "key": "customer_analytics_customers",
                "label": "Customers",
                "description": "Customer directory, profiles, memberships, and bulk import.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
            },
            {
                "key": "customer_analytics_membership",
                "label": "Membership Settings",
                "description": "Default salon membership duration configurations.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
            },
            {
                "key": "customer_analytics_rewards",
                "label": "Reward Settings",
                "description": "Reward point toggle, default points, and bill segments.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
            },
        ],
    },
    {
        "key": "salon_management",
        "label": "Salon Management",
        "description": "Staff management, services catalog, and products & inventory.",
        "category": "Salon & Inventory",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
        "children": [
            {
                "key": "employees",
                "label": "Staff Management",
                "description": "Employee directory, profile updates, status, and password resets.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
            },
            {
                "key": "services",
                "label": "Manage Salon (Services)",
                "description": "Salon services catalog, pricing, and member pricing.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
            },
            {
                "key": "products_inventory",
                "label": "Products & Inventory",
                "description": "Stock management, purchase entries, usage & sales, products, and reports.",
                "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
                "children": [
                    {
                        "key": "inventory_overview",
                        "label": "Inventory Overview",
                        "description": "Stock valuation, low-stock alerts, and usage trends.",
                        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
                    },
                    {
                        "key": "inventory_stocks",
                        "label": "Stock Management",
                        "description": "Current stock balances, restocking, and reconciliation.",
                        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
                    },
                    {
                        "key": "inventory_purchase",
                        "label": "Purchase Entry",
                        "description": "Record product purchases, cost pricing, and bill uploads.",
                        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
                    },
                    {
                        "key": "inventory_usage",
                        "label": "Usage & Sales",
                        "description": "Record internal product consumption and retail sales.",
                        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
                    },
                    {
                        "key": "inventory_products",
                        "label": "Products",
                        "description": "Salon product catalog and brand configurations.",
                        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
                    },
                    {
                        "key": "inventory_reports",
                        "label": "Inventory Reports",
                        "description": "Detailed inventory movement and valuation reports.",
                        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
                    },
                ],
            },
        ],
    },
    {
        "key": "attendance",
        "label": "Attendance",
        "description": "Check-in/check-out records, attendance logs, and branch attendance.",
        "category": "Staff & HR",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
    },
    {
        "key": "leave",
        "label": "Leave Management",
        "description": "Leave applications, pending leave requests, and approvals.",
        "category": "Staff & HR",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
    },
    {
        "key": "invite",
        "label": "Invite Staff",
        "description": "Send invitations to managers and staff and manage pending invites.",
        "category": "Staff & HR",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
    },
    {
        "key": "notifications_communication",
        "label": "Notifications & Communication",
        "description": "Notifications inbox, campaigns, templates, and business alerts.",
        "category": "Communication",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
    },
    {
        "key": "settings",
        "label": "Settings",
        "description": "WhatsApp integration, attendance GPS location, and salon settings.",
        "category": "Administration",
        "roles": [ROLE_SALON_OWNER, ROLE_SALON_MANAGER],
    },
    {
        "key": "roles_permissions",
        "label": "Role & Permissions",
        "description": "Role permission templates and individual staff overrides.",
        "category": "Administration",
        "roles": [ROLE_SALON_OWNER],
    },
    {
        "key": "subscription_management",
        "label": "Subscription Management",
        "description": "Salon subscription plan details, expiry, and billing history.",
        "category": "Administration",
        "roles": [ROLE_SALON_OWNER],
    },
]


def _build_indexes():
    parent_map: Dict[str, Optional[str]] = {}
    children_map: Dict[str, List[str]] = {}
    meta_map: Dict[str, Dict[str, Any]] = {}
    ordered_keys: List[str] = []

    def _walk(nodes: List[Dict[str, Any]], parent_key: Optional[str]) -> None:
        for node in nodes:
            key = node["key"]
            ordered_keys.append(key)
            parent_map[key] = parent_key
            meta_map[key] = node
            children = node.get("children") or []
            children_map[key] = [child["key"] for child in children]
            if children:
                _walk(children, key)

    _walk(FEATURE_LOCK_CATALOG, None)
    return parent_map, children_map, meta_map, ordered_keys


FEATURE_PARENT_MAP, FEATURE_CHILDREN_MAP, FEATURE_META_MAP, ORDERED_FEATURE_LOCK_KEYS = _build_indexes()
ALL_FEATURE_LOCK_KEYS: FrozenSet[str] = frozenset(ORDERED_FEATURE_LOCK_KEYS)


def get_feature_ancestors(feature_key: str) -> List[str]:
    """Return all ancestor keys from immediate parent up to root."""
    ancestors: List[str] = []
    current = FEATURE_PARENT_MAP.get(feature_key)
    while current:
        ancestors.append(current)
        current = FEATURE_PARENT_MAP.get(current)
    return ancestors


def get_feature_descendants(feature_key: str) -> List[str]:
    """Return all recursive child keys under a parent feature."""
    descendants: List[str] = []
    stack = list(FEATURE_CHILDREN_MAP.get(feature_key, []))
    while stack:
        child = stack.pop(0)
        descendants.append(child)
        stack[0:0] = list(FEATURE_CHILDREN_MAP.get(child, []))
    return descendants


def is_feature_effectively_locked(
    feature_key: str,
    locked_features: Iterable[str],
) -> bool:
    """True when the feature itself OR any of its parent modules is locked."""
    locked_set = set(locked_features)
    if feature_key in locked_set:
        return True
    return any(ancestor in locked_set for ancestor in get_feature_ancestors(feature_key))


def expand_effective_locked_features(locked_features: Iterable[str]) -> List[str]:
    """Return all feature keys that are locked directly or by parent inheritance."""
    locked_set = {k for k in locked_features if k in ALL_FEATURE_LOCK_KEYS}
    effective = set(locked_set)
    for key in locked_set:
        effective.update(get_feature_descendants(key))
    return [key for key in ORDERED_FEATURE_LOCK_KEYS if key in effective]


def filter_catalog_for_role(role: Optional[str]) -> List[Dict[str, Any]]:
    """Return a clean deep-copied catalog filtered to modules relevant to the role."""
    normalized = normalize_role(role)
    if not normalized:
        return []

    def _filter_nodes(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for node in nodes:
            allowed_roles = node.get("roles") or []
            if normalized not in allowed_roles:
                continue
            item = {
                "key": node["key"],
                "label": node["label"],
                "description": node["description"],
                "category": node.get("category"),
            }
            children = node.get("children")
            if children:
                filtered_children = _filter_nodes(children)
                if filtered_children:
                    item["children"] = filtered_children
            result.append(item)
        return result

    return _filter_nodes(FEATURE_LOCK_CATALOG)
