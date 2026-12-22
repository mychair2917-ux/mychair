import React from 'react';
import { Download, Printer, ReceiptText, X } from 'lucide-react';
import { Button } from '../common';
import type { BillDetail, TipLineItem } from '../../redux/slices/billing/Types';
import { formatCurrency } from '../../utils/currency';
import { downloadInvoicePDF } from '../../utils/invoicePdf';
import { formatDateTimeIST } from '../../utils/utilities';
import PaymentMethodBadge, { formatPaymentMethodLabel } from './PaymentMethodBadge';

interface InvoiceDetailModalProps {
  detail: BillDetail;
  onClose: () => void;
}

export const InvoiceDetailModal: React.FC<InvoiceDetailModalProps> = ({ detail, onClose }) => {
  const services = detail.services || [];
  const products = detail.products || [];
  const fallbackItems = detail.items || [];
  const tipItems: TipLineItem[] = detail.tips || [];
  const totalTipAmount = Number(detail.tip_amount ?? detail.total_tips ?? 0);

  const resolvedBreakdown = React.useMemo(() => {
    const explicit = (detail.payment_breakdown ?? []).filter(
      (entry) => entry && Number(entry.amount) > 0 && entry.method.toUpperCase() !== 'SPLIT'
    );
    if (explicit.length > 0) return explicit;

    const aggregated = new Map<string, number>();
    for (const payment of detail.payments ?? []) {
      const status = String(payment.status || '').toUpperCase();
      if (status === 'FAILED' || status === 'VOIDED' || status === 'CANCELLED') continue;
      const net = Math.max(Number(payment.amount || 0) - Number(payment.refunded_amount || 0), 0);
      const method = String(payment.method || '').trim().toUpperCase();
      if (!method || method === 'SPLIT' || net <= 0) continue;
      aggregated.set(method, Math.round(((aggregated.get(method) || 0) + net) * 100) / 100);
    }
    if (aggregated.size > 0) {
      return Array.from(aggregated.entries()).map(([method, amount]) => ({ method, amount }));
    }

    const fallbackMethod = String(detail.payment_method || '').trim().toUpperCase();
    const paid = Number(detail.paid_amount || 0);
    if (fallbackMethod && fallbackMethod !== 'SPLIT' && paid > 0) {
      return [{ method: fallbackMethod, amount: paid }];
    }
    return [];
  }, [detail]);

  const lineRows =
    services.length > 0 || products.length > 0
      ? [
          ...services.map((s) => ({
            type: 'Service',
            name: s.name,
            staff: s.staff_name || '-',
            qty: s.quantity,
            rate: s.unit_price,
            discount: s.discount,
            tax: s.tax_amount,
            amount: s.line_total,
          })),
          ...products.map((p) => ({
            type: 'Product',
            name: p.name,
            staff: p.staff_name || '-',
            qty: p.quantity,
            rate: p.unit_price,
            discount: p.discount,
            tax: p.tax_amount,
            amount: p.line_total,
          })),
        ]
      : fallbackItems.map((item) => {
          const base = Number(item.unit_price || 0) * Number(item.quantity || 1) - Number(item.discount || 0);
          // POS prices are tax-inclusive; only add per-item tax when invoice carries additive tax_amount.
          const hasAdditiveTax = Number(detail.tax_amount || 0) > 0.005;
          const tax = hasAdditiveTax ? (base * Number(item.tax_rate || 0)) / 100 : 0;
          return {
            type: item.item_type === 'SERVICE' ? 'Service' : 'Product',
            name: item.name,
            staff: item.staff_name || '-',
            qty: item.quantity,
            rate: item.unit_price,
            discount: item.discount,
            tax,
            amount: base + tax,
          };
        });

  const handleBrowserPrint = () => {
    window.print();
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs print:static print:bg-white print:p-0"
      role="dialog"
      aria-modal="true"
      aria-label={`Invoice ${detail.invoice_number}`}
    >
      <div className="relative flex max-h-[92dvh] w-full max-w-3xl flex-col overflow-hidden rounded-3xl border border-[var(--color-border-soft)] bg-white shadow-2xl print:max-h-none print:rounded-none print:border-0 print:shadow-none">
        {/* Header */}
        <div className="flex flex-col gap-3 border-b border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between sm:px-6 sm:py-4 print:bg-white">
          <div className="flex min-w-0 items-center gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-amber-50 text-[var(--color-brand-gold-dark)] border border-amber-200/70">
              <ReceiptText className="h-5 w-5" />
            </div>
            <div className="min-w-0">
              <h2 className="truncate text-sm sm:text-base font-extrabold tracking-wide text-[var(--color-text-primary)]">
                MYCHAIR – CUSTOMER INVOICE
              </h2>
              <p className="truncate text-xs text-[var(--color-text-secondary)]">
                Invoice #{detail.invoice_number} · {formatDateTimeIST(detail.created_at)}
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center justify-end gap-2 print:hidden">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={handleBrowserPrint}
              icon={<Printer className="h-4 w-4" />}
              className="rounded-xl"
            >
              Print
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={() => downloadInvoicePDF(detail)}
              icon={<Download className="h-4 w-4" />}
              className="rounded-xl bg-[var(--color-brand-gold)] text-white hover:brightness-105"
            >
              Download PDF
            </Button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close invoice preview"
              className="rounded-xl p-2 text-gray-400 transition hover:bg-gray-100 hover:text-gray-700"
            >
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="overflow-y-auto px-4 py-4 sm:px-6 sm:py-5 space-y-5">
          {/* Salon & Customer details */}
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="rounded-2xl border border-[var(--color-border-soft)] bg-gray-50/70 p-4">
              <p className="text-[11px] font-bold uppercase tracking-wider text-gray-500">Salon</p>
              <p className="mt-1 text-sm font-bold text-gray-900">
                {detail.salon?.name || 'MyChair Salon'}
              </p>
              {detail.salon?.phone && (
                <p className="mt-0.5 text-xs text-gray-600">{detail.salon.phone}</p>
              )}
              {detail.salon?.address && (
                <p className="mt-0.5 text-xs text-gray-500">
                  {typeof detail.salon.address === 'string'
                    ? detail.salon.address
                    : Object.values(detail.salon.address)
                        .filter((val): val is string | number => typeof val === 'string' || typeof val === 'number')
                        .map(String)
                        .filter(Boolean)
                        .join(', ')}
                </p>
              )}
            </div>
            <div className="rounded-2xl border border-[var(--color-border-soft)] bg-gray-50/70 p-4">
              <p className="text-[11px] font-bold uppercase tracking-wider text-gray-500">Billed To</p>
              <p className="mt-1 text-sm font-bold text-gray-900">
                {detail.customer?.name || detail.customer_name || 'Walk-in Customer'}
              </p>
              {(detail.customer?.phone || detail.customer_phone) && (
                <p className="mt-0.5 text-xs text-gray-600">
                  {detail.customer?.phone || detail.customer_phone}
                </p>
              )}
              <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs font-medium text-gray-500">
                <span>
                  Status: <span className="font-bold text-gray-800">{detail.payment_status}</span>
                </span>
                <PaymentMethodBadge
                  paymentMethod={detail.payment_method}
                  paymentMethods={detail.payment_methods}
                  paymentBreakdown={resolvedBreakdown}
                  isSplitPayment={detail.is_split_payment || resolvedBreakdown.length > 1}
                  refundedAmount={detail.refunded_amount}
                />
              </div>
            </div>
          </div>

          {/* Line items including Tips below Products */}
          <div className="overflow-hidden rounded-2xl border border-[var(--color-border-soft)]">
            <table className="min-w-full text-sm">
              <thead className="bg-[var(--color-surface-bg)] text-xs font-bold uppercase tracking-wider text-gray-500">
                <tr>
                  <th className="px-4 py-2.5 text-left">Type</th>
                  <th className="px-4 py-2.5 text-left">Particulars</th>
                  <th className="px-4 py-2.5 text-left">Staff</th>
                  <th className="px-4 py-2.5 text-right">Qty</th>
                  <th className="px-4 py-2.5 text-right">Amount</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--color-border-soft)]">
                {lineRows.map((row, idx) => (
                  <tr key={`${row.type}-${idx}`} className="bg-white">
                    <td className="px-4 py-2.5 text-xs font-semibold text-gray-500">{row.type}</td>
                    <td className="px-4 py-2.5 font-medium text-gray-900">{row.name}</td>
                    <td className="px-4 py-2.5 text-xs text-gray-600">{row.staff}</td>
                    <td className="px-4 py-2.5 text-right text-gray-700">{row.qty}</td>
                    <td className="px-4 py-2.5 text-right font-semibold text-gray-900">
                      {formatCurrency(row.amount)}
                    </td>
                  </tr>
                ))}

                {tipItems.map((tip, idx) => (
                  <tr key={tip.tip_id || `tip-${idx}`} className="bg-amber-50/40">
                    <td className="px-4 py-2.5 text-xs font-semibold text-amber-700">Tip</td>
                    <td className="px-4 py-2.5 font-medium text-gray-900">
                      Tip – {tip.staff_name || 'Staff'}
                    </td>
                    <td className="px-4 py-2.5 text-xs text-gray-600">{tip.staff_name || '-'}</td>
                    <td className="px-4 py-2.5 text-right text-gray-700">1</td>
                    <td className="px-4 py-2.5 text-right font-semibold text-gray-900">
                      {formatCurrency(tip.amount)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Summary totals */}
          <div className="flex justify-end">
            <div className="w-full max-w-xs space-y-2 rounded-2xl border border-[var(--color-border-soft)] bg-gray-50/70 p-4 text-sm">
              <div className="flex items-center justify-between text-gray-600">
                <span>Subtotal (Services & Products)</span>
                <span className="font-medium text-gray-900">{formatCurrency(detail.subtotal)}</span>
              </div>
              {Number(detail.discount_amount || 0) > 0 && (
                <div className="flex items-center justify-between text-emerald-700">
                  <span>Discount</span>
                  <span className="font-medium">-{formatCurrency(detail.discount_amount)}</span>
                </div>
              )}
              {Number(detail.tax_amount || 0) > 0 && (
                <div className="flex items-center justify-between text-gray-600">
                  <span>Tax</span>
                  <span className="font-medium text-gray-900">{formatCurrency(detail.tax_amount)}</span>
                </div>
              )}
              {tipItems.length > 0 ? (
                tipItems.map((tip, idx) => (
                  <div
                    key={tip.tip_id || `sum-tip-${idx}`}
                    className="flex items-center justify-between text-amber-800"
                  >
                    <span>Tip – {tip.staff_name || 'Staff'}</span>
                    <span className="font-medium">{formatCurrency(tip.amount)}</span>
                  </div>
                ))
              ) : totalTipAmount > 0 ? (
                <div className="flex items-center justify-between text-amber-800">
                  <span>Tips</span>
                  <span className="font-medium">{formatCurrency(totalTipAmount)}</span>
                </div>
              ) : null}

              <div className="border-t border-[var(--color-border-soft)] pt-2 flex items-center justify-between text-base font-extrabold text-gray-900">
                <span>Grand Total</span>
                <span>{formatCurrency(detail.total_amount)}</span>
              </div>
              <div className="flex items-center justify-between text-emerald-700 font-semibold">
                <span>Amount Paid</span>
                <span>{formatCurrency(detail.paid_amount)}</span>
              </div>
              <div className="flex items-center justify-between text-amber-700 font-semibold">
                <span>Balance Due</span>
                <span>{formatCurrency(detail.remaining_amount)}</span>
              </div>
              {resolvedBreakdown.length > 0 && (
                <div className="mt-2 rounded-xl border border-gray-200/80 bg-gray-50/70 px-3 py-2 space-y-1 text-xs">
                  <p className="font-bold uppercase tracking-wider text-gray-500">
                    Payment Details
                  </p>
                  {resolvedBreakdown.map((entry) => (
                    <div key={entry.method} className="flex items-center justify-between text-gray-700">
                      <span>{formatPaymentMethodLabel(entry.method)}</span>
                      <span className="font-semibold text-gray-900">{formatCurrency(entry.amount)}</span>
                    </div>
                  ))}
                  <div className="flex items-center justify-between border-t border-gray-200 pt-1 font-bold text-emerald-700">
                    <span>Total Paid</span>
                    <span>{formatCurrency(detail.paid_amount)}</span>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Payment history */}
          {detail.payment_history && detail.payment_history.length > 0 && (
            <div className="rounded-2xl border border-[var(--color-border-soft)] p-4">
              <p className="mb-2 text-xs font-bold uppercase tracking-wider text-gray-500">
                Payment History
              </p>
              <div className="space-y-1.5 text-xs text-gray-600">
                {detail.payment_history.map((entry, idx) => (
                  <div key={idx} className="flex items-center justify-between">
                    <span>
                      #{entry.installment_number} · {entry.method || '-'} — {entry.note || 'Payment'}
                      {entry.payment_date ? ` (${formatDateTimeIST(entry.payment_date)})` : ''}
                    </span>
                    <span className="font-semibold text-gray-900">
                      {formatCurrency(entry.amount)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

export default InvoiceDetailModal;
