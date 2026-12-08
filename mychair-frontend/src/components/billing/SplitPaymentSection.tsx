import React, { useMemo } from 'react';

import type { PaymentBreakdownItem } from '../../redux/slices/appointments/Types';
import { cn } from '../../utils/cn';
import { formatCurrency } from '../../utils/currency';

export interface SplitAmountsState {
  cash: string;
  upi: string;
  card: string;
}

export interface SplitPaymentValidationResult {
  valid: boolean;
  error: string | null;
  allocatedTotal: number;
  remaining: number;
  exceedsTotal: boolean;
  breakdown: PaymentBreakdownItem[];
}

export const EMPTY_SPLIT_AMOUNTS: SplitAmountsState = {
  cash: '',
  upi: '',
  card: '',
};

export function roundCurrency(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.round((value + Number.EPSILON) * 100) / 100;
}

function parseSplitField(raw: string, label: string): { valid: boolean; value: number; error?: string } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { valid: true, value: 0 };
  }
  if (!/^-?\d*(\.\d+)?$/.test(trimmed)) {
    return { valid: false, value: 0, error: `${label} amount must be a valid number.` };
  }
  const num = Number(trimmed);
  if (!Number.isFinite(num)) {
    return { valid: false, value: 0, error: `${label} amount must be a valid number.` };
  }
  if (num < 0) {
    return { valid: false, value: 0, error: `${label} amount cannot be negative.` };
  }
  const decimalPart = trimmed.split('.')[1];
  if (decimalPart && decimalPart.length > 2) {
    return { valid: false, value: 0, error: `${label} amount can have at most 2 decimal places.` };
  }
  return { valid: true, value: roundCurrency(num) };
}

export function buildSplitPaymentPayload(amounts: SplitAmountsState): PaymentBreakdownItem[] {
  const fields: Array<{ method: 'CASH' | 'UPI' | 'CARD'; raw: string }> = [
    { method: 'CASH', raw: amounts.cash },
    { method: 'UPI', raw: amounts.upi },
    { method: 'CARD', raw: amounts.card },
  ];
  const breakdown: PaymentBreakdownItem[] = [];
  for (const field of fields) {
    const num = Number((field.raw || '').trim() || '0');
    if (Number.isFinite(num) && num > 0) {
      breakdown.push({ method: field.method, amount: roundCurrency(num) });
    }
  }
  return breakdown;
}

export function splitAmountsFromBreakdown(
  breakdown?: Array<{ method?: string | null; amount: number }> | null,
  fallbackMethod?: string | null,
  fallbackPaid?: number
): SplitAmountsState {
  const next: SplitAmountsState = { cash: '', upi: '', card: '' };
  const items = (breakdown ?? []).filter((entry) => entry && Number(entry.amount) > 0);
  if (items.length > 0) {
    for (const entry of items) {
      const method = String(entry.method || '').trim().toUpperCase();
      const rounded = roundCurrency(Number(entry.amount) || 0);
      if (rounded <= 0) continue;
      if (method === 'CASH') next.cash = String(rounded);
      else if (method === 'UPI') next.upi = String(rounded);
      else if (method === 'CARD') next.card = String(rounded);
    }
    return next;
  }

  const fallbackAmt = roundCurrency(Number(fallbackPaid) || 0);
  const method = String(fallbackMethod || '').trim().toUpperCase();
  if (fallbackAmt > 0) {
    if (method === 'CASH') next.cash = String(fallbackAmt);
    else if (method === 'UPI') next.upi = String(fallbackAmt);
    else if (method === 'CARD') next.card = String(fallbackAmt);
  }
  return next;
}

export function validateSplitPaymentAllocation(
  amounts: SplitAmountsState,
  billTotal: number,
  paymentStatus: string = 'PAID'
): SplitPaymentValidationResult {
  const normalizedBillTotal = roundCurrency(Math.max(Number(billTotal) || 0, 0));
  const parsedCash = parseSplitField(amounts.cash, 'Cash');
  const parsedUpi = parseSplitField(amounts.upi, 'UPI');
  const parsedCard = parseSplitField(amounts.card, 'Card');

  const allocatedTotal = roundCurrency(
    (parsedCash.valid ? parsedCash.value : 0) +
      (parsedUpi.valid ? parsedUpi.value : 0) +
      (parsedCard.valid ? parsedCard.value : 0)
  );
  const rawRemaining = roundCurrency(normalizedBillTotal - allocatedTotal);
  const remaining = Math.max(rawRemaining, 0);
  const exceedsTotal = allocatedTotal > normalizedBillTotal + 0.005;

  const breakdown: PaymentBreakdownItem[] = [];
  if (parsedCash.valid && parsedCash.value > 0) {
    breakdown.push({ method: 'CASH', amount: parsedCash.value });
  }
  if (parsedUpi.valid && parsedUpi.value > 0) {
    breakdown.push({ method: 'UPI', amount: parsedUpi.value });
  }
  if (parsedCard.valid && parsedCard.value > 0) {
    breakdown.push({ method: 'CARD', amount: parsedCard.value });
  }

  const firstFieldError = parsedCash.error || parsedUpi.error || parsedCard.error;
  if (firstFieldError) {
    return {
      valid: false,
      error: firstFieldError,
      allocatedTotal,
      remaining,
      exceedsTotal,
      breakdown,
    };
  }

  if (exceedsTotal) {
    return {
      valid: false,
      error: `Allocated total (${formatCurrency(allocatedTotal)}) cannot exceed bill amount (${formatCurrency(normalizedBillTotal)}).`,
      allocatedTotal,
      remaining: 0,
      exceedsTotal: true,
      breakdown,
    };
  }

  const statusUpper = String(paymentStatus || '').trim().toUpperCase();
  if (statusUpper === 'PAID') {
    if (normalizedBillTotal > 0 && breakdown.length < 2) {
      return {
        valid: false,
        error: 'Enter positive amounts in at least 2 payment methods for Split Payment.',
        allocatedTotal,
        remaining,
        exceedsTotal: false,
        breakdown,
      };
    }
    if (allocatedTotal + 0.005 < normalizedBillTotal) {
      return {
        valid: false,
        error: `Allocated amount (${formatCurrency(allocatedTotal)}) must match the bill total (${formatCurrency(normalizedBillTotal)}) when marking as Paid.`,
        allocatedTotal,
        remaining,
        exceedsTotal: false,
        breakdown,
      };
    }
  } else if (statusUpper === 'PARTIALLY_PAID') {
    if (breakdown.length < 2) {
      return {
        valid: false,
        error: 'Enter positive amounts in at least 2 payment methods for Split Payment.',
        allocatedTotal,
        remaining,
        exceedsTotal: false,
        breakdown,
      };
    }
    if (allocatedTotal <= 0) {
      return {
        valid: false,
        error: 'Partial payment amount must be greater than ₹0.',
        allocatedTotal,
        remaining,
        exceedsTotal: false,
        breakdown,
      };
    }
  }

  return {
    valid: true,
    error: null,
    allocatedTotal,
    remaining,
    exceedsTotal: false,
    breakdown,
  };
}

export interface SplitPaymentSectionProps {
  billTotal: number;
  amounts: SplitAmountsState;
  onChange: (next: SplitAmountsState) => void;
  paymentStatus?: string;
  disabled?: boolean;
  compact?: boolean;
  className?: string;
}

export const SplitPaymentSection: React.FC<SplitPaymentSectionProps> = ({
  billTotal,
  amounts,
  onChange,
  paymentStatus = 'PAID',
  disabled = false,
  compact = false,
  className,
}) => {
  const validation = useMemo(
    () => validateSplitPaymentAllocation(amounts, billTotal, paymentStatus),
    [amounts, billTotal, paymentStatus]
  );

  const normalizedBillTotal = roundCurrency(Math.max(Number(billTotal) || 0, 0));
  const isFullyPaid =
    !validation.exceedsTotal &&
    normalizedBillTotal > 0 &&
    Math.abs(validation.allocatedTotal - normalizedBillTotal) <= 0.005;
  const isPartial = !validation.exceedsTotal && validation.allocatedTotal > 0 && !isFullyPaid;

  const statusBadge = validation.exceedsTotal
    ? { label: 'Exceeds Total', cls: 'bg-red-100 text-red-700 border-red-200' }
    : isFullyPaid
    ? { label: 'Paid in Full', cls: 'bg-emerald-100 text-emerald-700 border-emerald-200' }
    : isPartial
    ? { label: 'Partially Paid', cls: 'bg-amber-100 text-amber-800 border-amber-200' }
    : { label: 'Unpaid', cls: 'bg-gray-100 text-gray-700 border-gray-200' };

  const handleFieldChange = (field: keyof SplitAmountsState, value: string) => {
    onChange({
      ...amounts,
      [field]: value,
    });
  };

  const fields: Array<{ key: keyof SplitAmountsState; label: string }> = [
    { key: 'cash', label: 'Cash' },
    { key: 'upi', label: 'UPI' },
    { key: 'card', label: 'Card' },
  ];

  return (
    <div
      className={cn(
        'rounded-lg border border-gray-200 bg-gray-50/70',
        compact ? 'p-3 space-y-2.5' : 'p-3.5 space-y-3',
        className
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-gray-700">
          Split Payment Breakdown
        </span>
        <span
          className={cn(
            'inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-semibold',
            statusBadge.cls
          )}
        >
          {statusBadge.label}
        </span>
      </div>

      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
        {fields.map(({ key, label }) => (
          <div key={key}>
            <label
              htmlFor={`split-payment-${key}`}
              className="mb-1 block text-xs font-medium text-gray-600"
            >
              {label}
            </label>
            <div className="relative">
              <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-xs font-medium text-gray-400">
                ₹
              </span>
              <input
                id={`split-payment-${key}`}
                type="number"
                min="0"
                step="0.01"
                inputMode="decimal"
                disabled={disabled}
                value={amounts[key]}
                onChange={(e) => handleFieldChange(key, e.target.value)}
                placeholder="0"
                className="w-full rounded-lg border border-gray-300 bg-white py-1.5 pl-6 pr-2.5 text-sm text-gray-900 focus:border-pink-500 focus:outline-none focus:ring-1 focus:ring-pink-500 disabled:bg-gray-100"
              />
            </div>
          </div>
        ))}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-200 pt-2 text-xs">
        <div className="flex items-center gap-3">
          <span className="text-gray-600">
            Total Allocated:{' '}
            <strong
              className={cn(
                validation.exceedsTotal ? 'text-red-600' : 'text-gray-900'
              )}
            >
              {formatCurrency(validation.allocatedTotal)}
            </strong>
          </span>
          <span className="text-gray-600">
            Remaining:{' '}
            <strong
              className={cn(
                validation.exceedsTotal
                  ? 'text-red-600'
                  : validation.remaining > 0
                  ? 'text-amber-700'
                  : 'text-emerald-700'
              )}
            >
              {formatCurrency(validation.remaining)}
            </strong>
          </span>
        </div>
        <span className="text-[11px] text-gray-500">
          Bill: {formatCurrency(normalizedBillTotal)}
        </span>
      </div>

      {validation.error && (
        <p className="rounded-md bg-red-50 px-2.5 py-1.5 text-xs font-medium text-red-700">
          {validation.error}
        </p>
      )}
    </div>
  );
};
