import React, { useState } from 'react';
import { Filter, History, RefreshCw } from 'lucide-react';

import {
  useGetWhatsAppMessageLogsQuery,
  type WhatsAppMessageLogItem,
} from '../../redux/slices/whatsapp/whatsappApi';
import { formatWhatsAppCurrency } from '../../utils/whatsappHelpers';
import { formatDateTimeIST } from '../../utils/utilities';
import { Button, CommonCard, CommonTable, Input, Select, type CommonTableColumn } from '../common';

interface WhatsAppMessageHistoryProps {
  salonId: string;
}

const STATUS_OPTIONS = [
  { value: 'ALL', label: 'All Delivery Statuses' },
  { value: 'SENT', label: 'Sent' },
  { value: 'DELIVERED', label: 'Delivered' },
  { value: 'READ', label: 'Read' },
  { value: 'FAILED', label: 'Failed' },
  { value: 'QUEUED', label: 'Queued' },
  { value: 'SENDING', label: 'Sending' },
];

const MESSAGE_TYPE_OPTIONS = [
  { value: 'ALL', label: 'All Message Types' },
  { value: 'BILL_RECEIPT', label: 'Bill Receipt' },
  { value: 'APPOINTMENT_BOOKING', label: 'Appointment Booking' },
  { value: 'FEEDBACK_REQUEST', label: 'Feedback Request' },
  { value: 'BIRTHDAY_WISH', label: 'Birthday Wish' },
  { value: 'OFFER_MARKETING', label: 'Marketing / Campaign' },
  { value: 'SESSION_REPLY', label: 'Session Reply' },
  { value: 'INBOUND_REPLY', label: 'Inbound Reply' },
  { value: 'TEST_MESSAGE', label: 'Test Message' },
];

const DIRECTION_OPTIONS = [
  { value: 'ALL', label: 'All Directions' },
  { value: 'OUTBOUND', label: 'Outbound' },
  { value: 'INBOUND', label: 'Inbound' },
];

const MODE_OPTIONS = [
  { value: 'ALL', label: 'All Connection Modes' },
  { value: 'OWN_NUMBER', label: 'Own Number' },
  { value: 'MYCHAIR_NUMBER', label: 'MyChair Shared Number' },
];

export const WhatsAppMessageHistory: React.FC<WhatsAppMessageHistoryProps> = ({ salonId }) => {
  const [page, setPage] = useState(1);
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [messageTypeFilter, setMessageTypeFilter] = useState('ALL');
  const [directionFilter, setDirectionFilter] = useState('ALL');
  const [modeFilter, setModeFilter] = useState('ALL');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [templateFilter, setTemplateFilter] = useState('');
  const [customerPhoneFilter, setCustomerPhoneFilter] = useState('');

  const { data, isLoading, isFetching, isError, refetch } = useGetWhatsAppMessageLogsQuery({
    salonId,
    page,
    limit: 20,
    status: statusFilter !== 'ALL' ? statusFilter : undefined,
    message_type: messageTypeFilter !== 'ALL' ? messageTypeFilter : undefined,
    direction: directionFilter !== 'ALL' ? directionFilter : undefined,
    connection_mode: modeFilter !== 'ALL' ? modeFilter : undefined,
    start_date: dateFrom || undefined,
    end_date: dateTo || undefined,
    template_name: templateFilter.trim() || undefined,
    customer_phone: customerPhoneFilter.trim() || undefined,
  });

  const items = data?.data?.items ?? [];

  const columns: CommonTableColumn<WhatsAppMessageLogItem>[] = [
    {
      key: 'customer',
      header: 'Customer / Phone',
      render: (row) => (
        <div>
          <div className="text-xs font-semibold text-[var(--color-text-primary)]">
            {row.customer_name || (row.customer_id ? `Customer ${row.customer_id.slice(-6)}` : 'Guest / Unlinked')}
          </div>
          <div className="font-mono text-[11px] text-[var(--color-text-secondary)]">
            {row.phone_number || '-'}
          </div>
        </div>
      ),
    },
    {
      key: 'template',
      header: 'Template & Type',
      render: (row) => (
        <div>
          <div className="font-mono text-xs font-medium text-[var(--color-text-primary)]">
            {row.template_name || (row.direction === 'INBOUND' ? 'Customer Reply' : '-')}
          </div>
          <div className="text-[11px] text-[var(--color-text-secondary)]">
            {row.direction || 'OUTBOUND'} · {row.message_type}
          </div>
        </div>
      ),
    },
    {
      key: 'sender',
      header: 'Sender & Mode',
      render: (row) => (
        <div>
          <div className="text-xs font-medium text-[var(--color-text-primary)]">
            {row.connection_mode === 'OWN_NUMBER' ? 'Own Number' : 'MyChair Shared'}
          </div>
          <div className="font-mono text-[11px] text-[var(--color-text-secondary)]">
            {row.sender_number || (row.sender_type === 'PLATFORM' ? 'MyChair Central' : '-')}
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: 'Delivery Status',
      render: (row) => {
        const st = (row.delivery_status || row.status || 'UNKNOWN').toUpperCase();
        const badgeClass =
          st === 'DELIVERED' || st === 'READ'
            ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
            : st === 'FAILED'
              ? 'border-red-200 bg-red-50 text-red-700'
              : st === 'SENT'
                ? 'border-blue-200 bg-blue-50 text-blue-700'
                : 'border-amber-200 bg-amber-50 text-amber-800';
        return (
          <div>
            <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-xs font-semibold ${badgeClass}`}>
              {st}
            </span>
            {row.error_message && (
              <div
                className="mt-1 max-w-xs truncate text-[11px] text-red-600"
                title={row.error_message}
              >
                {row.error_message}
              </div>
            )}
          </div>
        );
      },
    },
    {
      key: 'cost',
      header: 'Cost',
      render: (row) => (
        <div className="text-xs">
          <div className="font-medium text-[var(--color-text-primary)]">
            {row.actual_cost != null
              ? formatWhatsAppCurrency(row.actual_cost, row.currency)
              : formatWhatsAppCurrency(row.estimated_cost, row.currency)}
          </div>
          {row.actual_cost == null && (row.estimated_cost ?? 0) > 0 && (
            <div className="text-[11px] text-[var(--color-text-secondary)]">Estimated</div>
          )}
        </div>
      ),
    },
    {
      key: 'created_at',
      header: 'Date & Time',
      render: (row) => (
        <span className="text-xs text-[var(--color-text-secondary)]">
          {row.sent_at
            ? formatDateTimeIST(row.sent_at)
            : row.created_at
              ? formatDateTimeIST(row.created_at)
              : '-'}
        </span>
      ),
    },
  ];

  const resetFilters = () => {
    setStatusFilter('ALL');
    setMessageTypeFilter('ALL');
    setDirectionFilter('ALL');
    setModeFilter('ALL');
    setDateFrom('');
    setDateTo('');
    setTemplateFilter('');
    setCustomerPhoneFilter('');
    setPage(1);
  };

  return (
    <div className="space-y-4">
      <CommonCard
        title={
          <span className="flex items-center gap-2">
            <Filter className="h-4 w-4 text-[var(--color-brand-gold-dark)]" />
            Message History Filters
          </span>
        }
        actions={
          <div className="flex gap-2">
            <Button variant="ghost" size="sm" onClick={resetFilters}>
              Clear Filters
            </Button>
            <Button variant="secondary" size="sm" onClick={() => refetch()} isLoading={isFetching}>
              <RefreshCw className="h-4 w-4" />
              Refresh
            </Button>
          </div>
        }
      >
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Select
            options={STATUS_OPTIONS}
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
          />
          <Select
            options={MESSAGE_TYPE_OPTIONS}
            value={messageTypeFilter}
            onChange={(e) => {
              setMessageTypeFilter(e.target.value);
              setPage(1);
            }}
          />
          <Select
            options={DIRECTION_OPTIONS}
            value={directionFilter}
            onChange={(e) => {
              setDirectionFilter(e.target.value);
              setPage(1);
            }}
          />
          <Select
            options={MODE_OPTIONS}
            value={modeFilter}
            onChange={(e) => {
              setModeFilter(e.target.value);
              setPage(1);
            }}
          />
          <Input
            type="text"
            autoTitleCase={false}
            placeholder="Filter by template name..."
            value={templateFilter}
            onChange={(e) => {
              setTemplateFilter(e.target.value);
              setPage(1);
            }}
          />
          <Input
            type="text"
            autoTitleCase={false}
            placeholder="Filter by customer phone..."
            value={customerPhoneFilter}
            onChange={(e) => {
              setCustomerPhoneFilter(e.target.value);
              setPage(1);
            }}
          />
          <Input
            type="date"
            autoTitleCase={false}
            aria-label="Date from"
            value={dateFrom}
            onChange={(e) => {
              setDateFrom(e.target.value);
              setPage(1);
            }}
          />
          <Input
            type="date"
            autoTitleCase={false}
            aria-label="Date to"
            value={dateTo}
            onChange={(e) => {
              setDateTo(e.target.value);
              setPage(1);
            }}
          />
        </div>
      </CommonCard>

      {isError && (
        <div className="rounded-2xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">
          Failed to fetch WhatsApp message history. Check filter parameters and try again.
        </div>
      )}

      <CommonTable
        title={
          <span className="flex items-center gap-2">
            <History className="h-4 w-4 text-[var(--color-brand-gold-dark)]" />
            WhatsApp Message History
          </span>
        }
        data={items}
        columns={columns}
        rowKey={(row) => row.id}
        loading={isLoading}
        emptyTitle="No WhatsApp messages found"
        emptyDescription="No messages match your active filters for this salon."
        pagination
        manualPagination
        page={data?.data?.page ?? page}
        pageSize={data?.data?.limit ?? 20}
        totalItems={data?.data?.total ?? 0}
        onPageChange={(nextPage) => setPage(nextPage)}
      />
    </div>
  );
};

export default WhatsAppMessageHistory;
