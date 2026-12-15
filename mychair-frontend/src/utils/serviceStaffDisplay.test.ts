import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';

import type { AppointmentListItem } from '../redux/slices/appointments/Types.ts';
import type { BillListItem } from '../redux/slices/billing/Types.ts';
import {
  collapseAppointmentServiceRows,
  formatBillStaffSummary,
} from './serviceStaffDisplay.ts';

const frontendRoot = resolve(import.meta.dirname, '../..');

function readSrc(relPath: string): string {
  return readFileSync(resolve(frontendRoot, relPath), 'utf8');
}

function makeApptRow(overrides: Partial<AppointmentListItem> = {}): AppointmentListItem {
  return {
    id: 'appt-1',
    salon_id: 'salon-1',
    customer_id: 'cust-1',
    customer_name: 'Ananya Sharma',
    customer_phone: '9999999999',
    staff_id: 'staff-1',
    start_datetime: '2026-10-01T10:00:00Z',
    end_datetime: '2026-10-01T11:00:00Z',
    total_price: 1500,
    status: 'Completed',
    booking_source: 'WALK_IN',
    payment_status: 'PAID',
    paid_amount: 1500,
    services: [],
    products: [],
    row_kind: 'service',
    ...overrides,
  };
}

function makeBill(overrides: Partial<BillListItem> = {}): BillListItem {
  return {
    id: 'bill-1',
    invoice_number: 'INV-001',
    salon_id: 'salon-1',
    customer_id: 'cust-1',
    payment_status: 'PAID',
    status: 'FINALIZED',
    subtotal: 1500,
    tax_amount: 0,
    discount_amount: 0,
    total_amount: 1500,
    paid_amount: 1500,
    remaining_amount: 0,
    services_summary: 'Haircut',
    products_summary: '',
    items_summary: 'Haircut',
    staff_summary: '',
    items: [],
    ...overrides,
  };
}

test('History: one assigned staff member stays in a single row as-is', () => {
  const row = makeApptRow({
    row_id: 'appt-1:service:s1',
    service_by: 'Rahul',
    services: [{ service_id: 'svc-1', name: 'Haircut', price: 500, duration_minutes: 30, tax_rate: 0, staff_id: 's1', staff_name: 'Rahul' }],
    all_services: [{ service_id: 'svc-1', name: 'Haircut', price: 500, duration_minutes: 30, tax_rate: 0, staff_id: 's1', staff_name: 'Rahul' }],
  });

  const collapsed = collapseAppointmentServiceRows([row]);
  assert.equal(collapsed.length, 1);
  assert.equal(collapsed[0].service_by, 'Rahul');
  assert.deepEqual(collapsed[0].services.map((s) => s.name), ['Haircut']);
});

test('History: two assigned staff members collapse from two rows into one comma-separated row', () => {
  const allServices = [
    { service_id: 'svc-1', name: 'Haircut', price: 500, duration_minutes: 30, tax_rate: 0, staff_id: 's1', staff_name: 'Rahul' },
    { service_id: 'svc-2', name: 'Hair Wash', price: 300, duration_minutes: 20, tax_rate: 0, staff_id: 's2', staff_name: 'Amit' },
  ];

  const rows = [
    makeApptRow({
      row_id: 'appt-1:service:s1',
      service_by: 'Rahul',
      services: [allServices[0]],
      all_services: allServices,
    }),
    makeApptRow({
      row_id: 'appt-1:service:s2',
      service_by: 'Amit',
      services: [allServices[1]],
      all_services: allServices,
    }),
  ];

  const collapsed = collapseAppointmentServiceRows(rows);
  assert.equal(collapsed.length, 1);
  assert.equal(collapsed[0].service_by, 'Rahul, Amit');
  assert.deepEqual(collapsed[0].services.map((s) => s.name), ['Haircut', 'Hair Wash']);
});

test('History: three or more assigned staff members collapse into one row without duplicates', () => {
  const allServices = [
    { service_id: 'svc-1', name: 'Haircut', price: 500, duration_minutes: 30, tax_rate: 0, staff_id: 's1', staff_name: 'Rahul' },
    { service_id: 'svc-2', name: 'Hair Color', price: 1200, duration_minutes: 60, tax_rate: 0, staff_id: 's2', staff_name: 'Amit' },
    { service_id: 'svc-3', name: 'Facial', price: 1000, duration_minutes: 45, tax_rate: 0, staff_id: 's3', staff_name: 'Suresh' },
    { service_id: 'svc-4', name: 'Beard Trim', price: 250, duration_minutes: 15, tax_rate: 0, staff_id: 's1', staff_name: 'Rahul' },
  ];

  const rows = [
    makeApptRow({ row_id: 'appt-1:service:s1', service_by: 'Rahul', services: [allServices[0], allServices[3]], all_services: allServices }),
    makeApptRow({ row_id: 'appt-1:service:s2', service_by: 'Amit', services: [allServices[1]], all_services: allServices }),
    makeApptRow({ row_id: 'appt-1:service:s3', service_by: 'Suresh', services: [allServices[2]], all_services: allServices }),
  ];

  const collapsed = collapseAppointmentServiceRows(rows);
  assert.equal(collapsed.length, 1);
  assert.equal(collapsed[0].service_by, 'Rahul, Amit, Suresh');
  assert.deepEqual(collapsed[0].services.map((s) => s.name), ['Haircut', 'Hair Color', 'Facial', 'Beard Trim']);
});

test('History: same service performed by multiple staff keeps service once and lists all staff', () => {
  const allServices = [
    { service_id: 'svc-1', name: 'Bridal Makeup', price: 5000, duration_minutes: 90, tax_rate: 0, staff_id: 's1', staff_name: 'Priya' },
    { service_id: 'svc-1', name: 'Bridal Makeup', price: 5000, duration_minutes: 90, tax_rate: 0, staff_id: 's2', staff_name: 'Neha' },
  ];

  const rows = [
    makeApptRow({ row_id: 'appt-1:service:s1', service_by: 'Priya', services: [allServices[0]], all_services: allServices }),
    makeApptRow({ row_id: 'appt-1:service:s2', service_by: 'Neha', services: [allServices[1]], all_services: allServices }),
  ];

  const collapsed = collapseAppointmentServiceRows(rows);
  assert.equal(collapsed.length, 1);
  assert.equal(collapsed[0].service_by, 'Priya, Neha');
  assert.deepEqual(collapsed[0].services.map((s) => s.name), ['Bridal Makeup']);
});

test('History: multiple services plus product rows preserve product rows separately', () => {
  const allServices = [
    { service_id: 'svc-1', name: 'Haircut', price: 500, duration_minutes: 30, tax_rate: 0, staff_id: 's1', staff_name: 'Rahul' },
    { service_id: 'svc-2', name: 'Facial', price: 1000, duration_minutes: 45, tax_rate: 0, staff_id: 's2', staff_name: 'Amit' },
  ];

  const rows = [
    makeApptRow({ row_id: 'appt-1:service:s1', row_kind: 'service', service_by: 'Rahul', services: [allServices[0]], all_services: allServices }),
    makeApptRow({ row_id: 'appt-1:service:s2', row_kind: 'service', service_by: 'Amit', services: [allServices[1]], all_services: allServices }),
    makeApptRow({
      row_id: 'appt-1:product:p1:s3',
      row_kind: 'product',
      service_by: null,
      sold_by: 'Suresh',
      quantity: 2,
      services: [],
      products: [{ product_id: 'p1', name: 'Shampoo', price: 400, tax_rate: 0, quantity: 2, staff_id: 's3', staff_name: 'Suresh' }],
      all_services: allServices,
    }),
  ];

  const collapsed = collapseAppointmentServiceRows(rows);
  assert.equal(collapsed.length, 2);
  assert.equal(collapsed[0].row_kind, 'service');
  assert.equal(collapsed[0].service_by, 'Rahul, Amit');
  assert.equal(collapsed[1].row_kind, 'product');
  assert.equal(collapsed[1].service_by, null);
  assert.equal(collapsed[1].sold_by, 'Suresh');
  assert.equal(collapsed[1].quantity, 2);
});

test('History: empty or missing staff names return null for fallback dash rendering', () => {
  const rows = [
    makeApptRow({
      row_id: 'appt-1:service:__unassigned__',
      service_by: null,
      services: [{ service_id: 'svc-1', name: 'Haircut', price: 500, duration_minutes: 30, tax_rate: 0, staff_id: null, staff_name: '   ' }],
      all_services: [{ service_id: 'svc-1', name: 'Haircut', price: 500, duration_minutes: 30, tax_rate: 0, staff_id: null, staff_name: null }],
    }),
  ];

  const collapsed = collapseAppointmentServiceRows(rows);
  assert.equal(collapsed.length, 1);
  assert.equal(collapsed[0].service_by, null);
});

test('History: long staff names are preserved intact for ellipsis and tooltip', () => {
  const longA = 'Venkatesh Balasubramanian';
  const longB = 'Thirumalaiappan Subramanian';
  const allServices = [
    { service_id: 'svc-1', name: 'Spa', price: 2000, duration_minutes: 60, tax_rate: 0, staff_id: 's1', staff_name: longA },
    { service_id: 'svc-2', name: 'Massage', price: 1500, duration_minutes: 45, tax_rate: 0, staff_id: 's2', staff_name: longB },
  ];

  const rows = [
    makeApptRow({ row_id: 'appt-1:service:s1', service_by: longA, services: [allServices[0]], all_services: allServices }),
    makeApptRow({ row_id: 'appt-1:service:s2', service_by: longB, services: [allServices[1]], all_services: allServices }),
  ];

  const collapsed = collapseAppointmentServiceRows(rows);
  assert.equal(collapsed.length, 1);
  assert.equal(collapsed[0].service_by, `${longA}, ${longB}`);
});

test('Billing: formatBillStaffSummary handles single, multiple, long, fallback items, and empty names', () => {
  assert.equal(formatBillStaffSummary(makeBill({ staff_summary: 'Rahul' })), 'Rahul');
  assert.equal(
    formatBillStaffSummary(makeBill({ staff_summary: 'Rahul, Amit, Suresh, Rahul' })),
    'Rahul, Amit, Suresh'
  );
  assert.equal(
    formatBillStaffSummary(
      makeBill({
        staff_summary: '   ',
        items: [
          { item_type: 'SERVICE', item_id: '1', name: 'Haircut', quantity: 1, unit_price: 500, tax_rate: 0, discount: 0, staff_name: 'Rahul' },
          { item_type: 'SERVICE', item_id: '2', name: 'Facial', quantity: 1, unit_price: 900, tax_rate: 0, discount: 0, staff_name: 'Amit' },
        ],
      })
    ),
    'Rahul, Amit'
  );
  assert.equal(
    formatBillStaffSummary(
      makeBill({
        staff_summary: '',
        items: [
          { item_type: 'SERVICE', item_id: '1', name: 'Haircut', quantity: 1, unit_price: 500, tax_rate: 0, discount: 0, staff_name: null },
        ],
      })
    ),
    null
  );
});

test('UI wiring: History and Billing render ServiceStaffCell with truncation and hover tooltip', () => {
  const appointmentsPage = readSrc('src/pages/Appointments/index.tsx');
  const billingFinancePage = readSrc('src/pages/BillingFinance.tsx');
  const staffCell = readSrc('src/components/billing/ServiceStaffCell.tsx');

  assert.match(appointmentsPage, /collapseAppointmentServiceRows/);
  assert.match(appointmentsPage, /<ServiceStaffCell\s+staffText=\{appt\.service_by\}/);

  assert.match(billingFinancePage, /formatBillStaffSummary/);
  assert.match(billingFinancePage, /<ServiceStaffCell[\s\S]*?staffText=\{formatBillStaffSummary\(bill\)\}/);

  assert.match(staffCell, /\btruncate\b/);
  assert.match(staffCell, /useHover/);
  assert.match(staffCell, /FloatingPortal/);
  assert.match(staffCell, /role:\s*'tooltip'/);
});
