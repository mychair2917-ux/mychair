import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';

const frontendRoot = resolve(import.meta.dirname, '../../..');

function readSrc(relPath: string): string {
  return readFileSync(resolve(frontendRoot, relPath), 'utf8');
}

test('Open in Billing navigates to Billing page with appointmentId and preselectAppointment state', () => {
  const registerPage = readSrc('src/pages/Appointments/AppointmentRegister.tsx');
  const registerPanel = readSrc('src/components/appointments/AppointmentRegisterPanel.tsx');

  assert.match(registerPanel, /onSelectAppointmentForBilling\(appt\)/);
  assert.match(registerPanel, /Open in Billing/);
  assert.match(registerPage, /appointmentId=\$\{encodeURIComponent\(appointmentId\)\}/);
  assert.match(registerPage, /state:\s*\{\s*preselectAppointment:\s*appt\s*\}/);
});

test('Appointment-originated billing uses the same createFrontDeskAppointment flow and stable retry idempotency_key', () => {
  const billingPage = readSrc('src/pages/Appointments/index.tsx');

  // Both walk-in and appointment-originated billing call createAppointment (createFrontDeskAppointment)
  assert.match(billingPage, /appointment_id:\s*selectedAppointmentForBilling\?\.id\s*\|\|\s*undefined/);
  assert.match(billingPage, /booking_source:\s*selectedAppointmentForBilling\s*\?\s*'APPOINTMENT'\s*:\s*'WALK_IN'/);

  // Idempotency key is fingerprinted and reused across retries of the same payload, then cleared on reset
  assert.match(billingPage, /submitIdempotencyKeyRef/);
  assert.match(billingPage, /submitPayloadHashRef/);
  assert.match(billingPage, /idempotency_key:\s*submitIdempotencyKeyRef\.current/);
  assert.match(billingPage, /submitIdempotencyKeyRef\.current\s*=\s*null/);
});

test('createFrontDeskAppointment invalidates Bills, Appointments, Dashboard, MyEarnings, and CustomerAnalytics caches', () => {
  const appointmentsApi = readSrc('src/redux/slices/appointments/appointmentsApi.ts');
  const billingApi = readSrc('src/redux/slices/billing/billingApi.ts');
  const billingFinancePage = readSrc('src/pages/BillingFinance.tsx');
  const billingPage = readSrc('src/pages/Appointments/index.tsx');

  const createBlockMatch = appointmentsApi.match(
    /createFrontDeskAppointment:[\s\S]*?invalidatesTags:\s*\[([\s\S]*?)\]/
  );
  assert.ok(createBlockMatch, 'createFrontDeskAppointment invalidatesTags block must exist');
  const tagsText = createBlockMatch[1];

  for (const tag of [
    "'Appointments'",
    "'Bills'",
    "'Inventory'",
    "'Dashboard'",
    "'CustomerAnalytics'",
    "'Customers'",
    "'Tips'",
    "'MyEarnings'",
  ]) {
    assert.ok(tagsText.includes(tag), `Expected ${tag} in createFrontDeskAppointment invalidatesTags`);
  }

  // History queries provide matching tags so RTK Query refetches automatically after billing
  assert.match(appointmentsApi, /listAppointments:[\s\S]*?providesTags:\s*\['Appointments'\]/);
  assert.match(appointmentsApi, /getBillByAppointment:[\s\S]*?providesTags:\s*\['Bills'\]/);
  assert.match(billingApi, /listBills:[\s\S]*?providesTags:\s*\['Bills'\]/);
  assert.match(billingApi, /getBillingHistory:[\s\S]*?providesTags:\s*\['Bills'\]/);

  // History UIs subscribe to those queries without client-side exclusion of appointment-originated bills
  assert.match(billingPage, /useListAppointmentsQuery\(/);
  assert.match(billingFinancePage, /useListBillsQuery\(/);
  assert.doesNotMatch(billingPage, /booking_source\s*===\s*'WALK_IN'/);
  assert.doesNotMatch(billingFinancePage, /booking_source\s*===\s*'WALK_IN'/);
});
