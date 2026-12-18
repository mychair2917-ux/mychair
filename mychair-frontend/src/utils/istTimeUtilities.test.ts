import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';

import {
  calculateIstMembershipPeriod,
  convertUtcToLocal,
  formatDateDMY,
  formatDateRange,
  formatDateTimeIST,
  formatDateToStartOrEndOfDay,
  formatTimeIST,
  formatTimeTo12Hour,
  getCurrentIstMonthYear,
  getIstYearOptions,
  istDateTimeInputToUtcIso,
  istDateTimeToUtcIso,
  parseUtcDate,
  toDateInputValue,
  toDateTimeInputValue,
} from './utilities.ts';

const frontendRoot = resolve(import.meta.dirname, '../..');

function readSrc(relPath: string): string {
  return readFileSync(resolve(frontendRoot, relPath), 'utf8');
}

test('formatDateDMY, formatTimeIST, formatDateTimeIST enforce DD-MM-YYYY and HH:MM AM/PM in IST without double conversion', () => {
  // 2026-12-16T10:30:00Z == 16-12-2026 04:00 PM IST
  const utcZ = '2026-12-16T10:30:00Z';
  const utcOffset = '2026-12-16T10:30:00+00:00';
  const istOffset = '2026-12-16T16:00:00+05:30';
  const legacyNaiveUtc = '2026-12-16T10:30:00';

  for (const input of [utcZ, utcOffset, istOffset, legacyNaiveUtc]) {
    assert.equal(formatDateDMY(input), '16-12-2026');
    assert.equal(formatTimeIST(input), '04:00 PM');
    assert.equal(formatDateTimeIST(input), '16-12-2026, 04:00 PM');
  }

  assert.equal(convertUtcToLocal(utcZ), '16-12-2026');
  assert.equal(convertUtcToLocal(utcZ, true), '16-12-2026, 04:00 PM');
});

test('midnight IST boundary crossings shift calendar date accurately', () => {
  // 2026-12-16T18:29:00Z == 2026-12-16 11:59 PM IST
  assert.equal(formatDateDMY('2026-12-16T18:29:00Z'), '16-12-2026');
  assert.equal(formatTimeIST('2026-12-16T18:29:00Z'), '11:59 PM');

  // 2026-12-16T18:31:00Z == 2026-12-17 12:01 AM IST
  assert.equal(formatDateDMY('2026-12-16T18:31:00Z'), '17-12-2026');
  assert.equal(formatTimeIST('2026-12-16T18:31:00Z'), '12:01 AM');

  assert.equal(toDateInputValue('2026-12-16T18:31:00Z'), '2026-12-17');
  assert.equal(toDateTimeInputValue('2026-12-16T18:31:00Z'), '2026-12-17T00:01');
});

test('date-only strings and IST filter boundaries anchor to Asia/Kolkata', () => {
  assert.equal(formatDateDMY('2026-12-16'), '16-12-2026');
  assert.deepEqual(formatDateRange('2026-12-01', '2026-12-16'), ['01-12-2026', '16-12-2026']);

  // Start and end of 2026-12-16 IST converted to UTC ISO
  assert.equal(formatDateToStartOrEndOfDay('2026-12-16', 'start'), '2026-12-15T18:30:00.000Z');
  assert.equal(formatDateToStartOrEndOfDay('2026-12-16', 'end'), '2026-12-16T18:29:59.999Z');

  assert.equal(istDateTimeToUtcIso('2026-12-16', '00:00:00'), '2026-12-15T18:30:00.000Z');
  assert.equal(istDateTimeToUtcIso('2026-12-16', '16:00:00'), '2026-12-16T10:30:00.000Z');

  assert.equal(formatTimeTo12Hour(null, '2026-12-16T10:30:00Z'), '04:00 PM');
  assert.equal(formatTimeTo12Hour(null, '2026-12-16T10:30:00'), '04:00 PM');
  assert.ok(parseUtcDate('2026-12-16T10:30:00Z') instanceof Date);
});

test('Billing History, Appointments History & Bills, Invoice Modal, and Invoice PDF share centralized IST display of billing creation timestamp', () => {
  const appointmentsSrc = readSrc('src/pages/Appointments/index.tsx');
  const billingSrc = readSrc('src/pages/BillingFinance.tsx');
  const invoiceModalSrc = readSrc('src/components/billing/InvoiceDetailModal.tsx');
  const invoicePdfSrc = readSrc('src/utils/invoicePdf.ts');

  // Appointments History & Bills prioritizes backend billing creation timestamp over scheduled start_datetime
  assert.match(appointmentsSrc, /useState\('billing_created_at'\)/);
  assert.match(appointmentsSrc, /appt\.billing_created_at\s*\|\|\s*appt\.invoice_created_at/);
  assert.doesNotMatch(appointmentsSrc, /\$\{value\}\+05:30/);

  // Scheduling panel preserves start_datetime / appointment_time instead of billing_created_at
  const registerPanelSrc = readSrc('src/components/appointments/AppointmentRegisterPanel.tsx');
  assert.doesNotMatch(registerPanelSrc, /billing_created_at/);
  assert.match(registerPanelSrc, /formatTimeTo12Hour\(appt\.appointment_time,\s*appt\.start_datetime\)/);

  // Billing History, Invoice Modal, and PDF render both DD-MM-YYYY date and IST time via utilities
  assert.match(billingSrc, /formatTimeIST\(bill\.created_at\)/);
  assert.match(invoiceModalSrc, /formatDateTimeIST\(detail\.created_at\)/);
  assert.match(invoicePdfSrc, /formatDateTimeIST\(bill\.created_at\)/);
});

test('notifications filters, scheduled campaigns, IST New Year options, earnings, notifications hook, and membership helpers work under non-IST timezone', () => {
  // 18 Dec 2026, 3:30 PM IST (datetime-local) -> 10:00:00.000Z
  assert.equal(istDateTimeInputToUtcIso('2026-12-18T15:30'), '2026-12-18T10:00:00.000Z');
  // 19 Dec 2026, 12:05 AM IST -> 18 Dec 2026, 18:35:00.000Z
  assert.equal(istDateTimeInputToUtcIso('2026-12-19T00:05'), '2026-12-18T18:35:00.000Z');

  // IST New Year boundary: 2026-12-31T20:00:00Z is 2027-01-01 01:30 AM IST (still Dec 31 in America/New_York)
  const istNewYearUtc = new Date('2026-12-31T20:00:00Z');
  assert.deepEqual(getCurrentIstMonthYear(istNewYearUtc), { year: 2027, month: 1, day: 1 });
  const years = getIstYearOptions(2, 1, istNewYearUtc);
  assert.equal(years[0].value, '2028');
  assert.equal(years[1].value, '2027');

  // IST membership period calculation across midnight boundary without browser-local Date mutation
  const period = calculateIstMembershipPeriod({
    durationNum: 1,
    durationUnit: 'Years',
    referenceDate: istNewYearUtc,
  });
  assert.equal(period.startInput, '2027-01-01');
  assert.equal(period.endInput, '2027-12-31');

  const notifPageSrc = readSrc('src/pages/NotificationsCommunication/index.tsx');
  assert.match(notifPageSrc, /formatDateToStartOrEndOfDay\(dateFrom,\s*'start'\)/);
  assert.match(notifPageSrc, /formatDateToStartOrEndOfDay\(dateTo,\s*'end'\)/);
  assert.match(notifPageSrc, /istDateTimeInputToUtcIso\(campaignForm\.scheduled_for\)/);

  const apptNotifHookSrc = readSrc('src/hooks/useAppointmentNotifications.ts');
  assert.match(apptNotifHookSrc, /parseUtcDate\(appt\.start_datetime\)/);
  assert.match(apptNotifHookSrc, /formatTimeTo12Hour\(appt\.appointment_time,\s*appt\.start_datetime\)/);

  const payrollSrc = readSrc('src/components/payroll/PayrollSection.tsx');
  const staffEarnSrc = readSrc('src/pages/MyEarnings/StaffMyEarnings.tsx');
  const ownerEarnSrc = readSrc('src/pages/MyEarnings/OwnerSalonEarnings.tsx');
  for (const src of [payrollSrc, staffEarnSrc, ownerEarnSrc]) {
    assert.match(src, /getIstYearOptions/);
    assert.doesNotMatch(src, /new Date\(\)\.getFullYear\(\)/);
  }
});
