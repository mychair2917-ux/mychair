import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';

import {
  canManageWhatsAppConnection,
  canViewWhatsAppData,
  deriveWhatsAppConnectionDisplay,
  filterWhatsAppMessagesClientSide,
  formatWhatsAppCurrency,
  normalizeOwnConnectionType,
  resolveAuthorizedWhatsAppSalonId,
} from './whatsappHelpers.ts';

test('Role & branch isolation: branch manager pinned strictly to branch_id over parent orgId', () => {
  const branchManager = {
    role: 'salon_manager',
    branch_id: 'branch-1',
    salon_id: null,
    tenant_id: 'tenant-org',
  };
  assert.equal(resolveAuthorizedWhatsAppSalonId(branchManager, 'tenant-org', 'tenant-org'), 'branch-1');
  assert.equal(canManageWhatsAppConnection(branchManager.role), false);
  assert.equal(canViewWhatsAppData(branchManager.role, { settings: true }), true);
  assert.equal(canViewWhatsAppData(branchManager.role, { settings: false }), false);
});

test('Role authorization: salon_owner and salon_admin can manage own salon; employee denied', () => {
  const owner = { role: 'salon_owner', salon_id: 'salon-a', tenant_id: 'salon-a' };
  const admin = { role: 'admin', salon_id: 'salon-a', tenant_id: 'salon-a' };
  const employee = { role: 'employee', salon_id: 'salon-a', tenant_id: 'salon-a' };
  const superAdmin = { role: 'super_admin', tenant_id: 'system' };

  assert.equal(resolveAuthorizedWhatsAppSalonId(owner, 'salon-a', 'salon-a'), 'salon-a');
  assert.equal(canManageWhatsAppConnection(owner.role), true);
  assert.equal(canManageWhatsAppConnection(admin.role), true);
  assert.equal(canManageWhatsAppConnection(employee.role), false);
  assert.equal(canViewWhatsAppData(employee.role, { settings: true }), false);
  assert.equal(canManageWhatsAppConnection(superAdmin.role), true);
  assert.equal(resolveAuthorizedWhatsAppSalonId(superAdmin, 'salon-b', 'system'), 'salon-b');
  assert.equal(resolveAuthorizedWhatsAppSalonId(superAdmin, null, 'system'), null);
});

test('Connection status derivation: Mode A & Mode B never falsely show Connected or Coexistence', () => {
  assert.equal(deriveWhatsAppConnectionDisplay(null).label, 'Not Connected');
  assert.equal(deriveWhatsAppConnectionDisplay(null, { isConnecting: true }).label, 'Connecting');

  // Pending Coexistence verification must remain Pending Verification & coexistence active false
  const pendingCoexist = deriveWhatsAppConnectionDisplay({
    connection_mode: 'OWN_NUMBER',
    connection_type: 'COEXISTENCE',
    status: 'COEXISTENCE_REQUIRED',
    connection_status: 'COEXISTENCE_REQUIRED',
    coexistence_eligible: false,
    coexistence_status: 'VERIFICATION_REQUIRED',
    connected: false,
  });
  assert.equal(pendingCoexist.label, 'Pending Verification');
  assert.equal(pendingCoexist.isConnected, false);
  assert.equal(pendingCoexist.isCoexistenceActive, false);

  // Connected Mode A Coexistence verified by backend
  const connectedCoexist = deriveWhatsAppConnectionDisplay({
    connection_mode: 'OWN_NUMBER',
    connection_type: 'COEXISTENCE',
    status: 'CONNECTED',
    connection_status: 'ACTIVE',
    coexistence_eligible: true,
    coexistence_status: 'CONNECTED',
    connected: true,
    business_phone_number: '919111111111',
  });
  assert.equal(connectedCoexist.label, 'Connected');
  assert.equal(connectedCoexist.isConnected, true);
  assert.equal(connectedCoexist.isCoexistenceActive, true);

  // Connected Mode B Shared Number
  const sharedConnected = deriveWhatsAppConnectionDisplay({
    connection_mode: 'MYCHAIR_NUMBER',
    connection_type: 'SHARED_CENTRAL',
    status: 'CONNECTED',
    connection_status: 'ACTIVE',
    connected: true,
  });
  assert.equal(sharedConnected.label, 'Connected');
  assert.equal(sharedConnected.isConnected, true);
  assert.equal(sharedConnected.isCoexistenceActive, false);

  // Failed & Disconnected states
  assert.equal(deriveWhatsAppConnectionDisplay({ status: 'FAILED', connected: false }).label, 'Failed');
  assert.equal(
    deriveWhatsAppConnectionDisplay({
      status: 'DISCONNECTED',
      connected: false,
      disconnected_at: '2026-12-01T10:00:00Z',
    }).label,
    'Disconnected'
  );
});

test('Message history page refinement filters and currency formatting', () => {
  const sampleLogs = [
    {
      id: '1',
      template_name: 'central_bill_receipt',
      connection_mode: 'MYCHAIR_NUMBER',
      status: 'DELIVERED',
      created_at: '2026-12-03T10:00:00Z',
    },
    {
      id: '2',
      template_name: 'salon_a_offer',
      connection_mode: 'OWN_NUMBER',
      status: 'FAILED',
      created_at: '2026-12-01T10:00:00Z',
    },
  ];

  const filtered = filterWhatsAppMessagesClientSide(sampleLogs, {
    dateFrom: '2026-12-02',
    dateTo: '2026-12-04',
    templateName: 'central',
    connectionMode: 'MYCHAIR_NUMBER',
  });
  assert.equal(filtered.length, 1);
  assert.equal(filtered[0].id, '1');

  const currencyStr = formatWhatsAppCurrency(12.5, 'INR');
  assert.match(currencyStr, /12\.50/);
});

test('filterWhatsAppMessagesClientSide enforces Asia/Kolkata day boundaries across browser timezones', () => {
  const logs = [
    {
      id: 'before-ist-midnight',
      template_name: 'receipt',
      connection_mode: 'MYCHAIR_NUMBER',
      status: 'DELIVERED',
      // 2026-12-16T18:29:00Z == 2026-12-16 11:59 PM IST
      created_at: '2026-12-16T18:29:00Z',
    },
    {
      id: 'after-ist-midnight',
      template_name: 'receipt',
      connection_mode: 'MYCHAIR_NUMBER',
      status: 'DELIVERED',
      // 2026-12-16T18:31:00Z == 2026-12-17 12:01 AM IST
      created_at: '2026-12-16T18:31:00Z',
    },
    {
      id: 'naive-after-ist-midnight',
      template_name: 'receipt',
      connection_mode: 'MYCHAIR_NUMBER',
      status: 'DELIVERED',
      // Legacy naive UTC string -> 2026-12-17 12:05 AM IST
      sent_at: '2026-12-16T18:35:00',
    },
  ];

  const dec16Only = filterWhatsAppMessagesClientSide(logs, {
    dateFrom: '2026-12-16',
    dateTo: '2026-12-16',
  });
  assert.deepEqual(
    dec16Only.map((l) => l.id),
    ['before-ist-midnight']
  );

  const dec17Only = filterWhatsAppMessagesClientSide(logs, {
    dateFrom: '2026-12-17',
    dateTo: '2026-12-17',
  });
  assert.deepEqual(
    dec17Only.map((l) => l.id),
    ['after-ist-midnight', 'naive-after-ist-midnight']
  );
});

test('API paths contract & zero backend secret exposure in frontend UI components', () => {
  const apiPathsSource = readFileSync(
    resolve(process.cwd(), 'src/redux/slices/api/apiPaths.ts'),
    'utf8'
  );
  for (const requiredPath of [
    '/whatsapp/connection',
    '/whatsapp/own-number/verify',
    '/whatsapp/usage/summary',
    '/whatsapp/usage/ledger',
    '/whatsapp/templates',
    '/whatsapp/templates/salon-config',
    '/whatsapp/conversations',
    '/whatsapp/conversations/${conversationId}/messages',
    '/whatsapp/session-message',
    '/whatsapp/admin/provider-config',
    '/whatsapp/admin/usage/overview',
    '/whatsapp/admin/unassigned-messages',
  ]) {
    assert.ok(apiPathsSource.includes(requiredPath), `Missing API_PATHS entry: ${requiredPath}`);
  }

  const whatsappApiSource = readFileSync(
    resolve(process.cwd(), 'src/redux/slices/whatsapp/whatsappApi.ts'),
    'utf8'
  );
  for (const requiredParam of [
    'start_date',
    'end_date',
    'template_name',
    'connection_mode',
    'customer_phone',
    'getWhatsAppConversationMessages',
  ]) {
    assert.ok(whatsappApiSource.includes(requiredParam), `Missing API param/hook: ${requiredParam}`);
  }

  // Ensure frontend components never embed hardcoded Fast2SMS keys or webhook secrets
  const connPanelSource = readFileSync(
    resolve(process.cwd(), 'src/components/whatsapp/WhatsAppConnectionPanel.tsx'),
    'utf8'
  );
  assert.ok(!connPanelSource.includes('FAST2SMS_API_KEY'));
  assert.ok(!connPanelSource.includes('FAST2SMS_WEBHOOK_SECRET'));
});

test('Runtime normalization of Own WhatsApp connection_type accepts COEXISTENCE/API_ONLY and safely defaults others', () => {
  assert.equal(normalizeOwnConnectionType('COEXISTENCE'), 'COEXISTENCE');
  assert.equal(normalizeOwnConnectionType(' coexistence '), 'COEXISTENCE');
  assert.equal(normalizeOwnConnectionType('API_ONLY'), 'API_ONLY');
  assert.equal(normalizeOwnConnectionType('api_only'), 'API_ONLY');
  assert.equal(normalizeOwnConnectionType('SHARED_CENTRAL'), 'API_ONLY');
  assert.equal(normalizeOwnConnectionType('UNKNOWN_TYPE'), 'API_ONLY');
  assert.equal(normalizeOwnConnectionType(null), 'API_ONLY');
  assert.equal(normalizeOwnConnectionType(undefined), 'API_ONLY');
});
