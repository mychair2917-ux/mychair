import assert from 'node:assert/strict';
import test from 'node:test';

import { buildMyEarningsPath, formatINRCurrency, formatKpiValue } from './dashboardHelpers.ts';

test('formatKpiValue distinguishes service value, earnings, revenue, and plain counts', () => {
  assert.equal(formatKpiValue('today_service_value', '1000'), '₹1,000.00');
  assert.equal(formatKpiValue('today_earnings', '100'), '₹100.00');
  assert.equal(formatKpiValue('team_staff_earnings', '350.5'), '₹350.50');
  assert.equal(formatKpiValue('today_revenue', '2500'), '₹2,500.00');
  assert.equal(formatKpiValue('completed_services', '2'), '2');
  assert.equal(formatKpiValue('today_appointments', '5'), '5');
});

test('formatINRCurrency formats safely across zero, positive, and missing values', () => {
  assert.equal(formatINRCurrency(1000), '₹1,000.00');
  assert.equal(formatINRCurrency(100), '₹100.00');
  assert.equal(formatINRCurrency(0), '₹0.00');
  assert.equal(formatINRCurrency(undefined), '₹0.00');
  assert.equal(formatINRCurrency(null), '₹0.00');
});

test('buildMyEarningsPath builds scoped personal and manager-inspected staff paths', () => {
  assert.equal(
    buildMyEarningsPath({
      isSuperAdminRole: false,
      orgId: 'salon-123',
      adminRoutePath: 'my-earnings',
      orgRoutePath: 'my-earnings',
    }),
    '/orgs/salon-123/my-earnings'
  );

  assert.equal(
    buildMyEarningsPath({
      isSuperAdminRole: false,
      orgId: 'salon-123',
      employeeId: 'staff-456',
      adminRoutePath: 'my-earnings',
      orgRoutePath: 'my-earnings',
    }),
    '/orgs/salon-123/my-earnings?employeeId=staff-456'
  );

  assert.equal(
    buildMyEarningsPath({
      isSuperAdminRole: false,
      orgId: 'system',
      adminRoutePath: 'my-earnings',
      orgRoutePath: 'my-earnings',
    }),
    null
  );
});
