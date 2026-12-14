import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildMyEarningsPath,
  clampRevenueDate,
  formatINRCurrency,
  formatKpiValue,
  getRevenueCardLabel,
  isFutureRevenueDate,
  isValidIsoDate,
  shiftIsoDate,
} from './dashboardHelpers.ts';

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

test('isValidIsoDate validates calendar YYYY-MM-DD dates strictly', () => {
  assert.equal(isValidIsoDate('2026-12-14'), true);
  assert.equal(isValidIsoDate('2024-02-29'), true);
  assert.equal(isValidIsoDate('2026-02-29'), false);
  assert.equal(isValidIsoDate('2026-13-01'), false);
  assert.equal(isValidIsoDate('14/12/2026'), false);
  assert.equal(isValidIsoDate(''), false);
  assert.equal(isValidIsoDate(null), false);
});

test('shiftIsoDate navigates days cleanly across month, year, and leap boundaries', () => {
  assert.equal(shiftIsoDate('2026-12-14', -1), '2026-12-13');
  assert.equal(shiftIsoDate('2026-12-13', 1), '2026-12-14');
  assert.equal(shiftIsoDate('2026-03-01', -1), '2026-02-28');
  assert.equal(shiftIsoDate('2024-03-01', -1), '2024-02-29');
  assert.equal(shiftIsoDate('2026-01-01', -1), '2025-12-31');
});

test('isFutureRevenueDate and clampRevenueDate block future dates', () => {
  assert.equal(isFutureRevenueDate('2026-12-15', '2026-12-14'), true);
  assert.equal(isFutureRevenueDate('2026-12-14', '2026-12-14'), false);
  assert.equal(isFutureRevenueDate('2026-12-13', '2026-12-14'), false);
  assert.equal(clampRevenueDate('2026-12-15', '2026-12-14'), '2026-12-14');
  assert.equal(clampRevenueDate('2026-12-13', '2026-12-14'), '2026-12-13');
  assert.equal(clampRevenueDate('invalid', '2026-12-14'), '2026-12-14');
});

test('getRevenueCardLabel updates label dynamically for historical dates', () => {
  assert.equal(
    getRevenueCardLabel("Today's Revenue (All Salons)", '2026-12-14', '2026-12-14'),
    "Today's Revenue (All Salons)"
  );
  assert.equal(
    getRevenueCardLabel("Today's Revenue (All Salons)", '2026-12-13', '2026-12-14'),
    'Revenue (All Salons)'
  );
  assert.equal(
    getRevenueCardLabel("Today's Revenue", '2026-12-13', '2026-12-14'),
    'Revenue'
  );
});
