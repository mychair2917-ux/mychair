import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';

const frontendRoot = resolve(import.meta.dirname, '../../../..');

function readSrc(relPath: string): string {
  return readFileSync(resolve(frontendRoot, relPath), 'utf8');
}

test('Frontend refund API endpoint requires and forwards a stable idempotency_key', () => {
  const apiPaths = readSrc('src/redux/slices/api/apiPaths.ts');
  const types = readSrc('src/redux/slices/billing/Types.ts');
  const billingApi = readSrc('src/redux/slices/billing/billingApi.ts');

  assert.match(apiPaths, /PAYMENT_REFUND:\s*\(paymentId:\s*string\)\s*=>\s*`\/billing\/payments\/\$\{paymentId\}\/refund`/);
  assert.match(types, /interface RefundPaymentPayload[\s\S]*idempotency_key:\s*string;/);
  assert.match(billingApi, /recordRefund:\s*builder\.mutation<RefundPaymentRecord,\s*RefundPaymentPayload>/);
  assert.match(billingApi, /idempotency_key:\s*\(idempotency_key \|\| ''\)\.trim\(\) \|\| createRefundIdempotencyKey\(payment_id\)/);
  assert.match(billingApi, /export const createRefundIdempotencyKey/);
});
