import React, { useState } from 'react';
import {
  Activity,
  CheckCircle2,
  Clock,
  Coins,
  Phone,
  RefreshCw,
  Send,
  Timer,
  XCircle,
} from 'lucide-react';

import {
  useGetWhatsAppConfigQuery,
  useGetWhatsAppStatusQuery,
  useGetWhatsAppUsageLedgerQuery,
  useGetWhatsAppUsageSummaryQuery,
  type WhatsAppUsageLedgerItem,
} from '../../redux/slices/whatsapp/whatsappApi';
import {
  formatWhatsAppCurrency,
  getBillingPeriodOptions,
  getCurrentBillingPeriod,
} from '../../utils/whatsappHelpers';
import { formatDateTimeIST } from '../../utils/utilities';
import { Button, CommonCard, CommonTable, Input, Select, type CommonTableColumn } from '../common';

interface WhatsAppUsageDashboardProps {
  salonId: string;
}

export const WhatsAppUsageDashboard: React.FC<WhatsAppUsageDashboardProps> = ({ salonId }) => {
  const [billingPeriod, setBillingPeriod] = useState<string>(getCurrentBillingPeriod());
  const [startDate, setStartDate] = useState<string>('');
  const [endDate, setEndDate] = useState<string>('');
  const [ledgerPage, setLedgerPage] = useState<number>(1);
  const periodOptions = [
    { value: 'ALL', label: 'All Billing Periods' },
    ...getBillingPeriodOptions(6),
  ];
  const effectivePeriod = billingPeriod === 'ALL' ? undefined : billingPeriod;

  const { data: configRes } = useGetWhatsAppConfigQuery();
  const { data: statusRes } = useGetWhatsAppStatusQuery({ salonId });
  const {
    data: summaryRes,
    isLoading: isSummaryLoading,
    isError: isSummaryError,
    refetch: refetchSummary,
  } = useGetWhatsAppUsageSummaryQuery({
    salonId,
    billingPeriod: effectivePeriod,
    startDate: startDate || undefined,
    endDate: endDate || undefined,
  });

  const {
    data: ledgerRes,
    isLoading: isLedgerLoading,
    refetch: refetchLedger,
  } = useGetWhatsAppUsageLedgerQuery({
    salonId,
    billingPeriod: effectivePeriod,
    page: ledgerPage,
    limit: 15,
  });

  const config = configRes?.data;
  const account = statusRes?.data;
  const summary = summaryRes?.data;
  const ledger = ledgerRes?.data;

  const isOwnMode = (summary?.connection_mode || account?.connection_mode) === 'OWN_NUMBER';
  const resolvedSenderNumber =
    summary?.sender_number ||
    account?.sender_number ||
    (isOwnMode ? account?.business_phone_number : config?.central_phone_number) ||
    null;
  const senderLabel = isOwnMode
    ? resolvedSenderNumber || 'Own Number (Unlinked)'
    : resolvedSenderNumber
      ? `${resolvedSenderNumber} (MyChair Shared Number)`
      : 'MyChair Shared Central Number (Pending setup)';

  const ledgerColumns: CommonTableColumn<WhatsAppUsageLedgerItem>[] = [
    {
      key: 'recipient_number',
      header: 'Recipient',
      render: (row) => <span className="font-mono text-xs">{row.recipient_number}</span>,
    },
    {
      key: 'message_purpose',
      header: 'Purpose / Category',
      render: (row) => (
        <div>
          <div className="text-xs font-semibold text-[var(--color-text-primary)]">
            {row.message_purpose || 'GENERAL'}
          </div>
          <div className="text-[11px] text-[var(--color-text-secondary)]">
            {row.template_name || '-'} · {row.template_category || 'UTILITY'}
          </div>
        </div>
      ),
    },
    {
      key: 'connection_mode',
      header: 'Sender Mode',
      render: (row) => (
        <div>
          <span className="text-xs font-medium">
            {row.connection_mode === 'OWN_NUMBER' ? 'Own Number' : 'MyChair Shared'}
          </span>
          {row.sender_number && (
            <div className="font-mono text-[11px] text-[var(--color-text-secondary)]">
              {row.sender_number}
            </div>
          )}
        </div>
      ),
    },
    {
      key: 'provider_status',
      header: 'Status',
      render: (row) => {
        const st = (row.provider_status || '').toUpperCase();
        const tone =
          st === 'DELIVERED' || st === 'READ'
            ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
            : st === 'FAILED' || st === 'REFUNDED'
              ? 'border-red-200 bg-red-50 text-red-700'
              : st === 'SENT'
                ? 'border-blue-200 bg-blue-50 text-blue-700'
                : 'border-amber-200 bg-amber-50 text-amber-800';
        return (
          <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-xs font-semibold ${tone}`}>
            {st || 'QUEUED'}
          </span>
        );
      },
    },
    {
      key: 'cost',
      header: 'Est. / Actual Cost',
      render: (row) => (
        <div className="text-xs">
          <div className="font-semibold text-[var(--color-text-primary)]">
            {row.billable
              ? formatWhatsAppCurrency(row.actual_cost ?? row.estimated_cost, row.currency)
              : formatWhatsAppCurrency(0, row.currency)}
          </div>
          <div className="text-[11px] text-[var(--color-text-secondary)]">
            Est: {formatWhatsAppCurrency(row.estimated_cost, row.currency)}
            {row.actual_cost != null ? ` · Act: ${formatWhatsAppCurrency(row.actual_cost, row.currency)}` : ''}
          </div>
        </div>
      ),
    },
    {
      key: 'sent_at',
      header: 'Timestamp',
      render: (row) => (
        <span className="text-xs text-[var(--color-text-secondary)]">
          {row.sent_at ? formatDateTimeIST(row.sent_at) : '-'}
        </span>
      ),
    },
  ];

  return (
    <div className="space-y-6">
      <CommonCard
        title={
          <span className="flex items-center gap-2">
            <Activity className="h-5 w-5 text-[var(--color-brand-gold-dark)]" />
            WhatsApp Usage & Cost Overview
          </span>
        }
        subtitle="Usage counts and cost metrics returned directly from this salon's backend billing ledger and message logs."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <div className="w-44">
              <Select
                options={periodOptions}
                value={billingPeriod}
                onChange={(e) => {
                  setBillingPeriod(e.target.value);
                  setLedgerPage(1);
                }}
              />
            </div>
            <div className="w-36">
              <Input
                type="date"
                autoTitleCase={false}
                aria-label="Usage start date"
                value={startDate}
                onChange={(e) => setStartDate(e.target.value)}
              />
            </div>
            <div className="w-36">
              <Input
                type="date"
                autoTitleCase={false}
                aria-label="Usage end date"
                value={endDate}
                onChange={(e) => setEndDate(e.target.value)}
              />
            </div>
            {(startDate || endDate) && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setStartDate('');
                  setEndDate('');
                }}
              >
                Clear Dates
              </Button>
            )}
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                refetchSummary();
                refetchLedger();
              }}
            >
              <RefreshCw className="h-4 w-4" />
              Refresh
            </Button>
          </div>
        }
      >
        {isSummaryError ? (
          <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">
            Unable to load WhatsApp usage summary. Verify your date filter or permissions and retry.
          </div>
        ) : (
          <div className="space-y-5">
            {/* Active Mode & Sender Banner */}
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] px-4 py-3 text-xs">
              <div className="flex items-center gap-2">
                <Phone className="h-4 w-4 text-[var(--color-brand-gold-dark)]" />
                <span>
                  Current Connection Mode:{' '}
                  <strong className="text-[var(--color-text-primary)]">
                    {isOwnMode ? 'Own Number' : 'MyChair Shared Number'}
                  </strong>
                </span>
              </div>
              <div>
                Connected Sender Number:{' '}
                <strong className="font-mono text-[var(--color-text-primary)]">{senderLabel}</strong>
              </div>
            </div>

            {/* KPI Cards */}
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-6">
              <div className="rounded-2xl border border-[var(--color-border-soft)] bg-white p-4">
                <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
                  <span>Sent Today</span>
                  <Clock className="h-4 w-4 text-[var(--color-brand-gold-dark)]" />
                </div>
                <div className="mt-2 text-2xl font-bold text-[var(--color-text-primary)]">
                  {isSummaryLoading ? '—' : summary?.sent_today ?? 0}
                </div>
                <div className="mt-1 text-xs text-[var(--color-text-secondary)]">
                  {summary?.timezone ? `${summary.timezone} today` : 'Asia/Kolkata today'}
                </div>
              </div>

              <div className="rounded-2xl border border-[var(--color-border-soft)] bg-white p-4">
                <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
                  <span>Sent (Period)</span>
                  <Send className="h-4 w-4 text-blue-600" />
                </div>
                <div className="mt-2 text-2xl font-bold text-[var(--color-text-primary)]">
                  {isSummaryLoading ? '—' : summary?.sent_messages ?? 0}
                </div>
                <div className="mt-1 text-xs text-[var(--color-text-secondary)]">
                  Total logged: {summary?.total_messages ?? 0}
                </div>
              </div>

              <div className="rounded-2xl border border-[var(--color-border-soft)] bg-white p-4">
                <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
                  <span>Delivered &amp; Read</span>
                  <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                </div>
                <div className="mt-2 text-2xl font-bold text-emerald-700">
                  {isSummaryLoading ? '—' : summary?.delivered_messages ?? 0}
                </div>
                <div className="mt-1 text-xs text-[var(--color-text-secondary)]">
                  Read: {summary?.read_messages ?? 0}
                </div>
              </div>

              <div className="rounded-2xl border border-[var(--color-border-soft)] bg-white p-4">
                <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
                  <span>Pending</span>
                  <Timer className="h-4 w-4 text-amber-600" />
                </div>
                <div className="mt-2 text-2xl font-bold text-amber-700">
                  {isSummaryLoading ? '—' : summary?.pending_messages ?? 0}
                </div>
                <div className="mt-1 text-xs text-[var(--color-text-secondary)]">Queued / Sending</div>
              </div>

              <div className="rounded-2xl border border-[var(--color-border-soft)] bg-white p-4">
                <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
                  <span>Failed</span>
                  <XCircle className="h-4 w-4 text-red-600" />
                </div>
                <div className="mt-2 text-2xl font-bold text-red-700">
                  {isSummaryLoading ? '—' : summary?.failed_messages ?? 0}
                </div>
                <div className="mt-1 text-xs text-[var(--color-text-secondary)]">
                  Billable: {summary?.billable_messages ?? 0}
                </div>
              </div>

              <div className="rounded-2xl border border-[var(--color-border-soft)] bg-white p-4">
                <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
                  <span>Usage Cost</span>
                  <Coins className="h-4 w-4 text-[var(--color-brand-gold-dark)]" />
                </div>
                <div className="mt-2 text-xl font-bold text-[var(--color-text-primary)]">
                  {isSummaryLoading
                    ? '—'
                    : formatWhatsAppCurrency(summary?.estimated_cost, summary?.currency)}
                </div>
                <div className="mt-1 text-xs text-[var(--color-text-secondary)]">
                  Actual: {formatWhatsAppCurrency(summary?.actual_cost, summary?.currency)}
                </div>
              </div>
            </div>

            {/* Breakdown by Category */}
            {summary?.by_category && Object.keys(summary.by_category).length > 0 && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                {Object.entries(summary.by_category).map(([cat, bucket]) => (
                  <div
                    key={cat}
                    className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-3.5 text-xs"
                  >
                    <div className="font-semibold text-[var(--color-text-primary)]">{cat}</div>
                    <div className="mt-1 flex justify-between text-[var(--color-text-secondary)]">
                      <span>Count: {bucket.count}</span>
                      <span>Billable: {bucket.billable}</span>
                    </div>
                    <div className="mt-1 font-semibold text-[var(--color-brand-gold-dark)]">
                      {formatWhatsAppCurrency(bucket.estimated_cost, summary.currency)}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </CommonCard>

      {/* Per-Message Usage Ledger */}
      <CommonTable
        title="Salon WhatsApp Usage Ledger"
        subtitle="Per-message billing and delivery breakdown scoped strictly to this salon."
        data={ledger?.items ?? []}
        columns={ledgerColumns}
        rowKey={(row) => row.id}
        loading={isLedgerLoading}
        emptyTitle="No WhatsApp usage records"
        emptyDescription="No billable or queued WhatsApp messages were found for the selected billing period."
        pagination
        manualPagination
        page={ledger?.page ?? ledgerPage}
        pageSize={ledger?.limit ?? 15}
        totalItems={ledger?.total ?? 0}
        onPageChange={(nextPage) => setLedgerPage(nextPage)}
      />
    </div>
  );
};

export default WhatsAppUsageDashboard;
