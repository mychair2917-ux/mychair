import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Eye,
  HandCoins,
  History,
  IndianRupee,
  RefreshCw,
  Search,
  Wallet,
  X,
} from 'lucide-react';

import { Button, Input, Select } from '../common';
import { showToast } from '../common/Toast/toastService';
import InvoiceDetailModal from './InvoiceDetailModal';
import { useAppSelector } from '../../redux/hooks';
import {
  useGetStaffTipsSummaryQuery,
  useGetTipsSummaryQuery,
  useLazyGetBillDetailQuery,
  useListTipAdjustmentsQuery,
  useListTipPayoutsQuery,
  useListTipsLedgerQuery,
  useRecordTipPayoutMutation,
  useSettleTipAdjustmentMutation,
} from '../../redux/slices/billing/billingApi';
import type {
  BillDetail,
  StaffTipSummaryRow,
  TipQueryParams,
} from '../../redux/slices/billing/Types';
import { canEditAppointment } from '../appointments/EditAppointmentModal';
import { getApiErrorMessage } from '../../utils/apiErrors';
import { cn } from '../../utils/cn';
import { formatCurrency } from '../../utils/currency';
import { formatDateDMY, getTodayIstDateStr, istDateTimeToUtcIso } from '../../utils/utilities';

interface TipsManagementSectionProps {
  salonId: string;
  activeTab: string;
}

const PERIOD_OPTIONS = [
  { value: 'this_month', label: 'This Month' },
  { value: 'today', label: 'Today' },
  { value: 'yesterday', label: 'Yesterday' },
  { value: 'this_week', label: 'This Week' },
  { value: 'custom', label: 'Custom Range' },
];

const PAYOUT_METHOD_OPTIONS = [
  { value: 'CASH', label: 'Cash' },
  { value: 'UPI', label: 'UPI' },
  { value: 'BANK_TRANSFER', label: 'Bank Transfer' },
  { value: 'CARD', label: 'Card' },
  { value: 'OTHER', label: 'Other' },
];

const COLLECTION_STATUS_STYLES: Record<string, string> = {
  COLLECTED: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  PARTIALLY_COLLECTED: 'bg-violet-50 text-violet-700 border-violet-200',
  PARTIALLY_REFUNDED: 'bg-orange-50 text-orange-700 border-orange-200',
  PENDING: 'bg-amber-50 text-amber-700 border-amber-200',
  REFUNDED: 'bg-rose-50 text-rose-700 border-rose-200',
  CANCELLED: 'bg-gray-100 text-gray-600 border-gray-200',
};

const PAYOUT_STATUS_STYLES: Record<string, string> = {
  PAID: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  PARTIALLY_PAID: 'bg-blue-50 text-blue-700 border-blue-200',
  UNPAID: 'bg-amber-50 text-amber-700 border-amber-200',
  RECOVERABLE: 'bg-rose-50 text-rose-700 border-rose-200',
  CANCELLED: 'bg-gray-100 text-gray-600 border-gray-200',
};

const todayIsoDate = (): string => getTodayIstDateStr();

export const TipsManagementSection: React.FC<TipsManagementSectionProps> = ({
  salonId,
  activeTab,
}) => {
  const userRole = useAppSelector((state) => state.auth.user?.role);
  const canManagePayouts = canEditAppointment(userRole);

  const [period, setPeriod] = useState<string>('this_month');
  const [startDate, setStartDate] = useState<string>('');
  const [endDate, setEndDate] = useState<string>('');
  const [staffFilter, setStaffFilter] = useState<string>('');
  const [collectionStatusFilter, setCollectionStatusFilter] = useState<string>('');
  const [payoutStatusFilter, setPayoutStatusFilter] = useState<string>('');
  const [search, setSearch] = useState<string>('');
  const [ledgerPage, setLedgerPage] = useState<number>(1);
  const [payoutsPage, setPayoutsPage] = useState<number>(1);
  const [adjustmentsPage, setAdjustmentsPage] = useState<number>(1);

  const [payoutModalStaff, setPayoutModalStaff] = useState<StaffTipSummaryRow | null>(null);
  const [payoutAmountInput, setPayoutAmountInput] = useState<string>('');
  const [payoutMethod, setPayoutMethod] = useState<string>('CASH');
  const [payoutDate, setPayoutDate] = useState<string>(todayIsoDate());
  const [payoutRef, setPayoutRef] = useState<string>('');
  const [payoutNotes, setPayoutNotes] = useState<string>('');
  const [payoutIdempotencyKey, setPayoutIdempotencyKey] = useState<string>('');

  const [viewingInvoiceDetail, setViewingInvoiceDetail] = useState<BillDetail | null>(null);
  const [loadingInvoiceId, setLoadingInvoiceId] = useState<string | null>(null);

  const [fetchBillDetail] = useLazyGetBillDetailQuery();
  const [recordTipPayout, { isLoading: isRecordingPayout }] = useRecordTipPayoutMutation();
  const [settleAdjustment, { isLoading: isSettlingAdjustment }] = useSettleTipAdjustmentMutation();

  const queryParams = useMemo<TipQueryParams>(
    () => ({
      salon_id: salonId || undefined,
      staff_id: staffFilter || undefined,
      period,
      startDate: period === 'custom' ? startDate || undefined : undefined,
      endDate: period === 'custom' ? endDate || undefined : undefined,
    }),
    [salonId, staffFilter, period, startDate, endDate]
  );

  const {
    data: summaryRes,
    isLoading: summaryLoading,
    refetch: refetchSummary,
  } = useGetTipsSummaryQuery(queryParams, { skip: !salonId });

  const {
    data: staffSummaryRes,
    isLoading: staffSummaryLoading,
    isFetching: staffSummaryFetching,
    refetch: refetchStaffSummary,
  } = useGetStaffTipsSummaryQuery(queryParams, { skip: !salonId });

  const {
    data: ledgerRes,
    isLoading: ledgerLoading,
    isFetching: ledgerFetching,
    refetch: refetchLedger,
  } = useListTipsLedgerQuery(
    {
      ...queryParams,
      collection_status: collectionStatusFilter || undefined,
      payout_status: payoutStatusFilter || undefined,
      search: search.trim() || undefined,
      page: ledgerPage,
      limit: 20,
    },
    { skip: !salonId || activeTab !== 'ledger' }
  );

  const {
    data: payoutsRes,
    isLoading: payoutsLoading,
    refetch: refetchPayouts,
  } = useListTipPayoutsQuery(
    {
      ...queryParams,
      page: payoutsPage,
      limit: 20,
    },
    { skip: !salonId || activeTab !== 'payouts' }
  );

  const {
    data: adjustmentsRes,
    isLoading: adjustmentsLoading,
    refetch: refetchAdjustments,
  } = useListTipAdjustmentsQuery(
    {
      salon_id: salonId || undefined,
      staff_id: staffFilter || undefined,
      page: adjustmentsPage,
      limit: 20,
    },
    { skip: !salonId || activeTab !== 'adjustments' }
  );

  useEffect(() => {
    setLedgerPage(1);
    setPayoutsPage(1);
    setAdjustmentsPage(1);
  }, [period, startDate, endDate, staffFilter, collectionStatusFilter, payoutStatusFilter, search]);

  const summary = summaryRes?.data;
  const staffRows = useMemo(() => staffSummaryRes?.data ?? [], [staffSummaryRes]);
  const ledgerData = ledgerRes?.data;
  const payoutsData = payoutsRes?.data;
  const adjustmentsData = adjustmentsRes?.data;

  const staffFilterOptions = useMemo(
    () => [
      { value: '', label: 'All Staff' },
      ...staffRows.map((row) => ({ value: row.staff_id, label: row.staff_name })),
    ],
    [staffRows]
  );

  const handleRefreshAll = () => {
    refetchSummary();
    refetchStaffSummary();
    if (activeTab === 'ledger') refetchLedger();
    if (activeTab === 'payouts') refetchPayouts();
    if (activeTab === 'adjustments') refetchAdjustments();
  };

  const openPayoutModal = (row: StaffTipSummaryRow) => {
    setPayoutModalStaff(row);
    setPayoutAmountInput(String(row.net_eligible_payout));
    setPayoutMethod('CASH');
    setPayoutDate(todayIsoDate());
    setPayoutRef('');
    setPayoutNotes('');
    setPayoutIdempotencyKey(crypto.randomUUID());
  };

  const handleRecordPayout = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!payoutModalStaff) return;
    const amt = Number(payoutAmountInput);
    if (!Number.isFinite(amt) || amt <= 0) {
      showToast('warning', 'Enter a payout amount greater than ₹0.');
      return;
    }
    if (amt > payoutModalStaff.net_eligible_payout + 0.01) {
      showToast(
        'warning',
        `Payout cannot exceed eligible balance (${formatCurrency(payoutModalStaff.net_eligible_payout)}).`
      );
      return;
    }
    if (!payoutDate) {
      showToast('warning', 'Select a payment date.');
      return;
    }

    try {
      await recordTipPayout({
        salon_id: salonId,
        staff_id: payoutModalStaff.staff_id,
        payout_amount: Number(amt.toFixed(2)),
        payment_method: payoutMethod,
        payment_date: istDateTimeToUtcIso(payoutDate, '12:00:00'),
        transaction_reference: payoutRef.trim() || undefined,
        notes: payoutNotes.trim() || undefined,
        idempotency_key: payoutIdempotencyKey || undefined,
      }).unwrap();
      showToast('success', `Recorded ${formatCurrency(amt)} tip payout to ${payoutModalStaff.staff_name}.`);
      setPayoutModalStaff(null);
      handleRefreshAll();
    } catch (err) {
      showToast('error', getApiErrorMessage(err, 'Failed to record tip payout'));
    }
  };

  const handleSettleAdjustment = async (adjustmentId: string) => {
    try {
      await settleAdjustment({ adjustmentId, settlement_note: 'Settled from Tips Management' }).unwrap();
      showToast('success', 'Recovery adjustment marked as settled.');
      handleRefreshAll();
    } catch (err) {
      showToast('error', getApiErrorMessage(err, 'Failed to settle recovery adjustment'));
    }
  };

  const handleOpenInvoice = async (invoiceId: string) => {
    setLoadingInvoiceId(invoiceId);
    try {
      const res = await fetchBillDetail(invoiceId).unwrap();
      if (res?.data) {
        setViewingInvoiceDetail(res.data);
      } else {
        showToast('warning', 'Invoice details not found.');
      }
    } catch {
      showToast('error', 'Failed to open invoice detail.');
    } finally {
      setLoadingInvoiceId(null);
    }
  };

  return (
    <div className="space-y-5">
      {/* Header & Filter Bar */}
      <div className="flex flex-col gap-3 rounded-2xl border border-[var(--color-border-soft)] bg-white p-4 shadow-soft">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-amber-200/70 bg-amber-50 text-[var(--color-brand-gold-dark)]">
              <HandCoins className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-bold text-[var(--color-text-primary)]">
                Staff Tips & Payouts
              </h2>
              <p className="text-xs text-[var(--color-text-secondary)]">
                Client tip collections, staff balances, payouts & recovery ledger (kept separate from salon revenue)
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <div className="w-40">
              <Select
                value={period}
                onChange={(e) => setPeriod(e.target.value)}
                options={PERIOD_OPTIONS}
              />
            </div>
            <div className="w-44">
              <Select
                value={staffFilter}
                onChange={(e) => setStaffFilter(e.target.value)}
                options={staffFilterOptions}
              />
            </div>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={handleRefreshAll}
              icon={<RefreshCw className={cn('h-4 w-4', (staffSummaryFetching || ledgerFetching) && 'animate-spin')} />}
            >
              Refresh
            </Button>
          </div>
        </div>

        {period === 'custom' && (
          <div className="grid grid-cols-1 gap-3 border-t border-[var(--color-border-soft)] pt-3 sm:grid-cols-2 lg:max-w-md">
            <div>
              <label className="mb-1 block text-xs font-semibold text-gray-500">Start Date</label>
              <Input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
            </div>
            <div>
              <label className="mb-1 block text-xs font-semibold text-gray-500">End Date</label>
              <Input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
            </div>
          </div>
        )}
      </div>

      {/* Summary Cards */}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 shadow-soft">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wide text-gray-500">
              Tips Collected
            </span>
            <IndianRupee className="h-4 w-4 text-emerald-600" />
          </div>
          <p className="mt-2 text-2xl font-extrabold text-gray-900">
            {summaryLoading ? '...' : formatCurrency(summary?.total_tips_collected ?? 0)}
          </p>
          <p className="mt-1 text-xs text-gray-500">
            Recorded: {formatCurrency(summary?.total_tips_earned ?? 0)} · {summary?.transaction_count ?? 0} entries
          </p>
        </div>

        <div className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 shadow-soft">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wide text-gray-500">
              Net Staff Payable
            </span>
            <Wallet className="h-4 w-4 text-sky-600" />
          </div>
          <p className="mt-2 text-2xl font-extrabold text-gray-900">
            {summaryLoading ? '...' : formatCurrency(summary?.total_tips_payable ?? 0)}
          </p>
          <p className="mt-1 text-xs text-gray-500">
            Refunded: {formatCurrency(summary?.total_refunded ?? 0)}
          </p>
        </div>

        <div className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 shadow-soft">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wide text-gray-500">
              Paid to Staff
            </span>
            <CheckCircle2 className="h-4 w-4 text-teal-600" />
          </div>
          <p className="mt-2 text-2xl font-extrabold text-emerald-700">
            {summaryLoading ? '...' : formatCurrency(summary?.total_tips_paid ?? 0)}
          </p>
          <p className="mt-1 text-xs text-gray-500">
            Across {staffRows.length} staff members
          </p>
        </div>

        <div className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 shadow-soft">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wide text-gray-500">
              Pending Payouts
            </span>
            <HandCoins className="h-4 w-4 text-amber-600" />
          </div>
          <p className="mt-2 text-2xl font-extrabold text-amber-700">
            {summaryLoading ? '...' : formatCurrency(summary?.net_pending_payout ?? 0)}
          </p>
          <p className="mt-1 text-xs text-gray-500">
            {(summary?.total_recovery_due ?? 0) > 0
              ? `Includes -${formatCurrency(summary?.total_recovery_due ?? 0)} open recovery`
              : 'Ready for payout'}
          </p>
        </div>
      </div>

      {/* Tab Content */}
      {activeTab === 'balance' && (
        <div className="overflow-hidden rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white shadow-soft">
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead className="bg-[var(--color-surface-bg)] text-xs font-bold uppercase tracking-wider text-gray-500">
                <tr>
                  <th className="px-4 py-3 text-left">Staff Member</th>
                  <th className="px-4 py-3 text-right">Entries</th>
                  <th className="px-4 py-3 text-right">Tips Recorded</th>
                  <th className="px-4 py-3 text-right">Collected</th>
                  <th className="px-4 py-3 text-right">Refunded</th>
                  <th className="px-4 py-3 text-right">Paid to Staff</th>
                  <th className="px-4 py-3 text-right">Recovery Due</th>
                  <th className="px-4 py-3 text-right">Net Pending</th>
                  <th className="px-4 py-3 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--color-border-soft)]">
                {staffSummaryLoading ? (
                  <tr>
                    <td colSpan={9} className="px-4 py-10 text-center text-gray-400">
                      Loading staff tip balances...
                    </td>
                  </tr>
                ) : staffRows.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="px-4 py-12 text-center text-gray-500">
                      No staff tip records found for this filter.
                    </td>
                  </tr>
                ) : (
                  staffRows.map((row) => (
                    <tr key={row.staff_id} className="hover:bg-gray-50/70">
                      <td className="px-4 py-3.5 font-semibold text-gray-900">{row.staff_name}</td>
                      <td className="px-4 py-3.5 text-right text-gray-600">{row.transaction_count}</td>
                      <td className="px-4 py-3.5 text-right text-gray-700">
                        {formatCurrency(row.total_tips_earned)}
                      </td>
                      <td className="px-4 py-3.5 text-right font-medium text-gray-900">
                        {formatCurrency(row.total_tips_collected)}
                      </td>
                      <td className="px-4 py-3.5 text-right text-rose-600">
                        {row.refunded_amount > 0 ? formatCurrency(row.refunded_amount) : '-'}
                      </td>
                      <td className="px-4 py-3.5 text-right font-semibold text-emerald-700">
                        {formatCurrency(row.total_tips_paid)}
                      </td>
                      <td className="px-4 py-3.5 text-right font-medium text-rose-700">
                        {row.recovery_due > 0 ? formatCurrency(row.recovery_due) : '-'}
                      </td>
                      <td className="px-4 py-3.5 text-right font-extrabold text-amber-700">
                        {formatCurrency(row.net_eligible_payout)}
                      </td>
                      <td className="px-4 py-3.5 text-right">
                        {canManagePayouts && row.net_eligible_payout > 0 ? (
                          <Button
                            type="button"
                            size="sm"
                            onClick={() => openPayoutModal(row)}
                            className="rounded-xl bg-[var(--color-brand-gold)] text-white hover:brightness-105"
                          >
                            Pay Tip
                          </Button>
                        ) : (
                          <span className="text-xs text-gray-400">
                            {row.net_eligible_payout <= 0 ? 'Settled' : 'View only'}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {activeTab === 'ledger' && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-3 rounded-2xl border border-[var(--color-border-soft)] bg-white p-4 shadow-soft">
            <div className="relative min-w-52 flex-1">
              <Search className="absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400" />
              <Input
                placeholder="Search invoice, client, or staff..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="!pl-10"
              />
            </div>
            <div className="w-44">
              <Select
                value={collectionStatusFilter}
                onChange={(e) => setCollectionStatusFilter(e.target.value)}
                options={[
                  { value: '', label: 'All Collection' },
                  { value: 'COLLECTED', label: 'Collected' },
                  { value: 'PARTIALLY_COLLECTED', label: 'Partial' },
                  { value: 'PENDING', label: 'Pending' },
                  { value: 'PARTIALLY_REFUNDED', label: 'Part Refunded' },
                  { value: 'REFUNDED', label: 'Refunded' },
                  { value: 'CANCELLED', label: 'Cancelled' },
                ]}
              />
            </div>
            <div className="w-44">
              <Select
                value={payoutStatusFilter}
                onChange={(e) => setPayoutStatusFilter(e.target.value)}
                options={[
                  { value: '', label: 'All Payout Status' },
                  { value: 'UNPAID', label: 'Pending Payout' },
                  { value: 'PARTIALLY_PAID', label: 'Partially Paid' },
                  { value: 'PAID', label: 'Paid to Staff' },
                  { value: 'RECOVERABLE', label: 'Recoverable' },
                  { value: 'CANCELLED', label: 'Cancelled' },
                ]}
              />
            </div>
          </div>

          <div className="overflow-hidden rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white shadow-soft">
            <div className="overflow-x-auto">
              <table className="min-w-full text-sm">
                <thead className="bg-[var(--color-surface-bg)] text-xs font-bold uppercase tracking-wider text-gray-500">
                  <tr>
                    <th className="px-4 py-3 text-left">Invoice</th>
                    <th className="px-4 py-3 text-left">Date</th>
                    <th className="px-4 py-3 text-left">Client</th>
                    <th className="px-4 py-3 text-left">Staff</th>
                    <th className="px-4 py-3 text-right">Tip</th>
                    <th className="px-4 py-3 text-right">Collected</th>
                    <th className="px-4 py-3 text-right">Paid</th>
                    <th className="px-4 py-3 text-right">Pending</th>
                    <th className="px-4 py-3 text-left">Collection</th>
                    <th className="px-4 py-3 text-left">Payout</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--color-border-soft)]">
                  {ledgerLoading ? (
                    <tr>
                      <td colSpan={10} className="px-4 py-10 text-center text-gray-400">
                        Loading tip ledger...
                      </td>
                    </tr>
                  ) : !ledgerData || ledgerData.items.length === 0 ? (
                    <tr>
                      <td colSpan={10} className="px-4 py-12 text-center text-gray-500">
                        No tip entries match the current filters.
                      </td>
                    </tr>
                  ) : (
                    ledgerData.items.map((item) => (
                      <tr key={item.id} className="hover:bg-gray-50/70">
                        <td className="px-4 py-3 font-mono text-xs font-semibold">
                          <button
                            type="button"
                            disabled={loadingInvoiceId === item.invoice_id}
                            onClick={() => handleOpenInvoice(item.invoice_id)}
                            className="inline-flex items-center gap-1 text-[var(--color-brand-gold-dark)] hover:underline"
                          >
                            <Eye className="h-3.5 w-3.5" />
                            {item.invoice_number || item.invoice_id.slice(-8)}
                          </button>
                        </td>
                        <td className="px-4 py-3 text-xs text-gray-500 whitespace-nowrap">
                          {item.collection_date
                            ? formatDateDMY(item.collection_date)
                            : item.invoice_date
                              ? formatDateDMY(item.invoice_date)
                              : '-'}
                        </td>
                        <td className="px-4 py-3 text-gray-800">
                          {item.client_name || 'Walk-in'}
                        </td>
                        <td className="px-4 py-3 font-semibold text-gray-900">
                          {item.staff_name}
                        </td>
                        <td className="px-4 py-3 text-right font-semibold text-gray-900">
                          {formatCurrency(item.tip_amount)}
                        </td>
                        <td className="px-4 py-3 text-right text-gray-700">
                          {formatCurrency(item.collected_amount)}
                        </td>
                        <td className="px-4 py-3 text-right font-medium text-emerald-700">
                          {formatCurrency(item.paid_out_amount)}
                        </td>
                        <td className="px-4 py-3 text-right font-semibold text-amber-700">
                          {formatCurrency(item.remaining_payable)}
                        </td>
                        <td className="px-4 py-3">
                          <span
                            className={cn(
                              'inline-flex rounded-full border px-2 py-0.5 text-[11px] font-semibold',
                              COLLECTION_STATUS_STYLES[item.collection_status] ||
                                'bg-gray-100 text-gray-600 border-gray-200'
                            )}
                          >
                            {item.collection_status}
                          </span>
                        </td>
                        <td className="px-4 py-3">
                          <span
                            className={cn(
                              'inline-flex rounded-full border px-2 py-0.5 text-[11px] font-semibold',
                              PAYOUT_STATUS_STYLES[item.payout_status] ||
                                'bg-gray-100 text-gray-600 border-gray-200'
                            )}
                          >
                            {item.payout_status}
                          </span>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
            {ledgerData && ledgerData.pages > 1 && (
              <div className="flex items-center justify-between border-t border-[var(--color-border-soft)] px-4 py-3 text-xs text-gray-500">
                <span>
                  Page {ledgerData.page} of {ledgerData.pages} ({ledgerData.total} tips)
                </span>
                <div className="flex gap-1">
                  <button
                    type="button"
                    disabled={ledgerPage <= 1}
                    onClick={() => setLedgerPage((p) => p - 1)}
                    className="rounded-lg p-1.5 hover:bg-gray-100 disabled:opacity-40"
                  >
                    <ChevronLeft className="h-4 w-4" />
                  </button>
                  <button
                    type="button"
                    disabled={ledgerPage >= ledgerData.pages}
                    onClick={() => setLedgerPage((p) => p + 1)}
                    className="rounded-lg p-1.5 hover:bg-gray-100 disabled:opacity-40"
                  >
                    <ChevronRight className="h-4 w-4" />
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {activeTab === 'payouts' && (
        <div className="overflow-hidden rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white shadow-soft">
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead className="bg-[var(--color-surface-bg)] text-xs font-bold uppercase tracking-wider text-gray-500">
                <tr>
                  <th className="px-4 py-3 text-left">Payout Ref</th>
                  <th className="px-4 py-3 text-left">Date</th>
                  <th className="px-4 py-3 text-left">Staff</th>
                  <th className="px-4 py-3 text-left">Method</th>
                  <th className="px-4 py-3 text-right">Amount Paid</th>
                  <th className="px-4 py-3 text-right">Recovery Offset</th>
                  <th className="px-4 py-3 text-left">Invoices Covered</th>
                  <th className="px-4 py-3 text-left">Paid By</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--color-border-soft)]">
                {payoutsLoading ? (
                  <tr>
                    <td colSpan={8} className="px-4 py-10 text-center text-gray-400">
                      Loading payout history...
                    </td>
                  </tr>
                ) : !payoutsData || payoutsData.items.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="px-4 py-12 text-center text-gray-500">
                      No tip payouts recorded for this period.
                    </td>
                  </tr>
                ) : (
                  payoutsData.items.map((p) => (
                    <tr key={p.id} className="hover:bg-gray-50/70">
                      <td className="px-4 py-3.5 font-mono text-xs font-bold text-gray-900">
                        {p.payout_reference || `TP-${p.id.slice(-6).toUpperCase()}`}
                      </td>
                      <td className="px-4 py-3.5 text-xs text-gray-600 whitespace-nowrap">
                        {formatDateDMY(p.payment_date)}
                      </td>
                      <td className="px-4 py-3.5 font-semibold text-gray-900">{p.staff_name}</td>
                      <td className="px-4 py-3.5 text-xs text-gray-700">
                        {p.payment_method}
                        {p.transaction_reference ? ` · ${p.transaction_reference}` : ''}
                      </td>
                      <td className="px-4 py-3.5 text-right font-extrabold text-emerald-700">
                        {formatCurrency(p.payout_amount)}
                      </td>
                      <td className="px-4 py-3.5 text-right text-xs text-rose-600">
                        {(p.recovery_deducted ?? 0) > 0 ? formatCurrency(p.recovery_deducted ?? 0) : '-'}
                      </td>
                      <td className="px-4 py-3.5">
                        <div className="flex flex-wrap gap-1">
                          {(p.allocations || []).map((alloc, idx) => (
                            <span
                              key={`${alloc.tip_id}-${idx}`}
                              className="inline-flex items-center rounded-md bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800 border border-amber-200/70"
                            >
                              {alloc.invoice_number || alloc.invoice_id.slice(-6)}:{' '}
                              {formatCurrency(alloc.allocated_amount)}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="px-4 py-3.5 text-xs text-gray-500">
                        {p.performed_by_name || '-'}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
          {payoutsData && payoutsData.pages > 1 && (
            <div className="flex items-center justify-between border-t border-[var(--color-border-soft)] px-4 py-3 text-xs text-gray-500">
              <span>
                Page {payoutsData.page} of {payoutsData.pages}
              </span>
              <div className="flex gap-1">
                <button
                  type="button"
                  disabled={payoutsPage <= 1}
                  onClick={() => setPayoutsPage((p) => p - 1)}
                  className="rounded-lg p-1.5 hover:bg-gray-100 disabled:opacity-40"
                >
                  <ChevronLeft className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  disabled={payoutsPage >= payoutsData.pages}
                  onClick={() => setPayoutsPage((p) => p + 1)}
                  className="rounded-lg p-1.5 hover:bg-gray-100 disabled:opacity-40"
                >
                  <ChevronRight className="h-4 w-4" />
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {activeTab === 'adjustments' && (
        <div className="overflow-hidden rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white shadow-soft">
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead className="bg-[var(--color-surface-bg)] text-xs font-bold uppercase tracking-wider text-gray-500">
                <tr>
                  <th className="px-4 py-3 text-left">Invoice</th>
                  <th className="px-4 py-3 text-left">Staff</th>
                  <th className="px-4 py-3 text-left">Type</th>
                  <th className="px-4 py-3 text-left">Reason</th>
                  <th className="px-4 py-3 text-right">Recovery Amount</th>
                  <th className="px-4 py-3 text-right">Remaining</th>
                  <th className="px-4 py-3 text-left">Status</th>
                  <th className="px-4 py-3 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--color-border-soft)]">
                {adjustmentsLoading ? (
                  <tr>
                    <td colSpan={8} className="px-4 py-10 text-center text-gray-400">
                      Loading adjustments...
                    </td>
                  </tr>
                ) : !adjustmentsData || adjustmentsData.items.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="px-4 py-12 text-center text-gray-500">
                      No refund/cancellation recovery adjustments.
                    </td>
                  </tr>
                ) : (
                  adjustmentsData.items.map((adj) => (
                    <tr key={adj.id} className="hover:bg-gray-50/70">
                      <td className="px-4 py-3.5 font-mono text-xs font-semibold">
                        {adj.invoice_number || adj.invoice_id.slice(-8)}
                      </td>
                      <td className="px-4 py-3.5 font-semibold text-gray-900">{adj.staff_name}</td>
                      <td className="px-4 py-3.5 text-xs text-gray-600">{adj.adjustment_type}</td>
                      <td className="px-4 py-3.5 text-xs text-gray-600 max-w-xs">{adj.reason}</td>
                      <td className="px-4 py-3.5 text-right font-semibold text-rose-700">
                        {formatCurrency(adj.amount)}
                      </td>
                      <td className="px-4 py-3.5 text-right font-bold text-rose-700">
                        {formatCurrency(adj.remaining_adjustment ?? (adj.status === 'SETTLED' ? 0 : adj.amount))}
                      </td>
                      <td className="px-4 py-3.5">
                        <span
                          className={cn(
                            'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold',
                            adj.status === 'SETTLED'
                              ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                              : 'bg-rose-50 text-rose-700 border-rose-200'
                          )}
                        >
                          {adj.status !== 'SETTLED' && <AlertTriangle className="h-3 w-3" />}
                          {adj.status}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 text-right">
                        {canManagePayouts && adj.status !== 'SETTLED' ? (
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={isSettlingAdjustment}
                            onClick={() => handleSettleAdjustment(adj.id)}
                          >
                            Mark Settled
                          </Button>
                        ) : (
                          <span className="text-xs text-gray-400">
                            {adj.status === 'SETTLED' ? 'Done' : '-'}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
          {adjustmentsData && adjustmentsData.pages > 1 && (
            <div className="flex items-center justify-between border-t border-[var(--color-border-soft)] px-4 py-3 text-xs text-gray-500">
              <span>
                Page {adjustmentsData.page} of {adjustmentsData.pages}
              </span>
              <div className="flex gap-1">
                <button
                  type="button"
                  disabled={adjustmentsPage <= 1}
                  onClick={() => setAdjustmentsPage((p) => p - 1)}
                  className="rounded-lg p-1.5 hover:bg-gray-100 disabled:opacity-40"
                >
                  <ChevronLeft className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  disabled={adjustmentsPage >= adjustmentsData.pages}
                  onClick={() => setAdjustmentsPage((p) => p + 1)}
                  className="rounded-lg p-1.5 hover:bg-gray-100 disabled:opacity-40"
                >
                  <ChevronRight className="h-4 w-4" />
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Payout Modal */}
      {payoutModalStaff && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
          role="dialog"
          aria-modal="true"
          aria-label="Record Tip Payout"
        >
          <form
            onSubmit={handleRecordPayout}
            className="max-h-[90dvh] w-full max-w-md overflow-y-auto rounded-3xl border border-[var(--color-border-soft)] bg-white p-4 sm:p-6 shadow-2xl space-y-4"
          >
            <div className="flex items-center justify-between border-b border-[var(--color-border-soft)] pb-3">
              <div>
                <h3 className="text-base font-bold text-gray-900">Record Staff Tip Payout</h3>
                <p className="text-xs text-gray-500">
                  {payoutModalStaff.staff_name} · Eligible Balance:{' '}
                  <span className="font-bold text-amber-700">
                    {formatCurrency(payoutModalStaff.net_eligible_payout)}
                  </span>
                </p>
              </div>
              <button
                type="button"
                onClick={() => setPayoutModalStaff(null)}
                className="rounded-xl p-1.5 text-gray-400 hover:bg-gray-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {payoutModalStaff.recovery_due > 0 && (
              <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
                Pending recovery offset of {formatCurrency(payoutModalStaff.recovery_due)} has already been subtracted from eligible payout ({formatCurrency(payoutModalStaff.pending_payout)}).
              </div>
            )}

            <div>
              <label className="mb-1 block text-xs font-semibold text-gray-600">
                Payout Amount (₹)
              </label>
              <Input
                type="number"
                min="0.01"
                step="0.01"
                max={payoutModalStaff.net_eligible_payout}
                value={payoutAmountInput}
                onChange={(e) => setPayoutAmountInput(e.target.value)}
                required
              />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-xs font-semibold text-gray-600">
                  Payment Date
                </label>
                <Input
                  type="date"
                  value={payoutDate}
                  onChange={(e) => setPayoutDate(e.target.value)}
                  required
                />
              </div>
              <div>
                <label className="mb-1 block text-xs font-semibold text-gray-600">
                  Payment Method
                </label>
                <Select
                  value={payoutMethod}
                  onChange={(e) => setPayoutMethod(e.target.value)}
                  options={PAYOUT_METHOD_OPTIONS}
                />
              </div>
            </div>

            <div>
              <label className="mb-1 block text-xs font-semibold text-gray-600">
                Transaction Reference (optional)
              </label>
              <Input
                placeholder="UPI ref / voucher / bank txn"
                value={payoutRef}
                onChange={(e) => setPayoutRef(e.target.value)}
              />
            </div>

            <div>
              <label className="mb-1 block text-xs font-semibold text-gray-600">
                Notes (optional)
              </label>
              <Input
                placeholder="Optional payout note"
                value={payoutNotes}
                onChange={(e) => setPayoutNotes(e.target.value)}
              />
            </div>

            <div className="flex items-center justify-end gap-2 border-t border-[var(--color-border-soft)] pt-3">
              <Button type="button" variant="outline" onClick={() => setPayoutModalStaff(null)}>
                Cancel
              </Button>
              <Button
                type="submit"
                isLoading={isRecordingPayout}
                icon={<History className="h-4 w-4" />}
                className="bg-[var(--color-brand-gold)] text-white hover:brightness-105"
              >
                Confirm Payout
              </Button>
            </div>
          </form>
        </div>
      )}

      {viewingInvoiceDetail && (
        <InvoiceDetailModal
          detail={viewingInvoiceDetail}
          onClose={() => setViewingInvoiceDetail(null)}
        />
      )}
    </div>
  );
};

export default TipsManagementSection;
