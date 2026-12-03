import React from 'react';

import { cn } from '../../utils/cn';
import { formatCurrency } from '../../utils/currency';
import type { PaymentBreakdownItem } from '../../redux/slices/appointments/Types';

const METHOD_STYLES: Record<string, string> = {
  CASH: 'bg-emerald-50 text-emerald-700 ring-emerald-200',
  UPI: 'bg-indigo-50 text-indigo-700 ring-indigo-200',
  CARD: 'bg-sky-50 text-sky-700 ring-sky-200',
  LOYALTY: 'bg-purple-50 text-purple-700 ring-purple-200',
  SPLIT: 'bg-amber-50 text-amber-800 ring-amber-200',
};

const METHOD_LABELS: Record<string, string> = {
  CASH: 'Cash',
  UPI: 'UPI',
  CARD: 'Card',
  LOYALTY: 'Loyalty',
  SPLIT: 'Split',
  OTHER: 'Other',
};

export function formatPaymentMethodLabel(method?: string | null): string {
  const upper = (method || '').trim().toUpperCase();
  if (!upper) return '-';
  if (METHOD_LABELS[upper]) return METHOD_LABELS[upper];
  return upper.charAt(0) + upper.slice(1).toLowerCase();
}

export interface PaymentMethodBadgeProps {
  paymentMethod?: string | null;
  paymentMethods?: string[];
  paymentBreakdown?: PaymentBreakdownItem[];
  isSplitPayment?: boolean;
  refundedAmount?: number;
  className?: string;
}

export const PaymentMethodBadge: React.FC<PaymentMethodBadgeProps> = ({
  paymentMethod,
  paymentMethods,
  paymentBreakdown,
  isSplitPayment,
  refundedAmount = 0,
  className,
}) => {
  const breakdown = (paymentBreakdown ?? []).filter((item) => item && item.amount > 0);
  const methods = (paymentMethods ?? []).filter(Boolean);

  if (breakdown.length > 1 || (isSplitPayment && methods.length > 1)) {
    return (
      <div className={cn('flex flex-col gap-1', className)}>
        <span
          className={cn(
            'inline-flex w-fit items-center rounded-full px-2 py-0.5 text-[11px] font-semibold ring-1',
            METHOD_STYLES.SPLIT
          )}
        >
          Split
        </span>
        {breakdown.length > 0 ? (
          <div className="flex flex-wrap gap-1">
            {breakdown.map((entry) => {
              const upper = entry.method.toUpperCase();
              return (
                <span
                  key={upper}
                  className={cn(
                    'inline-flex items-center rounded-md px-1.5 py-0.5 text-[10px] font-medium ring-1',
                    METHOD_STYLES[upper] || 'bg-gray-50 text-gray-700 ring-gray-200'
                  )}
                >
                  {formatPaymentMethodLabel(upper)}: {formatCurrency(entry.amount)}
                </span>
              );
            })}
          </div>
        ) : (
          <span className="text-[11px] text-gray-600">
            {methods.map((m) => formatPaymentMethodLabel(m)).join(' + ')}
          </span>
        )}
        {refundedAmount > 0 && (
          <span className="text-[10px] font-medium text-red-600">
            Refunded {formatCurrency(refundedAmount)}
          </span>
        )}
      </div>
    );
  }

  const singleMethod =
    breakdown[0]?.method ||
    methods[0] ||
    (paymentMethod ? paymentMethod.trim() : '');

  if (!singleMethod) {
    return <span className="text-xs text-gray-400">-</span>;
  }

  const upper = singleMethod.toUpperCase();
  const badgeStyle = METHOD_STYLES[upper] || 'bg-gray-50 text-gray-700 ring-gray-200';

  return (
    <div className={cn('flex flex-col gap-0.5', className)}>
      <span
        className={cn(
          'inline-flex w-fit items-center rounded-full px-2.5 py-0.5 text-[11px] font-semibold ring-1',
          badgeStyle
        )}
      >
        {formatPaymentMethodLabel(upper)}
      </span>
      {refundedAmount > 0 && (
        <span className="text-[10px] font-medium text-red-600">
          Refunded {formatCurrency(refundedAmount)}
        </span>
      )}
    </div>
  );
};

export default PaymentMethodBadge;
