import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const frontendRoot = resolve(import.meta.dirname, '../..');

type RbacModule = typeof import('./rbac.ts');

async function loadRbac(): Promise<{ mod: RbacModule; cleanup: () => void }> {
  const dir = mkdtempSync(join(tmpdir(), 'rbac-test-'));
  const outfile = join(dir, 'rbac.mjs');
  await build({
    entryPoints: [resolve(frontendRoot, 'src/config/rbac.ts')],
    outfile,
    bundle: true,
    format: 'esm',
    platform: 'node',
    plugins: [
      {
        name: 'stub-lucide',
        setup(b) {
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
      },
    ],
  });
  const mod = (await import(pathToFileURL(outfile).href)) as RbacModule;
  return {
    mod,
    cleanup: () => rmSync(dir, { recursive: true, force: true }),
  };
}

function readSrc(relPath: string): string {
  return readFileSync(resolve(frontendRoot, relPath), 'utf8');
}

const ORG_ID = 'salon-org-123';

test('Salon Owner sidebar matches exact approved labels, order, and routes', async () => {
  const { mod, cleanup } = await loadRbac();
  try {
    const items = mod.getSidebarNavItems('salon_owner', ORG_ID);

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
        'Role & Permissions',
        'Notification',
        'Profile',
      ]
    );

    assert.deepEqual(
      items.map((item) => item.path),
      [
        `/orgs/${ORG_ID}/dashboard`,
        '/salon-owner/invite',
        `/orgs/${ORG_ID}/appointments`,
        `/orgs/${ORG_ID}/appointment-register`,
        undefined,
        `/orgs/${ORG_ID}/customer-analytics`,
        `/orgs/${ORG_ID}/products-inventory`,
        `/orgs/${ORG_ID}/billing-finance`,
        `/orgs/${ORG_ID}/salon-management/services`,
        `/orgs/${ORG_ID}/subscription-management`,
        `/orgs/${ORG_ID}/roles-permissions`,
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

    const finance = items[7];
    assert.equal(finance.name, 'Finance');
    assert.deepEqual(
      finance.children?.map((c) => ({ name: c.name, path: c.path })),
      [
        { name: 'Billing History', path: `/orgs/${ORG_ID}/billing-finance/bills` },
        { name: 'Staff Tips', path: `/orgs/${ORG_ID}/billing-finance/tips` },
        { name: 'Payroll', path: `/orgs/${ORG_ID}/billing-finance/payroll` },
        { name: 'Expenses', path: `/orgs/${ORG_ID}/billing-finance/expenses` },
      ]
    );
  } finally {
    cleanup();
  }
});

test('Salon Owner Role & Permissions sidebar item respects subscription feature gate', async () => {
  const { mod, cleanup } = await loadRbac();
  try {
    const basicFeatures = [
      'DASHBOARD',
      'INVITE',
      'BILLING',
      'APPOINTMENTS',
      'NOTIFICATIONS',
      'SALON_MANAGEMENT',
      'PROFILE',
    ];
    const basicItems = mod.getSidebarNavItems('salon_owner', ORG_ID, null, basicFeatures);
    assert.equal(
      basicItems.some((item) => item.name === 'Role & Permissions'),
      false
    );
    assert.equal(
      basicItems.some((item) => item.name === 'Subscriptions'),
      true
    );

    const proFeatures = [...basicFeatures, 'ROLE_PERMISSIONS'];
    const proItems = mod.getSidebarNavItems('salon_owner', ORG_ID, null, proFeatures);
    assert.equal(
      proItems.some((item) => item.name === 'Role & Permissions'),
      true
    );
  } finally {
    cleanup();
  }
});

test('Super Admin and all other roles retain their existing sidebar configurations unchanged', async () => {
  const { mod, cleanup } = await loadRbac();
  try {
    const superAdminItems = mod.getSidebarNavItems('super_admin', undefined);
    assert.deepEqual(
      superAdminItems.map((i) => i.name),
      [
        'Dashboard',
        'Invite',
        'New Billing',
        'Appointments',
        'Staff Management',
        'Customer Analytics',
        'Products & Inventory',
        'Finance',
        'Set-up Salon',
        'Subscriptions',
        'Role & Permissions',
        'Notification',
        'Profile',
      ]
    );
    assert.equal(superAdminItems[10].path, '/admin/roles-permissions');

    const salonAdminItems = mod.getSidebarNavItems('salon_admin', ORG_ID);
    assert.deepEqual(
      salonAdminItems.map((i) => i.name),
      [
        'Dashboard',
        'Invite',
        'Billing',
        'Appointments',
        'My Earnings',
        'Attendance',
        'Leave',
        'Salon Management',
        'Billing & Finance',
        'Customer Analytics',
        'Notifications & Communication',
        'Profile',
      ]
    );
    assert.equal(
      salonAdminItems.some((i) => i.name === 'Role & Permissions'),
      false
    );

    const managerItems = mod.getSidebarNavItems('salon_manager', ORG_ID);
    assert.deepEqual(
      managerItems.map((i) => i.name),
      [
        'Dashboard',
        'Invite',
        'Billing',
        'Appointments',
        'My Earnings',
        'Attendance',
        'Leave',
        'Salon Management',
        'Customer Analytics',
        'Notifications & Communication',
        'Profile',
      ]
    );
    assert.equal(
      managerItems.some((i) => i.name === 'Role & Permissions'),
      false
    );

    const employeeItems = mod.getSidebarNavItems('employee', ORG_ID);
    assert.deepEqual(
      employeeItems.map((i) => i.name),
      [
        'Dashboard',
        'My Earnings',
        'Attendance',
        'Leave',
        'Notifications & Communication',
        'Profile',
      ]
    );
    assert.equal(
      employeeItems.some((i) => i.name === 'Role & Permissions'),
      false
    );
  } finally {
    cleanup();
  }
});

test('RolesPermissions UI restricts tabs and user list to Manager and Staff only without Super Admin', () => {
  const src = readSrc('src/pages/RolesPermissions/index.tsx');
  assert.match(src, /ROLE_TABS\s*=\s*\[\s*\{\s*key:\s*ROLES\.SALON_MANAGER/);
  assert.match(src, /ROLES\.EMPLOYEE/);
  assert.equal(/SUPER_ADMIN|super_admin/.test(src), false);
  assert.match(src, /normalizeRole\(e\.role\)/);
});

test('Routes guard Role & Permissions appropriately for org vs super admin', () => {
  const routesSrc = readSrc('src/routes/routes.tsx');
  assert.match(
    routesSrc,
    /path:\s*ROUTE_PATHS\.ADMIN_ROLES_PERMISSIONS,\s*element:\s*protectAdmin\(MODULES\.ROLES_PERMISSIONS,\s*<RolesPermissions\s*\/>\)/
  );
  assert.match(
    routesSrc,
    /path:\s*`orgs\/:orgId\/\$\{ROUTE_PATHS\.ROLES_PERMISSIONS\}`,\s*element:\s*protectOrg\(MODULES\.ROLES_PERMISSIONS,\s*<RolesPermissions\s*\/>\)/
  );
});
