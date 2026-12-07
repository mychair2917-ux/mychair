import { ROLES, ROUTE_PATHS } from '../constants';
import {
  BILLING_PERMISSION_KEYS,
  MODULES,
  ModuleKey,
  PermissionMap,
  canAccessModule,
  normalizeRole,
} from './rbac';

export interface FeatureLockCatalogItem {
  key: string;
  label: string;
  description: string;
  category?: string;
  children?: FeatureLockCatalogItem[];
}

export const DEFAULT_FEATURE_LOCK_CATALOG: FeatureLockCatalogItem[] = [
  {
    key: 'dashboard',
    label: 'Dashboard',
    description: 'Overview KPIs, sales summary, and daily salon activity.',
    category: 'Core',
  },
  {
    key: 'appointments',
    label: 'Appointments',
    description: "Today's appointment register, quick scheduling, and calendar.",
    category: 'Operations',
  },
  {
    key: 'billing',
    label: 'Billing (POS)',
    description: 'Point-of-sale checkout, front-desk billing, and appointment billing.',
    category: 'Operations',
  },
  {
    key: 'billing_finance',
    label: 'Billing & Finance',
    description: 'History & billing, payroll processing, and business expenses.',
    category: 'Finance & Reports',
    children: [
      {
        key: 'billing_bills',
        label: 'History and Billing',
        description: 'Invoice history, payments, refunds, and bulk billing imports.',
      },
      {
        key: 'billing_payroll',
        label: 'Payroll',
        description: 'Salary structures, monthly payroll generation, and salary slips.',
      },
      {
        key: 'billing_expenses',
        label: 'Expenses',
        description: 'Expense entries, categories, payment modes, and receipts.',
      },
    ],
  },
  {
    key: 'my_earnings',
    label: 'My Earnings & Reports',
    description: 'Personal commission wallet, salon revenue reports, and transactions.',
    category: 'Finance & Reports',
  },
  {
    key: 'customer_analytics',
    label: 'Customers & Analytics',
    description: 'Customer profiles, retention analytics, membership, and rewards.',
    category: 'Clients',
    children: [
      {
        key: 'customer_analytics_overview',
        label: 'Analytics Overview',
        description: 'Customer KPIs, retention trends, and loyalty insights.',
      },
      {
        key: 'customer_analytics_customers',
        label: 'Customers',
        description: 'Customer directory, profiles, memberships, and bulk import.',
      },
      {
        key: 'customer_analytics_membership',
        label: 'Membership Settings',
        description: 'Default salon membership duration configurations.',
      },
      {
        key: 'customer_analytics_rewards',
        label: 'Reward Settings',
        description: 'Reward point toggle, default points, and bill segments.',
      },
    ],
  },
  {
    key: 'salon_management',
    label: 'Salon Management',
    description: 'Staff management, services catalog, and products & inventory.',
    category: 'Salon & Inventory',
    children: [
      {
        key: 'employees',
        label: 'Staff Management',
        description: 'Employee directory, profile updates, status, and password resets.',
      },
      {
        key: 'services',
        label: 'Manage Salon (Services)',
        description: 'Salon services catalog, pricing, and member pricing.',
      },
      {
        key: 'products_inventory',
        label: 'Products & Inventory',
        description: 'Stock management, purchase entries, usage & sales, products, and reports.',
        children: [
          {
            key: 'inventory_overview',
            label: 'Inventory Overview',
            description: 'Stock valuation, low-stock alerts, and usage trends.',
          },
          {
            key: 'inventory_stocks',
            label: 'Stock Management',
            description: 'Current stock balances, restocking, and reconciliation.',
          },
          {
            key: 'inventory_purchase',
            label: 'Purchase Entry',
            description: 'Record product purchases, cost pricing, and bill uploads.',
          },
          {
            key: 'inventory_usage',
            label: 'Usage & Sales',
            description: 'Record internal product consumption and retail sales.',
          },
          {
            key: 'inventory_products',
            label: 'Products',
            description: 'Salon product catalog and brand configurations.',
          },
          {
            key: 'inventory_reports',
            label: 'Inventory Reports',
            description: 'Detailed inventory movement and valuation reports.',
          },
        ],
      },
    ],
  },
  {
    key: 'attendance',
    label: 'Attendance',
    description: 'Check-in/check-out records, attendance logs, and branch attendance.',
    category: 'Staff & HR',
  },
  {
    key: 'leave',
    label: 'Leave Management',
    description: 'Leave applications, pending leave requests, and approvals.',
    category: 'Staff & HR',
  },
  {
    key: 'invite',
    label: 'Invite Staff',
    description: 'Send invitations to managers and staff and manage pending invites.',
    category: 'Staff & HR',
  },
  {
    key: 'notifications_communication',
    label: 'Notifications & Communication',
    description: 'Notifications inbox, campaigns, templates, and business alerts.',
    category: 'Communication',
  },
  {
    key: 'settings',
    label: 'Settings',
    description: 'WhatsApp integration, attendance GPS location, and salon settings.',
    category: 'Administration',
  },
  {
    key: 'roles_permissions',
    label: 'Role & Permissions',
    description: 'Role permission templates and individual staff overrides.',
    category: 'Administration',
  },
  {
    key: 'subscription_management',
    label: 'Subscription Management',
    description: 'Salon subscription plan details, expiry, and billing history.',
    category: 'Administration',
  },
];

const PARENT_MAP: Record<string, string | null> = {};
const CHILDREN_MAP: Record<string, string[]> = {};
const LABEL_MAP: Record<string, string> = {};

function indexCatalog(nodes: FeatureLockCatalogItem[], parentKey: string | null) {
  for (const node of nodes) {
    PARENT_MAP[node.key] = parentKey;
    LABEL_MAP[node.key] = node.label;
    CHILDREN_MAP[node.key] = (node.children ?? []).map((c) => c.key);
    if (node.children?.length) {
      indexCatalog(node.children, node.key);
    }
  }
}

indexCatalog(DEFAULT_FEATURE_LOCK_CATALOG, null);

export function isFeatureLockEligibleRole(role: string | undefined): boolean {
  const normalized = normalizeRole(role);
  return normalized === ROLES.SALON_OWNER || normalized === ROLES.SALON_MANAGER;
}

export function getFeatureLabel(featureKey: string): string {
  return LABEL_MAP[featureKey] ?? featureKey.replace(/_/g, ' ');
}

export function getFeatureAncestors(featureKey: string): string[] {
  const ancestors: string[] = [];
  let current = PARENT_MAP[featureKey] ?? null;
  while (current) {
    ancestors.push(current);
    current = PARENT_MAP[current] ?? null;
  }
  return ancestors;
}

export function getFeatureDescendants(featureKey: string): string[] {
  const descendants: string[] = [];
  const stack = [...(CHILDREN_MAP[featureKey] ?? [])];
  while (stack.length > 0) {
    const child = stack.shift()!;
    descendants.push(child);
    const grandChildren = CHILDREN_MAP[child] ?? [];
    if (grandChildren.length > 0) {
      stack.unshift(...grandChildren);
    }
  }
  return descendants;
}

export function isFeatureEffectivelyLocked(
  featureKey: string | null | undefined,
  isEnabled: boolean,
  lockedFeatures: readonly string[]
): boolean {
  if (!featureKey || !isEnabled) return false;
  const lockedSet = new Set(lockedFeatures);
  if (lockedSet.has(featureKey)) return true;
  return getFeatureAncestors(featureKey).some((ancestor) => lockedSet.has(ancestor));
}

export function isSidebarItemLocked(
  moduleKey: ModuleKey,
  permissionKey: string | undefined,
  isEnabled: boolean,
  lockedFeatures: readonly string[]
): boolean {
  if (!isEnabled) return false;
  const featureKey = permissionKey || moduleToFeatureLockKey(moduleKey);
  if (!featureKey) return false;
  return isFeatureEffectivelyLocked(featureKey, isEnabled, lockedFeatures);
}

export function moduleToFeatureLockKey(moduleKey: ModuleKey): string | null {
  switch (moduleKey) {
    case MODULES.DASHBOARD:
      return 'dashboard';
    case MODULES.APPOINTMENTS:
      return 'billing';
    case MODULES.APPOINTMENT_REGISTER:
      return 'appointments';
    case MODULES.MY_EARNINGS:
      return 'my_earnings';
    case MODULES.SALON_MANAGEMENT:
      return 'salon_management';
    case MODULES.EMPLOYEES:
      return 'employees';
    case MODULES.SERVICES:
      return 'services';
    case MODULES.PRODUCTS_INVENTORY:
      return 'products_inventory';
    case MODULES.BILLING_FINANCE:
      return 'billing_finance';
    case MODULES.CUSTOMER_ANALYTICS:
      return 'customer_analytics';
    case MODULES.ATTENDANCE:
      return 'attendance';
    case MODULES.LEAVE:
      return 'leave';
    case MODULES.INVITE:
      return 'invite';
    case MODULES.NOTIFICATIONS_COMMUNICATION:
      return 'notifications_communication';
    case MODULES.ROLES_PERMISSIONS:
      return 'roles_permissions';
    case MODULES.SUBSCRIPTION_MANAGEMENT:
      return 'subscription_management';
    case MODULES.SETTINGS:
      return 'settings';
    case MODULES.PROFILE:
    default:
      return null;
  }
}

export function resolveRouteFeatureKey(pathname: string, moduleKey?: ModuleKey): string | null {
  const cleanPath = pathname.replace(/\/+$/, '');
  if (cleanPath.endsWith(`/${ROUTE_PATHS.PROFILE}`)) {
    return null;
  }

  if (cleanPath.includes(`/${ROUTE_PATHS.BILLING_FINANCE}/bills`)) {
    return 'billing_bills';
  }
  if (cleanPath.includes(`/${ROUTE_PATHS.BILLING_FINANCE}/tips`)) {
    return 'billing_bills';
  }
  if (cleanPath.includes(`/${ROUTE_PATHS.BILLING_FINANCE}/payroll`)) {
    return 'billing_payroll';
  }
  if (cleanPath.includes(`/${ROUTE_PATHS.BILLING_FINANCE}/expenses`)) {
    return 'billing_expenses';
  }
  if (cleanPath.endsWith(`/${ROUTE_PATHS.BILLING_FINANCE}`)) {
    return 'billing_bills';
  }
  if (cleanPath.endsWith(`/${ROUTE_PATHS.SALON_INVITE}`) || cleanPath.endsWith(`/${ROUTE_PATHS.ORG_INVITE}`)) {
    return 'invite';
  }

  if (moduleKey) {
    return moduleToFeatureLockKey(moduleKey);
  }

  return null;
}

export function resolveFeatureKeysForApiUrl(rawUrl: string): string[] {
  const pathOnly = rawUrl.split('?')[0];

  // Never lock bootstrap / auth / profile endpoints
  if (
    pathOnly.startsWith('/auth/') ||
    pathOnly.startsWith('/profile') ||
    pathOnly === '/permissions/me' ||
    pathOnly === '/subscriptions/me/status' ||
    pathOnly.startsWith('/salon-owner/')
  ) {
    return [];
  }

  if (pathOnly.startsWith('/dashboard')) return ['dashboard'];

  if (
    pathOnly === '/appointments/clients' ||
    pathOnly === '/appointments/clients/generate-id' ||
    pathOnly === '/appointments/clients/check-phone'
  ) {
    return ['billing', 'appointments'];
  }

  if (
    pathOnly === '/appointments/today' ||
    pathOnly === '/appointments/quick' ||
    pathOnly === '/appointments/calendar' ||
    pathOnly === '/appointments/' ||
    /^\/appointments\/[^/]+\/status$/.test(pathOnly)
  ) {
    return ['appointments'];
  }

  if (pathOnly.startsWith('/appointments')) return ['billing'];
  if (pathOnly.startsWith('/billing')) return ['billing_bills'];
  if (pathOnly.startsWith('/payroll')) return ['billing_payroll'];
  if (pathOnly.startsWith('/expenses')) return ['billing_expenses'];
  if (pathOnly.startsWith('/my-earnings')) return ['my_earnings'];
  if (pathOnly.startsWith('/customer-analytics')) return ['customer_analytics_overview'];
  if (pathOnly.startsWith('/customers') || pathOnly.startsWith('/clients')) {
    return ['customer_analytics_customers'];
  }
  if (pathOnly.startsWith('/membership-settings')) return ['customer_analytics_membership'];
  if (pathOnly.startsWith('/reward-settings')) return ['customer_analytics_rewards'];
  if (pathOnly.startsWith('/employees') || pathOnly.startsWith('/users')) return ['employees'];
  if (pathOnly === '/services' || pathOnly.startsWith('/salon-services')) return ['services'];
  if (pathOnly === '/inventory/overview') return ['inventory_overview'];
  if (pathOnly === '/inventory/purchase') return ['inventory_purchase'];
  if (pathOnly === '/inventory/use') return ['inventory_usage'];
  if (pathOnly === '/inventory/reports') return ['inventory_reports'];
  if (pathOnly.startsWith('/inventory')) return ['inventory_stocks'];
  if (
    pathOnly === '/products' ||
    pathOnly.startsWith('/salon-products') ||
    pathOnly.startsWith('/brands')
  ) {
    return ['inventory_products'];
  }
  if (pathOnly.startsWith('/attendance')) return ['attendance'];
  if (pathOnly.startsWith('/leave')) return ['leave'];
  if (pathOnly.startsWith('/invites') || pathOnly.startsWith('/invitations')) return ['invite'];
  if (pathOnly.startsWith('/notifications')) return ['notifications_communication'];
  if (pathOnly.startsWith('/whatsapp')) return ['settings'];
  if (pathOnly.startsWith('/permissions')) return ['roles_permissions'];
  if (pathOnly.startsWith('/subscriptions/plans') || pathOnly === '/subscriptions/me') {
    return ['subscription_management'];
  }

  return [];
}

export const FEATURE_LOCK_CACHE_TAGS: Record<string, string[]> = {
  dashboard: ['Dashboard'],
  appointments: ['Appointments'],
  billing: ['Appointments', 'AppointmentClients'],
  billing_finance: ['Bills', 'Payroll', 'SalaryStructure', 'PayrollHistory', 'Expenses'],
  billing_bills: ['Bills'],
  billing_payroll: ['Payroll', 'SalaryStructure', 'PayrollHistory'],
  billing_expenses: ['Expenses'],
  my_earnings: ['MyEarnings'],
  customer_analytics: ['CustomerAnalytics', 'Customers', 'MembershipSettings', 'RewardSettings'],
  customer_analytics_overview: ['CustomerAnalytics'],
  customer_analytics_customers: ['Customers'],
  customer_analytics_membership: ['MembershipSettings'],
  customer_analytics_rewards: ['RewardSettings'],
  salon_management: [
    'Employees',
    'MasterServices',
    'SalonServices',
    'MasterProducts',
    'SalonProducts',
    'Brands',
    'Inventory',
  ],
  employees: ['Employees'],
  services: ['MasterServices', 'SalonServices'],
  products_inventory: ['Inventory', 'MasterProducts', 'SalonProducts', 'Brands'],
  inventory_overview: ['Inventory'],
  inventory_stocks: ['Inventory'],
  inventory_purchase: ['Inventory'],
  inventory_usage: ['Inventory'],
  inventory_products: ['MasterProducts', 'SalonProducts', 'Brands'],
  inventory_reports: ['Inventory'],
  attendance: ['Attendance', 'BranchLocation'],
  leave: ['Leave'],
  invite: ['Invites'],
  notifications_communication: [
    'Notifications',
    'NotificationPreferences',
    'NotificationTemplates',
    'CommunicationCampaigns',
    'CommunicationLogs',
    'BusinessAlerts',
  ],
  settings: ['WhatsAppStatus', 'WhatsAppLogs', 'BranchLocation', 'MembershipSettings'],
  roles_permissions: ['Permissions'],
  subscription_management: ['Subscriptions'],
};

export function collectTagsForFeatures(featureKeys: string[]): string[] {
  const tags = new Set<string>();
  for (const key of featureKeys) {
    (FEATURE_LOCK_CACHE_TAGS[key] ?? []).forEach((t) => tags.add(t));
    getFeatureDescendants(key).forEach((desc) => {
      (FEATURE_LOCK_CACHE_TAGS[desc] ?? []).forEach((t) => tags.add(t));
    });
  }
  return Array.from(tags);
}

const FEATURE_TO_RBAC_CHECK: Record<
  string,
  { module?: ModuleKey; permissionKey?: string }
> = {
  dashboard: { module: MODULES.DASHBOARD },
  appointments: { module: MODULES.APPOINTMENT_REGISTER },
  billing: { module: MODULES.APPOINTMENTS },
  billing_finance: { module: MODULES.BILLING_FINANCE },
  billing_bills: { module: MODULES.BILLING_FINANCE, permissionKey: BILLING_PERMISSION_KEYS.BILLS },
  billing_payroll: { module: MODULES.BILLING_FINANCE, permissionKey: BILLING_PERMISSION_KEYS.PAYROLL },
  billing_expenses: { module: MODULES.BILLING_FINANCE, permissionKey: BILLING_PERMISSION_KEYS.EXPENSES },
  my_earnings: { module: MODULES.MY_EARNINGS },
  customer_analytics: { module: MODULES.CUSTOMER_ANALYTICS },
  customer_analytics_overview: { module: MODULES.CUSTOMER_ANALYTICS },
  customer_analytics_customers: { module: MODULES.CUSTOMER_ANALYTICS },
  customer_analytics_membership: { module: MODULES.CUSTOMER_ANALYTICS },
  customer_analytics_rewards: { module: MODULES.CUSTOMER_ANALYTICS },
  salon_management: { module: MODULES.SALON_MANAGEMENT },
  employees: { module: MODULES.EMPLOYEES },
  services: { module: MODULES.SERVICES },
  products_inventory: { module: MODULES.PRODUCTS_INVENTORY },
  inventory_overview: { module: MODULES.PRODUCTS_INVENTORY },
  inventory_stocks: { module: MODULES.PRODUCTS_INVENTORY },
  inventory_purchase: { module: MODULES.PRODUCTS_INVENTORY },
  inventory_usage: { module: MODULES.PRODUCTS_INVENTORY },
  inventory_products: { module: MODULES.PRODUCTS_INVENTORY },
  inventory_reports: { module: MODULES.PRODUCTS_INVENTORY },
  attendance: { module: MODULES.ATTENDANCE },
  leave: { module: MODULES.LEAVE },
  invite: { module: MODULES.INVITE },
  notifications_communication: { module: MODULES.NOTIFICATIONS_COMMUNICATION },
  settings: { module: MODULES.SETTINGS },
  roles_permissions: { module: MODULES.ROLES_PERMISSIONS },
  subscription_management: { module: MODULES.SUBSCRIPTION_MANAGEMENT },
};

export function isFeatureAccessibleToUser(
  featureKey: string,
  role: string | undefined,
  permissions?: PermissionMap | null,
  enabledFeatures?: string[] | null
): boolean {
  const mapping = FEATURE_TO_RBAC_CHECK[featureKey];
  if (!mapping) return true;
  if (mapping.permissionKey && permissions) {
    return Boolean(permissions[mapping.permissionKey]);
  }
  if (mapping.module) {
    return canAccessModule(role, mapping.module, permissions, enabledFeatures);
  }
  return true;
}

export function filterCatalogForUser(
  catalog: FeatureLockCatalogItem[],
  role: string | undefined,
  permissions?: PermissionMap | null,
  enabledFeatures?: string[] | null
): FeatureLockCatalogItem[] {
  return catalog
    .filter((item) => isFeatureAccessibleToUser(item.key, role, permissions, enabledFeatures))
    .map((item) => {
      if (!item.children?.length) return item;
      const children = filterCatalogForUser(item.children, role, permissions, enabledFeatures);
      return { ...item, children };
    })
    .filter((item) => !item.children || item.children.length > 0);
}
