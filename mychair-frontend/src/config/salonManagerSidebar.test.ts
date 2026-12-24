import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const frontendRoot = resolve(import.meta.dirname, '../..');

type RbacModule = typeof import('./rbac.ts');
type FeatureLockModule = typeof import('./featureLock.ts');

async function loadModules(): Promise<{
  rbac: RbacModule;
  featureLock: FeatureLockModule;
  cleanup: () => void;
}> {
  const dir = mkdtempSync(join(tmpdir(), 'manager-sidebar-test-'));
  const rbacOut = join(dir, 'rbac.mjs');
  const featureLockOut = join(dir, 'featureLock.mjs');

  const lucideStubPlugin = {
    name: 'stub-lucide',
    setup(b: import('esbuild').PluginBuild) {
      b.onResolve({ filter: /^lucide-react$/ }, () => ({
        path: 'lucide-react',
        namespace: 'stub-lucide',
      }));
      b.onLoad({ filter: /.*/, namespace: 'stub-lucide' }, () => ({
        contents: `export default new Proxy({}, { get: (_t, prop) => function Icon() { return prop; } });
export const Bell = () => 'Bell';
export const CalendarDays = () => 'CalendarDays';
export const ClipboardCheck = () => 'ClipboardCheck';
export const CreditCard = () => 'CreditCard';
export const HandCoins = () => 'HandCoins';
export const LayoutDashboard = () => 'LayoutDashboard';
export const LineChart = () => 'LineChart';
export const MailPlus = () => 'MailPlus';
export const Package = () => 'Package';
export const Palmtree = () => 'Palmtree';
export const ReceiptText = () => 'ReceiptText';
export const Shield = () => 'Shield';
export const Store = () => 'Store';
export const UserCog = () => 'UserCog';
export const Users = () => 'Users';
export const Wallet = () => 'Wallet';`,
        loader: 'js',
      }));
    },
  };

  await build({
    entryPoints: [resolve(frontendRoot, 'src/config/rbac.ts')],
    outfile: rbacOut,
    bundle: true,
    format: 'esm',
    platform: 'node',
    plugins: [lucideStubPlugin],
  });

  await build({
    entryPoints: [resolve(frontendRoot, 'src/config/featureLock.ts')],
    outfile: featureLockOut,
    bundle: true,
    format: 'esm',
    platform: 'node',
    plugins: [lucideStubPlugin],
  });

  const rbac = (await import(pathToFileURL(rbacOut).href)) as RbacModule;
  const featureLock = (await import(pathToFileURL(featureLockOut).href)) as FeatureLockModule;

  return {
    rbac,
    featureLock,
    cleanup: () => rmSync(dir, { recursive: true, force: true }),
  };
}

const ORG_ID = 'salon-org-456';

function fullManagerPermissions(rbac: RbacModule): Record<string, boolean> {
  return {
    [rbac.MODULES.DASHBOARD]: true,
    [rbac.MODULES.INVITE]: true,
    [rbac.MODULES.APPOINTMENTS]: true,
    [rbac.MODULES.MY_EARNINGS]: true,
    [rbac.MODULES.SALON_MANAGEMENT]: true,
    [rbac.MODULES.EMPLOYEES]: true,
    [rbac.MODULES.SERVICES]: true,
    [rbac.MODULES.PRODUCTS_INVENTORY]: true,
    [rbac.MODULES.ATTENDANCE]: true,
    [rbac.MODULES.LEAVE]: true,
    [rbac.MODULES.CUSTOMER_ANALYTICS]: true,
    [rbac.MODULES.BILLING_FINANCE]: true,
    [rbac.BILLING_PERMISSION_KEYS.BILLS]: true,
    [rbac.BILLING_PERMISSION_KEYS.PAYROLL]: true,
    [rbac.BILLING_PERMISSION_KEYS.EXPENSES]: true,
    [rbac.MODULES.SUBSCRIPTION_MANAGEMENT]: true,
    [rbac.MODULES.NOTIFICATIONS_COMMUNICATION]: true,
    [rbac.MODULES.PROFILE]: true,
    [rbac.MODULES.ROLES_PERMISSIONS]: true,
  };
}

test('Salon Manager default sidebar preserves hidden Finance/Subscriptions and matches standardized labels, grouping, and routes', async () => {
  const { rbac, cleanup } = await loadModules();
  try {
    for (const roleInput of ['salon_manager', 'manager']) {
      const items = rbac.getSidebarNavItems(roleInput, ORG_ID);

      assert.deepEqual(
        items.map((item) => item.name),
        [
          'Dashboard',
          'Invite',
          'New Billing',
          'Appointment',
          'Staff Management',
          'Customer Analytics',
          'Products & Inventory',
          'Set-up Salon',
          'Notification',
          'Profile',
        ]
      );

      assert.deepEqual(
        items.map((item) => item.path),
        [
          `/orgs/${ORG_ID}/dashboard`,
          `/orgs/${ORG_ID}/invite-users`,
          `/orgs/${ORG_ID}/appointments`,
          `/orgs/${ORG_ID}/appointment-register`,
          undefined,
          `/orgs/${ORG_ID}/customer-analytics`,
          `/orgs/${ORG_ID}/products-inventory`,
          `/orgs/${ORG_ID}/salon-management/services`,
          `/orgs/${ORG_ID}/notifications-communication`,
          `/orgs/${ORG_ID}/profile`,
        ]
      );

      const staffManagement = items[4];
      assert.equal(staffManagement.name, 'Staff Management');
      assert.deepEqual(
        staffManagement.children?.map((c) => ({ name: c.name, path: c.path })),
        [
          { name: 'Employees', path: `/orgs/${ORG_ID}/salon-management/employees` },
          { name: 'Attendance', path: `/orgs/${ORG_ID}/attendance` },
          { name: 'Leave', path: `/orgs/${ORG_ID}/leave` },
          { name: 'My Earnings', path: `/orgs/${ORG_ID}/my-earnings` },
        ]
      );

      assert.equal(items.some((i) => i.name === 'Finance'), false);
      assert.equal(items.some((i) => i.name === 'Subscriptions'), false);
      assert.equal(items.some((i) => i.name === 'Role & Permissions'), false);
    }
  } finally {
    cleanup();
  }
});

test('Salon Manager full sidebar with Finance and Subscriptions granted matches exact 12-item order and excludes Role & Permissions', async () => {
  const { rbac, cleanup } = await loadModules();
  try {
    const perms = fullManagerPermissions(rbac);
    for (const roleInput of ['salon_manager', 'manager']) {
      const items = rbac.getSidebarNavItems(roleInput, ORG_ID, perms);

      assert.deepEqual(
        items.map((item) => item.name),
        [
          'Dashboard',
          'Invite',
          'New Billing',
          'Appointment',
          'Staff Management',
          'Customer Analytics',
          'Products & Inventory',
          'Finance',
          'Set-up Salon',
          'Subscriptions',
          'Notification',
          'Profile',
        ]
      );

      assert.deepEqual(
        items.map((item) => item.path),
        [
          `/orgs/${ORG_ID}/dashboard`,
          `/orgs/${ORG_ID}/invite-users`,
          `/orgs/${ORG_ID}/appointments`,
          `/orgs/${ORG_ID}/appointment-register`,
          undefined,
          `/orgs/${ORG_ID}/customer-analytics`,
          `/orgs/${ORG_ID}/products-inventory`,
          `/orgs/${ORG_ID}/billing-finance`,
          `/orgs/${ORG_ID}/salon-management/services`,
          `/orgs/${ORG_ID}/subscription-management`,
          `/orgs/${ORG_ID}/notifications-communication`,
          `/orgs/${ORG_ID}/profile`,
        ]
      );

      const finance = items[7];
      assert.equal(finance.name, 'Finance');
      assert.deepEqual(
        finance.children?.map((c) => ({
          name: c.name,
          path: c.path,
          permissionKey: c.permissionKey,
        })),
        [
          {
            name: 'Billing History',
            path: `/orgs/${ORG_ID}/billing-finance/bills`,
            permissionKey: rbac.BILLING_PERMISSION_KEYS.BILLS,
          },
          {
            name: 'Staff Tips',
            path: `/orgs/${ORG_ID}/billing-finance/tips`,
            permissionKey: rbac.BILLING_PERMISSION_KEYS.BILLS,
          },
          {
            name: 'Payroll',
            path: `/orgs/${ORG_ID}/billing-finance/payroll`,
            permissionKey: rbac.BILLING_PERMISSION_KEYS.PAYROLL,
          },
          {
            name: 'Expenses',
            path: `/orgs/${ORG_ID}/billing-finance/expenses`,
            permissionKey: rbac.BILLING_PERMISSION_KEYS.EXPENSES,
          },
        ]
      );

      // No duplicates and no Role & Permissions even when permission flag is true
      const names = items.map((i) => i.name);
      assert.equal(new Set(names).size, names.length);
      assert.equal(names.includes('Role & Permissions'), false);
    }
  } finally {
    cleanup();
  }
});

test('Salon Manager permissions control every item and child independently without group bypass', async () => {
  const { rbac, cleanup } = await loadModules();
  try {
    // Only Attendance permitted inside Staff Management
    const onlyAttendance = rbac.getSidebarNavItems('salon_manager', ORG_ID, {
      [rbac.MODULES.DASHBOARD]: true,
      [rbac.MODULES.EMPLOYEES]: false,
      [rbac.MODULES.ATTENDANCE]: true,
      [rbac.MODULES.LEAVE]: false,
      [rbac.MODULES.MY_EARNINGS]: false,
    });
    assert.deepEqual(
      onlyAttendance.map((i) => i.name),
      ['Dashboard', 'Staff Management']
    );
    assert.deepEqual(
      onlyAttendance[1].children?.map((c) => c.name),
      ['Attendance']
    );

    // No Staff Management children permitted -> Staff Management hidden
    const noStaffChildren = rbac.getSidebarNavItems('salon_manager', ORG_ID, {
      [rbac.MODULES.DASHBOARD]: true,
      [rbac.MODULES.EMPLOYEES]: false,
      [rbac.MODULES.ATTENDANCE]: false,
      [rbac.MODULES.LEAVE]: false,
      [rbac.MODULES.MY_EARNINGS]: false,
    });
    assert.deepEqual(
      noStaffChildren.map((i) => i.name),
      ['Dashboard']
    );

    // Only Payroll permitted inside Finance
    const onlyPayroll = rbac.getSidebarNavItems('salon_manager', ORG_ID, {
      [rbac.MODULES.DASHBOARD]: true,
      [rbac.MODULES.BILLING_FINANCE]: true,
      [rbac.BILLING_PERMISSION_KEYS.BILLS]: false,
      [rbac.BILLING_PERMISSION_KEYS.PAYROLL]: true,
      [rbac.BILLING_PERMISSION_KEYS.EXPENSES]: false,
    });
    assert.deepEqual(
      onlyPayroll.map((i) => i.name),
      ['Dashboard', 'Finance']
    );
    assert.deepEqual(
      onlyPayroll[1].children?.map((c) => c.name),
      ['Payroll']
    );

    // billing_finance true but all Finance children false -> Finance must NOT appear
    const noFinanceChildren = rbac.getSidebarNavItems('salon_manager', ORG_ID, {
      [rbac.MODULES.DASHBOARD]: true,
      [rbac.MODULES.BILLING_FINANCE]: true,
      [rbac.BILLING_PERMISSION_KEYS.BILLS]: false,
      [rbac.BILLING_PERMISSION_KEYS.PAYROLL]: false,
      [rbac.BILLING_PERMISSION_KEYS.EXPENSES]: false,
    });
    assert.deepEqual(
      noFinanceChildren.map((i) => i.name),
      ['Dashboard']
    );

    // Appointments permission controls both New Billing and Appointment
    const noAppointments = rbac.getSidebarNavItems('salon_manager', ORG_ID, {
      ...fullManagerPermissions(rbac),
      [rbac.MODULES.APPOINTMENTS]: false,
    });
    assert.equal(noAppointments.some((i) => i.name === 'New Billing'), false);
    assert.equal(noAppointments.some((i) => i.name === 'Appointment'), false);

    // Products & Inventory and Set-up Salon are independently controlled
    const noServices = rbac.getSidebarNavItems('salon_manager', ORG_ID, {
      ...fullManagerPermissions(rbac),
      [rbac.MODULES.SERVICES]: false,
    });
    assert.equal(noServices.some((i) => i.name === 'Set-up Salon'), false);
    assert.equal(noServices.some((i) => i.name === 'Products & Inventory'), true);

    const noInventory = rbac.getSidebarNavItems('salon_manager', ORG_ID, {
      ...fullManagerPermissions(rbac),
      [rbac.MODULES.PRODUCTS_INVENTORY]: false,
    });
    assert.equal(noInventory.some((i) => i.name === 'Products & Inventory'), false);
    assert.equal(noInventory.some((i) => i.name === 'Set-up Salon'), true);

    // Subscriptions remains hidden unless subscription_management permission is true
    const noSubs = rbac.getSidebarNavItems('salon_manager', ORG_ID, {
      ...fullManagerPermissions(rbac),
      [rbac.MODULES.SUBSCRIPTION_MANAGEMENT]: false,
    });
    assert.equal(noSubs.some((i) => i.name === 'Subscriptions'), false);
  } finally {
    cleanup();
  }
});

test('Salon Manager sidebar respects subscription feature gates and preserves feature-lock behavior', async () => {
  const { rbac, featureLock, cleanup } = await loadModules();
  try {
    const gatedItems = rbac.getSidebarNavItems('salon_manager', ORG_ID, null, [
      'DASHBOARD',
      'INVITE',
      'BILLING',
      'APPOINTMENTS',
      'ATTENDANCE',
      'NOTIFICATIONS',
      'PROFILE',
    ]);

    assert.deepEqual(
      gatedItems.map((i) => i.name),
      ['Dashboard', 'Invite', 'New Billing', 'Appointment', 'Staff Management', 'Notification', 'Profile']
    );
    assert.deepEqual(
      gatedItems[4].children?.map((c) => c.name),
      ['Attendance']
    );

    // When all Staff Management features are gated out, Staff Management disappears
    const noStaffFeatureItems = rbac.getSidebarNavItems('salon_manager', ORG_ID, null, [
      'DASHBOARD',
      'PROFILE',
    ]);
    assert.deepEqual(
      noStaffFeatureItems.map((i) => i.name),
      ['Dashboard', 'Profile']
    );

    // Feature lock eligibility and lock resolution for Manager
    assert.equal(featureLock.isFeatureLockEligibleRole('salon_manager'), true);
    assert.equal(featureLock.isFeatureLockEligibleRole('manager'), true);

    const allItems = rbac.getSidebarNavItems(
      'salon_manager',
      ORG_ID,
      fullManagerPermissions(rbac)
    );

    const lockChecks: Array<{ label: string; isLockedWhen: string[]; unlockedWhen: string[] }> = [
      { label: 'Dashboard', isLockedWhen: ['dashboard'], unlockedWhen: ['billing'] },
      { label: 'Invite', isLockedWhen: ['invite'], unlockedWhen: ['dashboard'] },
      { label: 'New Billing', isLockedWhen: ['billing'], unlockedWhen: ['appointments'] },
      { label: 'Appointment', isLockedWhen: ['appointments'], unlockedWhen: ['billing'] },
      { label: 'Staff Management', isLockedWhen: ['salon_management'], unlockedWhen: ['attendance'] },
      { label: 'Customer Analytics', isLockedWhen: ['customer_analytics'], unlockedWhen: ['dashboard'] },
      { label: 'Products & Inventory', isLockedWhen: ['salon_management'], unlockedWhen: ['services'] },
      { label: 'Finance', isLockedWhen: ['billing_finance'], unlockedWhen: ['billing'] },
      { label: 'Set-up Salon', isLockedWhen: ['salon_management'], unlockedWhen: ['employees'] },
      { label: 'Subscriptions', isLockedWhen: ['subscription_management'], unlockedWhen: ['dashboard'] },
      { label: 'Notification', isLockedWhen: ['notifications_communication'], unlockedWhen: ['dashboard'] },
    ];

    for (const check of lockChecks) {
      const item = allItems.find((i) => i.name === check.label);
      assert.ok(item, `Expected item ${check.label}`);
      assert.equal(
        featureLock.isSidebarItemLocked(item.module, undefined, true, check.isLockedWhen),
        true,
        `Expected ${check.label} to be locked for ${check.isLockedWhen.join(',')}`
      );
      assert.equal(
        featureLock.isSidebarItemLocked(item.module, undefined, true, check.unlockedWhen),
        false,
        `Expected ${check.label} to be unlocked for ${check.unlockedWhen.join(',')}`
      );
    }

    const profileItem = allItems.find((i) => i.name === 'Profile');
    assert.ok(profileItem);
    assert.equal(
      featureLock.isSidebarItemLocked(profileItem.module, undefined, true, ['dashboard', 'salon_management']),
      false
    );

    const finance = allItems.find((i) => i.name === 'Finance');
    assert.ok(finance?.children?.length);
    for (const child of finance.children) {
      assert.equal(
        featureLock.isSidebarItemLocked(child.module, child.permissionKey, true, ['billing_finance']),
        true
      );
    }
    assert.equal(
      featureLock.isSidebarItemLocked(
        finance.children[0].module,
        finance.children[0].permissionKey,
        true,
        ['billing_payroll']
      ),
      false
    );
  } finally {
    cleanup();
  }
});

test('Sidebar component preserves pending Leave badge and group expansion behavior for nested Leave', () => {
  const sidebarSrc = readFileSync(
    resolve(frontendRoot, 'src/components/layout/Sidebar/index.tsx'),
    'utf8'
  );
  assert.match(sidebarSrc, /item\.children\?\.some\(\(child\) => child\.name === 'Leave'\)/);
  assert.match(sidebarSrc, /child\.name === 'Leave' \? \{ \.\.\.child, badge \} : child/);
  assert.match(sidebarSrc, /childPaths\.some\(isPathActive\)/);
});
