import React, { useMemo, useRef, useState } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import {
  AlertCircle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Eye,
  FileText,
  HandCoins,
  IndianRupee,
  Pencil,
  Plus,
  Printer,
  ReceiptText,
  Search,
  Send,
  Sparkles,
  UploadCloud,
  Users,
  X,
} from 'lucide-react';

import BulkBillingModal from '../components/billing/BulkBillingModal';
import InvoiceDetailModal from '../components/billing/InvoiceDetailModal';
import PaymentMethodBadge from '../components/billing/PaymentMethodBadge';
import ServiceStaffCell from '../components/billing/ServiceStaffCell';
import TipsManagementSection from '../components/billing/TipsManagementSection';
import { Button, Input, MonthSelector, MONTH_NAMES, Select } from '../components/common';
import { showToast } from '../components/common/Toast/toastService';
import ExpensesSection from '../components/expenses/ExpensesSection';
import PayrollSection from '../components/payroll/PayrollSection';
import { ROLES } from '../constants';
import { useAppSelector } from '../redux/hooks';
import { useLazyGetBillDetailQuery, useListBillsQuery } from '../redux/slices/billing/billingApi';
import { BillDetail, BillListItem } from '../redux/slices/billing/Types';
import { EditAppointmentModal, canEditAppointment } from '../components/appointments/EditAppointmentModal';
import { useLazyGetAppointmentDetailQuery } from '../redux/slices/appointments/appointmentsApi';
import type {
  AppointmentListItem,
  AppointmentProductSnapshot,
  AppointmentServiceSnapshot,
} from '../redux/slices/appointments/Types';
import { getApiErrorMessage } from '../utils/apiErrors';
import { cn } from '../utils/cn';
import { formatCurrency } from '../utils/currency';
import { downloadInvoicePDF } from '../utils/invoicePdf';
import { formatBillStaffSummary } from '../utils/serviceStaffDisplay';
import { formatDateDMY, formatTimeIST, getCurrentIstMonthYear } from '../utils/utilities';

type SectionKey = 'bills' | 'payroll' | 'expenses' | 'tips';
type StatusTone = 'paid' | 'pending' | 'refunded' | 'processing' | 'partial' | 'approved' | 'danger' | 'neutral';

interface TabItem {
  label: string;
  value: string;
}

interface StatCardItem {
  label: string;
  value: string;
  helper: string;
  tone: string;
  icon: React.ElementType;
}



const sectionItems: Array<{ key: SectionKey; label: string; description: string; icon: React.ElementType }> = [
  { key: 'bills', label: 'History and Billing', description: 'Invoices, payments, and bulk record imports', icon: ReceiptText },
  { key: 'payroll', label: 'Payroll', description: 'Salary and incentives', icon: Users },
  { key: 'expenses', label: 'Expenses', description: 'Spend and approvals', icon: FileText },
  { key: 'tips', label: 'Staff Tips & Payouts', description: 'Tip ledger, collection & staff payouts', icon: HandCoins },
];

const isSectionKey = (value: string | undefined): value is SectionKey =>
  Boolean(value && sectionItems.some((item) => item.key === value));

const tabsBySection: Record<SectionKey, TabItem[]> = {
  bills: [
    { label: 'All', value: 'all' },
    { label: 'Paid', value: 'paid' },
    { label: 'Pending', value: 'pending' },
    { label: 'Partially Paid', value: 'partially_paid' },
  ],
  payroll: [
    { label: 'Salary Structure', value: 'structure' },
    { label: 'Monthly Salary', value: 'monthly' },
    { label: 'Salary History', value: 'history' },
  ],
  expenses: [
    { label: 'All Expenses', value: 'all' },
    { label: 'Add Expense', value: 'add' },
  ],
  tips: [
    { label: 'Staff Balances', value: 'balance' },
    { label: 'Tip Ledger', value: 'ledger' },
    { label: 'Payout History', value: 'payouts' },
    { label: 'Adjustments', value: 'adjustments' },
  ],
};

const statusStyles: Record<StatusTone, string> = {
  paid: 'bg-emerald-50 text-emerald-700 ring-emerald-200',
  pending: 'bg-amber-50 text-amber-700 ring-amber-200',
  refunded: 'bg-red-50 text-red-700 ring-red-200',
  processing: 'bg-blue-50 text-blue-700 ring-blue-200',
  partial: 'bg-violet-50 text-violet-700 ring-violet-200',
  approved: 'bg-teal-50 text-teal-700 ring-teal-200',
  danger: 'bg-red-50 text-red-700 ring-red-200',
  neutral: 'bg-gray-50 text-gray-600 ring-gray-200',
};

const formatStatus = (status: StatusTone) =>
  status === 'partial' ? 'Partial Paid' : status.charAt(0).toUpperCase() + status.slice(1);

const PageHeader: React.FC<{
  section: string;
  subtitle: string;
  onOpenDrawer: () => void;
  canBulkUpload?: boolean;
  onOpenBulkModal?: () => void;
}> = ({ section, subtitle, onOpenDrawer, canBulkUpload, onOpenBulkModal }) => {
  const allowBulk = canBulkUpload ?? true;

  return (
    <div className="rounded-[2rem] border border-[var(--color-border-soft)] bg-white/90 p-4 shadow-soft backdrop-blur md:p-5 xl:p-6">
      <div className="flex flex-col gap-4 xl:flex-row xl:items-center xl:justify-between">
        <div>
          <div className="mb-2 inline-flex items-center gap-2 rounded-full bg-[var(--color-brand-gold-light)]/20 px-3 py-1 text-xs font-semibold text-[var(--color-brand-gold-dark)]">
            <Sparkles className="h-3.5 w-3.5" />
            Premium salon ERP finance desk
          </div>
          <h1 className="text-2xl font-bold text-[var(--color-text-primary)] md:text-3xl">
            Billing & Finance
          </h1>
          <p className="mt-1 text-sm text-[var(--color-text-secondary)]">{section} · {subtitle}</p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="relative min-w-0 flex-1 sm:w-80 sm:flex-none">
            <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400" />
            <Input
              className="!h-11 rounded-2xl border-[var(--color-border-strong)] bg-[var(--color-surface-bg)] !pl-10"
              placeholder="Search invoice, client, vendor..."
            />
          </div>
          <Select
            className="!h-11 rounded-2xl border-[var(--color-border-strong)] bg-white"
            value="today"
            onChange={() => undefined}
            options={[
              { value: 'today', label: 'Today' },
              { value: 'week', label: 'This week' },
              { value: 'month', label: 'This month' },
            ]}
          />
          {allowBulk && onOpenBulkModal && (
            <Button
              id="btn-bulk-upload-header"
              variant="outline"
              className="h-11 rounded-2xl border-2 border-[var(--color-brand-gold)] bg-[var(--color-brand-gold)]/5 text-[var(--color-brand-gold-dark)] hover:bg-[var(--color-brand-gold)]/15 font-bold gap-2 px-4 shadow-xs flex items-center whitespace-nowrap"
              icon={<UploadCloud className="h-4 w-4 text-[var(--color-brand-gold)]" />}
              onClick={onOpenBulkModal}
            >
              Bulk Upload
            </Button>
          )}
          <Button className="h-11 rounded-2xl" icon={<Plus className="h-4 w-4" />} onClick={onOpenDrawer}>
            Create Bill
          </Button>
        </div>
      </div>
    </div>
  );
};

const TabNavigation: React.FC<{
  tabs: TabItem[];
  value: string;
  onChange: (value: string) => void;
}> = ({ tabs, value, onChange }) => (
  <div className="custom-scrollbar flex gap-2 overflow-x-auto rounded-2xl border border-[var(--color-border-soft)] bg-white p-1 shadow-soft">
    {tabs.map((tab) => (
      <button
        key={tab.value}
        type="button"
        onClick={() => onChange(tab.value)}
        className={cn(
          'whitespace-nowrap rounded-xl px-4 py-2 text-sm font-semibold transition-all',
          value === tab.value
            ? 'bg-[var(--color-brand-gold)] text-white shadow-sm'
            : 'text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-bg)] hover:text-[var(--color-text-primary)]'
        )}
      >
        {tab.label}
      </button>
    ))}
  </div>
);

const StatCard: React.FC<StatCardItem> = ({ label, value, helper, tone, icon: Icon }) => (
  <div className="group overflow-hidden rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-5 shadow-soft transition hover:-translate-y-0.5 hover:shadow-card">
    <div className="flex items-start justify-between">
      <div className={cn('flex h-11 w-11 items-center justify-center rounded-2xl', tone)}>
        <Icon className="h-5 w-5" />
      </div>
      <span className="rounded-full bg-[var(--color-surface-bg)] px-2 py-1 text-[10px] font-semibold uppercase tracking-wide text-gray-500">
        Live
      </span>
    </div>
    <p className="mt-4 text-sm font-medium text-[var(--color-text-secondary)]">{label}</p>
    <h3 className="mt-1 text-2xl font-bold text-[var(--color-text-primary)]">{value}</h3>
    <p className="mt-2 text-xs text-gray-500">{helper}</p>
  </div>
);

const SummaryCards: React.FC<{ items: StatCardItem[] }> = ({ items }) => (
  <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
    {items.map((item) => (
      <StatCard key={item.label} {...item} />
    ))}
  </div>
);

const StatusBadge: React.FC<{ status: StatusTone; label?: string }> = ({ status, label }) => (
  <span className={cn('inline-flex rounded-full px-2.5 py-1 text-xs font-semibold ring-1', statusStyles[status])}>
    {label ?? formatStatus(status)}
  </span>
);




// function DataTable<T extends object>({
//   columns,
//   data,
//   actions,
// }: {
//   columns: Column<T>[];
//   data: T[];
//   actions: string[];
// }) {
//   return (
//     <div className="overflow-hidden rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white shadow-soft">
//       <div className="custom-scrollbar overflow-x-auto">
//         <table className="min-w-full text-sm">
//           <thead className="sticky top-0 z-10 bg-[var(--color-surface-bg)] text-xs uppercase tracking-wide text-gray-500">
//             <tr>
//               {columns.map((column) => (
//                 <th
//                   key={String(column.key)}
//                   className={cn(
//                     'whitespace-nowrap px-4 py-3 font-bold',
//                     column.align === 'right' ? 'text-right' : column.align === 'center' ? 'text-center' : 'text-left',
//                     column.className
//                   )}
//                 >
//                   {column.header}
//                 </th>
//               ))}
//               <th className="sticky right-0 bg-[var(--color-surface-bg)] px-4 py-3 text-right font-bold">
//                 Actions
//               </th>
//             </tr>
//           </thead>
//           <tbody className="divide-y divide-[var(--color-border-soft)]">
//             {data.map((row, rowIndex) => (
//               <tr key={rowIndex} className="transition hover:bg-[var(--color-surface-bg)]/70">
//                 {columns.map((column) => (
//                   <td
//                     key={String(column.key)}
//                     className={cn(
//                       'whitespace-nowrap px-4 py-4 text-[var(--color-text-secondary)]',
//                       column.align === 'right' ? 'text-right' : column.align === 'center' ? 'text-center' : 'text-left',
//                       column.className
//                     )}
//                   >
//                     {column.render ? column.render(row) : String(row[column.key as keyof T] ?? '-')}
//                   </td>
//                 ))}
//                 <td className="sticky right-0 bg-white px-4 py-4">
//                   <ActionDropdown actions={actions} />
//                 </td>
//               </tr>
//             ))}
//           </tbody>
//         </table>
//       </div>
//       <TablePagination />
//     </div>
//   );
// }


import { useLazyGenerateCustomerIdQuery } from '../redux/slices/customerAnalytics/customerAnalyticsApi';
import { generateLocalClientId } from '../utils/clientId';

const SideDrawer: React.FC<{ open: boolean; onClose: () => void }> = ({ open, onClose }) => {
  const [customerPhone, setCustomerPhone] = useState('');
  const [triggerGenerateId, { isLoading: isGenerating }] = useLazyGenerateCustomerIdQuery();

  if (!open) return null;

  const handleGenerateId = async () => {
    try {
      const res = await triggerGenerateId().unwrap();
      if (res.data?.client_id) {
        setCustomerPhone(res.data.client_id);
        return;
      }
    } catch {
      // fallback
    }
    setCustomerPhone(generateLocalClientId());
  };

  return (
    <div className="fixed inset-0 z-[70] bg-black/30 backdrop-blur-sm">
      <div className="absolute right-0 top-0 h-full w-full max-w-[100vw] sm:max-w-xl overflow-y-auto bg-white p-4 sm:p-5 shadow-2xl">
        <div className="flex items-start justify-between">
          <div>
            <h2 className="text-xl font-bold text-[var(--color-text-primary)]">Create quick bill</h2>
            <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
              Fast counter billing with split payment support.
            </p>
          </div>
          <button onClick={onClose} className="rounded-xl p-2 text-gray-400 hover:bg-gray-100">
            <X className="h-5 w-5" />
          </button>
        </div>
        <div className="mt-6 space-y-4">
          <FormInput label="Customer Name" placeholder="Search or add customer" />
          <div>
            <div className="mb-1.5 flex items-center justify-between">
              <span className="block text-xs font-bold uppercase tracking-wide text-gray-500">
                Customer Mobile / Client ID
              </span>
              <button
                type="button"
                onClick={handleGenerateId}
                disabled={isGenerating}
                className="inline-flex items-center gap-1 text-xs font-semibold text-[var(--color-brand-gold-dark)] hover:underline focus:outline-none"
              >
                <Sparkles className="h-3 w-3" />
                Generate ID
              </button>
            </div>
            <div className="flex gap-2">
              <Input
                type="text"
                value={customerPhone}
                onChange={(e) => setCustomerPhone(e.target.value)}
                placeholder="Mobile No. or CL-XXXXXX"
                className="!h-11 flex-1 rounded-2xl border-[var(--color-border-strong)] bg-white"
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={handleGenerateId}
                disabled={isGenerating}
                className="whitespace-nowrap px-3 text-xs font-semibold"
              >
                Generate ID
              </Button>
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <FormInput label="Appointment" placeholder="Select appointment" />
            <FormInput label="Staff" placeholder="Assign staff" />
          </div>
          <FormInput label="Services" placeholder="Hair spa, manicure..." />
          <div className="grid gap-4 sm:grid-cols-2">
            <FormInput label="Amount" placeholder="₹0.00" />
            <FormInput label="Payment Method" placeholder="Cash / UPI / Card" />
          </div>
          <div className="rounded-2xl bg-[var(--color-surface-bg)] p-4">
            <p className="text-sm font-bold text-[var(--color-text-primary)]">Split payment</p>
            <div className="mt-3 grid gap-3 sm:grid-cols-3">
              <FormInput label="Cash" placeholder="₹0" />
              <FormInput label="UPI" placeholder="₹0" />
              <FormInput label="Card" placeholder="₹0" />
            </div>
          </div>
          <Button fullWidth className="h-11 rounded-2xl" icon={<Send className="h-4 w-4" />}>
            Save & print bill
          </Button>
        </div>
      </div>
    </div>
  );
};

const FormInput: React.FC<{ label: string; placeholder: string; type?: string }> = ({ label, placeholder, type }) => (
  <label className="block">
    <span className="mb-1.5 block text-xs font-bold uppercase tracking-wide text-gray-500">{label}</span>
    <Input
      type={type}
      className="!h-11 rounded-2xl border-[var(--color-border-strong)] bg-white"
      placeholder={placeholder}
    />
  </label>
);

const paymentStatusTone: Record<string, StatusTone> = {
  PAID: 'paid',
  PENDING: 'pending',
  PARTIALLY_PAID: 'partial',
};

const paymentStatusLabel: Record<string, string> = {
  PAID: 'Paid',
  PENDING: 'Pending',
  PARTIALLY_PAID: 'Partially Paid',
};

const whatsappStatusTone: Record<string, StatusTone> = {
  sent: 'approved',
  delivered: 'approved',
  read: 'approved',
  failed: 'danger',
  pending: 'pending',
};

const whatsappStatusLabel: Record<string, string> = {
  sent: 'Sent',
  delivered: 'Delivered',
  read: 'Read',
  failed: 'Failed',
  pending: 'Pending',
};

const BillsSkeletonRow: React.FC = () => (
  <tr>
    {Array.from({ length: 12 }).map((_, i) => (
      <td key={i} className="px-4 py-4">
        <div className="h-4 animate-pulse rounded bg-gray-200" />
      </td>
    ))}
  </tr>
);

function convertBillToAppointment(bill: BillListItem): AppointmentListItem {
  const billItems = bill.items || [];
  const services: AppointmentServiceSnapshot[] = billItems
    .filter((item) => (item.item_type || '').toUpperCase() !== 'PRODUCT')
    .map((item) => ({
      service_id: item.item_id || '',
      name: item.name || '',
      price: Math.max(0, Number(item.unit_price || 0) - Number(item.discount || 0)),
      duration_minutes: 30,
      tax_rate: Number(item.tax_rate || 0),
      staff_id: item.staff_id || null,
      staff_name: item.staff_name || null,
    }));

  const products: AppointmentProductSnapshot[] = billItems
    .filter((item) => (item.item_type || '').toUpperCase() === 'PRODUCT')
    .map((item) => ({
      product_id: item.item_id || '',
      name: item.name || '',
      price: Math.max(0, Number(item.unit_price || 0) - Number(item.discount || 0)),
      tax_rate: Number(item.tax_rate || 0),
      quantity: Number(item.quantity || 1),
      staff_id: item.staff_id || null,
      staff_name: item.staff_name || null,
    }));

  return {
    id: bill.appointment_id || bill.id,
    salon_id: bill.salon_id,
    customer_id: bill.customer_id,
    customer_name: bill.customer_name || 'Walk-in Customer',
    customer_phone: bill.customer_phone || '',
    staff_id: billItems[0]?.staff_id || '',
    start_datetime: bill.created_at || new Date().toISOString(),
    end_datetime: bill.created_at || new Date().toISOString(),
    total_price: bill.total_amount,
    status: bill.status || 'COMPLETED',
    booking_source: 'WALK_IN',
    payment_type: bill.payment_method || 'CASH',
    payment_methods: bill.payment_methods,
    payment_breakdown: bill.payment_breakdown,
    is_split_payment: bill.is_split_payment,
    payment_status: bill.payment_status || 'PAID',
    paid_amount: bill.paid_amount || 0,
    services,
    products,
    tips: (bill.tips || []).map((t) => ({
      tip_id: t.tip_id,
      staff_id: t.staff_id,
      staff_name: t.staff_name,
      amount: Number(t.amount || 0),
      notes: t.notes,
    })),
    tip_amount: Number(bill.tip_amount ?? bill.total_tips ?? 0),
    all_services: services,
    all_products: products,
    notes: bill.notes || '',
  };
}

const BillsSection: React.FC<{
  salonId: string;
  activeTab: string;
  canBulkUpload?: boolean;
  onOpenBulkModal?: () => void;
  refreshTrigger?: number;
}> = ({ salonId, activeTab, canBulkUpload, onOpenBulkModal, refreshTrigger }) => {
  const [searchParams, setSearchParams] = useSearchParams();
  const { month: currentMonthNum, year: currentYearNum } = getCurrentIstMonthYear();

  const urlMonth = Number(searchParams.get('month'));
  const urlYear = Number(searchParams.get('year'));

  const [selectedMonth, setSelectedMonth] = useState<number>(() => {
    return urlMonth >= 1 && urlMonth <= 12 ? urlMonth : currentMonthNum;
  });
  const [selectedYear, setSelectedYear] = useState<number>(() => {
    return urlYear >= 2000 && urlYear <= 2100 ? urlYear : currentYearNum;
  });

  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [paymentMethod, setPaymentMethod] = useState('');
  const [billStatus, setBillStatus] = useState('');
  const [staffName, setStaffName] = useState('');
  const [branchId, setBranchId] = useState(salonId);
  const [printingBillId, setPrintingBillId] = useState<string | null>(null);
  const [viewingBillId, setViewingBillId] = useState<string | null>(null);
  const [viewingInvoiceDetail, setViewingInvoiceDetail] = useState<BillDetail | null>(null);
  const [editingAppointment, setEditingAppointment] = useState<AppointmentListItem | null>(null);
  const [loadingEditBillId, setLoadingEditBillId] = useState<string | null>(null);
  const [fetchAppointmentDetail] = useLazyGetAppointmentDetailQuery();
  const userRole = useAppSelector((state) => state.auth.user?.role);
  const canEdit = canEditAppointment(userRole);
  const searchTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const LIMIT = 20;
  const [fetchBillDetail] = useLazyGetBillDetailQuery();

  const handleEditBill = async (bill: BillListItem) => {
    setLoadingEditBillId(bill.id);
    try {
      const targetId = bill.appointment_id || bill.id;
      let appt: AppointmentListItem | null = null;
      if (targetId) {
        try {
          const res = await fetchAppointmentDetail(targetId).unwrap();
          if (res?.data) {
            appt = res.data;
          }
        } catch {
          // Fallback to synthesizing appointment from bill if detail query fails
        }
      }
      if (!appt) {
        appt = convertBillToAppointment(bill);
      }
      setEditingAppointment(appt);
    } catch (err) {
      showToast('error', getApiErrorMessage(err, 'Failed to open bill for editing'));
    } finally {
      setLoadingEditBillId(null);
    }
  };

  const handleMonthChange = (newMonth: number, newYear: number) => {
    setSelectedMonth(newMonth);
    setSelectedYear(newYear);
    setPage(1);
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set('month', String(newMonth));
        next.set('year', String(newYear));
        return next;
      },
      { replace: true }
    );
  };

  const paymentStatusFilter =
    activeTab === 'paid' ? 'PAID'
      : activeTab === 'pending' ? 'PENDING'
        : activeTab === 'partially_paid' ? 'PARTIALLY_PAID'
          : undefined;

  const { data, isLoading, isFetching, isError, refetch } = useListBillsQuery(
    {
      salon_id: branchId || salonId,
      branch_id: branchId || undefined,
      page,
      limit: LIMIT,
      payment_status: paymentStatusFilter,
      bill_status: billStatus || undefined,
      payment_method: paymentMethod || undefined,
      staff_name: staffName || undefined,
      month: selectedMonth,
      year: selectedYear,
      search: debouncedSearch || undefined,
    },
    { skip: !(branchId || salonId) }
  );

  const items: BillListItem[] = data?.data?.items ?? [];
  const total = data?.data?.total ?? 0;
  const totalPages = data?.data?.pages ?? 1;
  const startItem = total === 0 ? 0 : (page - 1) * LIMIT + 1;
  const endItem = Math.min(page * LIMIT, total);

  // Backend aggregates query-wide totals across the entire month
  const totals = data?.data?.totals;
  const totalBills = totals?.total_bills ?? total;
  const totalRevenue = totals?.total_amount ?? items.reduce((s, b) => s + b.total_amount, 0);
  const totalPaid = totals?.total_paid ?? items.reduce((s, b) => s + b.paid_amount, 0);
  const totalPending = totals?.total_pending ?? items.reduce((s, b) => s + b.remaining_amount, 0);

  const handleSearchChange = (val: string) => {
    setSearch(val);
    if (searchTimer.current) clearTimeout(searchTimer.current);
    searchTimer.current = setTimeout(() => {
      setDebouncedSearch(val);
      setPage(1);
    }, 400);
  };

  const handlePrint = async (billId: string) => {
    setPrintingBillId(billId);
    try {
      const res = await fetchBillDetail(billId, false).unwrap();
      if (res?.data) {
        downloadInvoicePDF(res.data);
      } else {
        showToast('error', 'No printable data found for this bill');
      }
    } catch {
      showToast('error', 'Failed to fetch bill details for printing');
    } finally {
      setPrintingBillId(null);
    }
  };

  const handleViewInvoice = async (billId: string) => {
    setViewingBillId(billId);
    try {
      const res = await fetchBillDetail(billId, false).unwrap();
      if (res?.data) {
        setViewingInvoiceDetail(res.data);
      } else {
        showToast('error', 'No invoice detail found for this bill');
      }
    } catch {
      showToast('error', 'Failed to fetch invoice details');
    } finally {
      setViewingBillId(null);
    }
  };

  React.useEffect(() => {
    setBranchId(salonId);
  }, [salonId]);

  React.useEffect(() => {
    if (refreshTrigger && refreshTrigger > 0) {
      refetch();
    }
  }, [refreshTrigger, refetch]);

  const allowBulk = canBulkUpload ?? true;

  return (
    <SectionStack>
      {/* History and Billing Header Bar with Month Selector & Bulk Upload */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 bg-white p-4 md:p-5 rounded-2xl border border-[var(--color-border-soft)] shadow-soft">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-amber-50 text-[var(--color-brand-gold-dark)] border border-amber-200/60">
            <ReceiptText className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-bold text-[var(--color-text-primary)]">History and Billing</h2>
            <p className="text-xs text-[var(--color-text-secondary)]">
              Historical invoices, payments, and bulk imports · {MONTH_NAMES[selectedMonth - 1]} {selectedYear}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <MonthSelector
            month={selectedMonth}
            year={selectedYear}
            onChange={handleMonthChange}
            idPrefix="billing-header-month-selector"
          />
          {allowBulk && onOpenBulkModal && (
            <Button
              id="btn-bulk-upload-section"
              className="h-10 rounded-xl bg-[var(--color-brand-gold)] hover:brightness-105 text-white font-bold gap-2 shadow-sm px-5 flex items-center justify-center whitespace-nowrap"
              icon={<UploadCloud className="h-4 w-4 text-white" />}
              onClick={onOpenBulkModal}
            >
              Bulk Upload
            </Button>
          )}
        </div>
      </div>

      {/* Summary cards */}
      <SummaryCards
        items={[
          {
            label: 'Total Bills',
            value: String(totalBills),
            helper: `${MONTH_NAMES[selectedMonth - 1]} ${selectedYear}`,
            tone: 'bg-blue-50 text-blue-700',
            icon: ReceiptText,
          },
          {
            label: 'Total Amount',
            value: formatCurrency(totalRevenue),
            helper: `${MONTH_NAMES[selectedMonth - 1]} revenue`,
            tone: 'bg-emerald-50 text-emerald-700',
            icon: IndianRupee,
          },
          {
            label: 'Collected',
            value: formatCurrency(totalPaid),
            helper: `${MONTH_NAMES[selectedMonth - 1]} paid`,
            tone: 'bg-teal-50 text-teal-700',
            icon: CheckCircle2,
          },
          {
            label: 'Pending',
            value: formatCurrency(totalPending),
            helper: `${MONTH_NAMES[selectedMonth - 1]} pending`,
            tone: 'bg-amber-50 text-amber-700',
            icon: AlertCircle,
          },
        ]}
      />

      {/* Filters */}
      <div className="space-y-3 rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-3 shadow-soft">
        <div className="flex flex-wrap items-center justify-between gap-2.5 pb-2 border-b border-[var(--color-border-soft)]">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-bold text-[var(--color-text-secondary)] uppercase tracking-wider">
              Month Scope:
            </span>
            <MonthSelector
              month={selectedMonth}
              year={selectedYear}
              onChange={handleMonthChange}
              idPrefix="bills-filter-month-selector"
            />
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                const prevM = selectedMonth === 1 ? 12 : selectedMonth - 1;
                const prevY = selectedMonth === 1 ? selectedYear - 1 : selectedYear;
                handleMonthChange(prevM, prevY);
              }}
              className="rounded-xl px-3 py-1.5 text-xs font-semibold bg-[var(--color-surface-bg)] text-gray-700 hover:bg-gray-100 transition"
            >
              Prev Month
            </button>
            <button
              type="button"
              onClick={() => handleMonthChange(currentMonthNum, currentYearNum)}
              className={cn(
                'rounded-xl px-3 py-1.5 text-xs font-semibold transition',
                selectedMonth === currentMonthNum && selectedYear === currentYearNum
                  ? 'bg-[var(--color-brand-gold)] text-white'
                  : 'bg-[var(--color-surface-bg)] text-gray-700 hover:bg-gray-100'
              )}
            >
              This Month
            </button>
            <button
              type="button"
              onClick={() => {
                const nextM = selectedMonth === 12 ? 1 : selectedMonth + 1;
                const nextY = selectedMonth === 12 ? selectedYear + 1 : selectedYear;
                handleMonthChange(nextM, nextY);
              }}
              className="rounded-xl px-3 py-1.5 text-xs font-semibold bg-[var(--color-surface-bg)] text-gray-700 hover:bg-gray-100 transition"
            >
              Next Month
            </button>
          </div>
        </div>

        <div className="grid gap-2 xl:grid-cols-6">
          <div className="relative xl:col-span-2">
            <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400" />
            <Input
              className="!h-10 rounded-xl border-[var(--color-border-strong)] !pl-10"
              placeholder="Search invoice, customer, phone..."
              value={search}
              onChange={(e) => handleSearchChange(e.target.value)}
            />
          </div>
          <Select
            aria-label="Filter by payment method"
            className="!h-10 rounded-xl border-[var(--color-border-strong)]"
            value={paymentMethod}
            onChange={(e) => {
              setPaymentMethod(e.target.value);
              setPage(1);
            }}
            options={[
              { value: '', label: 'All Payment Methods' },
              { value: 'CASH', label: 'Cash' },
              { value: 'UPI', label: 'UPI' },
              { value: 'CARD', label: 'Card' },
              { value: 'SPLIT', label: 'Split' },
              { value: 'OTHER', label: 'Other' },
            ]}
            placeholder="All Payment Methods"
          />
          <Select
            className="!h-10 rounded-xl border-[var(--color-border-strong)]"
            value={billStatus}
            onChange={(e) => {
              setBillStatus(e.target.value);
              setPage(1);
            }}
            options={[
              { value: '', label: 'Bill Status' },
              { value: 'FINALIZED', label: 'Finalized' },
              { value: 'DRAFT', label: 'Draft' },
              { value: 'VOIDED', label: 'Voided' },
            ]}
          />
          <Input
            className="!h-10 rounded-xl border-[var(--color-border-strong)]"
            placeholder="Staff name"
            value={staffName}
            onChange={(e) => {
              setStaffName(e.target.value);
              setPage(1);
            }}
          />
          <Input
            className="!h-10 rounded-xl border-[var(--color-border-strong)]"
            placeholder="Branch ID"
            value={branchId}
            onChange={(e) => {
              setBranchId(e.target.value);
              setPage(1);
            }}
          />
        </div>
        <div className="flex items-center justify-between text-xs text-gray-500">
          <span>
            Viewing billing records for:{' '}
            <strong className="text-gray-700">
              {MONTH_NAMES[selectedMonth - 1]} {selectedYear}
            </strong>
          </span>
          {isFetching && !isLoading && <span>Refreshing...</span>}
        </div>
      </div>

      {/* Bills table */}
      <div className="overflow-hidden rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white shadow-soft">
        <div className="custom-scrollbar overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead className="sticky top-0 z-10 bg-[var(--color-surface-bg)] text-xs uppercase tracking-wide text-gray-500">
              <tr>
                <th className="whitespace-nowrap px-4 py-3 text-left font-bold">Invoice #</th>
                <th className="whitespace-nowrap px-4 py-3 text-left font-bold">Customer</th>
                <th className="whitespace-nowrap px-4 py-3 text-left font-bold">Services</th>
                <th className="whitespace-nowrap px-4 py-3 text-left font-bold">Staff</th>
                <th className="whitespace-nowrap px-4 py-3 text-left font-bold">Method</th>
                <th className="whitespace-nowrap px-4 py-3 text-left font-bold">Status</th>
                <th className="whitespace-nowrap px-4 py-3 text-left font-bold">WhatsApp</th>
                <th className="whitespace-nowrap px-4 py-3 text-right font-bold">Total</th>
                <th className="whitespace-nowrap px-4 py-3 text-right font-bold">Paid</th>
                <th className="whitespace-nowrap px-4 py-3 text-right font-bold">Remaining</th>
                <th className="whitespace-nowrap px-4 py-3 text-left font-bold">Date</th>
                <th className="sticky right-0 bg-[var(--color-surface-bg)] px-4 py-3 text-right font-bold">
                  Actions
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--color-border-soft)]">
              {isLoading ? (
                Array.from({ length: 6 }).map((_, i) => <BillsSkeletonRow key={i} />)
              ) : isError ? (
                <tr>
                  <td colSpan={12} className="px-4 py-12 text-center text-sm text-red-500">
                    Failed to load bills. Please try again.
                  </td>
                </tr>
              ) : !salonId ? (
                <tr>
                  <td colSpan={12} className="px-4 py-12 text-center text-sm text-amber-700">
                    Select a salon to view bills.
                  </td>
                </tr>
              ) : items.length === 0 ? (
                <tr>
                  <td colSpan={12} className="px-4 py-16 text-center">
                    <div className="flex flex-col items-center gap-2">
                      <ReceiptText className="h-10 w-10 text-gray-300" />
                      <p className="text-sm font-medium text-gray-500">
                        No billing records found for {MONTH_NAMES[selectedMonth - 1]} {selectedYear}.
                      </p>
                      <p className="text-xs text-gray-400">
                        Bills are auto-generated when appointments are submitted or quick bills are created.
                      </p>
                    </div>
                  </td>
                </tr>
              ) : (
                items.map((bill) => {
                  const statusTone = paymentStatusTone[bill.payment_status] ?? 'neutral';
                  const whatsappStatus = bill.whatsapp_status || 'pending';
                  const whatsappTone = whatsappStatusTone[whatsappStatus] ?? 'neutral';
                  return (
                    <tr
                      key={bill.id}
                      className="transition hover:bg-[var(--color-surface-bg)]/70"
                    >
                      <td className="whitespace-nowrap px-4 py-4">
                        <span className="font-mono text-xs font-bold text-gray-900">
                          {bill.invoice_number}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-4 py-4">
                        <CustomerCell
                          name={bill.customer_name || 'Unknown'}
                          subtitle={bill.customer_phone || undefined}
                        />
                      </td>
                      <td className="max-w-[160px] px-4 py-4 text-gray-600">
                        <span className="line-clamp-2 text-xs">{bill.items_summary || '-'}</span>
                        {Number(bill.tip_amount ?? bill.total_tips ?? 0) > 0 && (
                          <span className="mt-1 inline-flex items-center rounded-md bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800 border border-amber-200/70">
                            {bill.tips_summary || `Tips: ${formatCurrency(Number(bill.tip_amount ?? bill.total_tips ?? 0))}`}
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-4 text-xs text-gray-600">
                        <ServiceStaffCell
                          staffText={formatBillStaffSummary(bill)}
                          tooltipTitle="Staff"
                        />
                      </td>
                      <td className="whitespace-nowrap px-4 py-4 text-xs text-gray-600">
                        <PaymentMethodBadge
                          paymentMethod={bill.payment_method}
                          paymentMethods={bill.payment_methods}
                          paymentBreakdown={bill.payment_breakdown}
                          isSplitPayment={bill.is_split_payment}
                          refundedAmount={bill.refunded_amount}
                        />
                      </td>
                      <td className="whitespace-nowrap px-4 py-4">
                        <StatusBadge
                          status={statusTone}
                          label={paymentStatusLabel[bill.payment_status] ?? bill.payment_status}
                        />
                      </td>
                      <td className="whitespace-nowrap px-4 py-4">
                        <StatusBadge
                          status={whatsappTone}
                          label={whatsappStatusLabel[whatsappStatus] ?? whatsappStatus}
                        />
                      </td>
                      <td className="whitespace-nowrap px-4 py-4 text-right font-bold text-gray-900">
                        {formatCurrency(bill.total_amount)}
                      </td>
                      <td className="whitespace-nowrap px-4 py-4 text-right font-semibold text-emerald-700">
                        {formatCurrency(bill.paid_amount)}
                      </td>
                      <td className="whitespace-nowrap px-4 py-4 text-right font-semibold text-amber-700">
                        {bill.remaining_amount > 0
                          ? formatCurrency(bill.remaining_amount)
                          : '-'}
                      </td>
                      <td className="whitespace-nowrap px-4 py-4 text-xs text-gray-500">
                        <p className="font-medium text-gray-900">{formatDateDMY(bill.created_at)}</p>
                        <p className="text-[11px] text-gray-500">{formatTimeIST(bill.created_at)}</p>
                      </td>
                      <td className="sticky right-0 bg-white px-4 py-4">
                        <div className="flex items-center justify-end gap-1.5">
                          <button
                            type="button"
                            onClick={() => handleViewInvoice(bill.id)}
                            title="View formatted invoice"
                            disabled={viewingBillId === bill.id}
                            className="inline-flex items-center gap-1 rounded-xl border border-[var(--color-border-strong)] bg-white px-2.5 py-1.5 text-xs font-semibold text-gray-700 shadow-sm transition hover:border-[var(--color-brand-gold)] hover:text-[var(--color-brand-gold-dark)] disabled:opacity-40"
                          >
                            <Eye className="h-3.5 w-3.5" />
                            {viewingBillId === bill.id ? 'Loading...' : 'View'}
                          </button>
                          {canEdit && (
                            <button
                              type="button"
                              onClick={() => handleEditBill(bill)}
                              title="Edit bill"
                              disabled={loadingEditBillId === bill.id}
                              className="inline-flex items-center gap-1 rounded-xl border border-[var(--color-border-strong)] bg-white px-2.5 py-1.5 text-xs font-semibold text-[var(--color-brand-gold-dark)] shadow-sm transition hover:border-[var(--color-brand-gold)] hover:bg-[var(--color-brand-gold)]/10 disabled:opacity-40"
                            >
                              <Pencil className="h-3.5 w-3.5" />
                              {loadingEditBillId === bill.id ? 'Loading...' : 'Edit'}
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => handlePrint(bill.id)}
                            title="Download PDF invoice"
                            disabled={printingBillId === bill.id}
                            className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-border-strong)] bg-white px-3 py-1.5 text-xs font-semibold text-gray-700 shadow-sm transition hover:border-[var(--color-brand-gold)] hover:text-[var(--color-brand-gold-dark)]"
                          >
                            <Printer className="h-3.5 w-3.5" />
                            {printingBillId === bill.id ? 'Printing...' : 'Print'}
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination */}
        {!isLoading && total > 0 && (
          <div className="flex flex-col gap-3 border-t border-[var(--color-border-soft)] px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-xs text-gray-500">
              Showing{' '}
              <span className="font-medium">
                {startItem}–{endItem}
              </span>{' '}
              of <span className="font-medium">{total}</span> bills
            </p>
            <div className="flex flex-wrap items-center gap-1">
              <button
                className="rounded-lg p-2 text-gray-400 hover:bg-gray-100 disabled:opacity-40"
                onClick={() => setPage((p) => p - 1)}
                disabled={page <= 1 || isFetching}
              >
                <ChevronLeft className="h-4 w-4" />
              </button>
              {Array.from({ length: Math.min(totalPages, 5) }, (_, i) => {
                const pn =
                  totalPages <= 5
                    ? i + 1
                    : page <= 3
                      ? i + 1
                      : page >= totalPages - 2
                        ? totalPages - 4 + i
                        : page - 2 + i;
                if (pn < 1 || pn > totalPages) return null;
                return (
                  <button
                    key={pn}
                    onClick={() => setPage(pn)}
                    disabled={isFetching}
                    className={cn(
                      'flex h-8 w-8 items-center justify-center rounded-lg text-xs font-bold transition',
                      pn === page
                        ? 'bg-[var(--color-brand-gold)] text-white'
                        : 'text-gray-500 hover:bg-gray-100'
                    )}
                  >
                    {pn}
                  </button>
                );
              })}
              <button
                className="rounded-lg p-2 text-gray-400 hover:bg-gray-100 disabled:opacity-40"
                onClick={() => setPage((p) => p + 1)}
                disabled={page >= totalPages || isFetching}
              >
                <ChevronRight className="h-4 w-4" />
              </button>
            </div>
          </div>
        )}
        {/* Edit Bill Modal */}
        <EditAppointmentModal
          open={Boolean(editingAppointment)}
          appointment={editingAppointment}
          salonId={branchId || salonId}
          onClose={() => setEditingAppointment(null)}
          onSuccess={() => {
            setEditingAppointment(null);
            refetch();
          }}
        />
        {viewingInvoiceDetail && (
          <InvoiceDetailModal
            detail={viewingInvoiceDetail}
            onClose={() => setViewingInvoiceDetail(null)}
          />
        )}
      </div>
    </SectionStack>
  );
};


const CustomerCell: React.FC<{ name: string; subtitle?: string }> = ({ name, subtitle }) => (
  <div className="flex items-center gap-3">
    <div className="flex h-9 w-9 items-center justify-center rounded-full bg-gradient-to-br from-[var(--color-brand-gold-light)] to-[var(--color-brand-gold)] text-xs font-bold text-white">
      {name
        .split(' ')
        .map((part) => part[0])
        .slice(0, 2)
        .join('')}
    </div>
    <div>
      <p className="font-bold text-[var(--color-text-primary)]">{name}</p>
      {subtitle && <p className="text-xs text-gray-500">{subtitle}</p>}
    </div>
  </div>
);

const SectionStack: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div className="space-y-5">{children}</div>
);

const BillingFinance: React.FC = () => {
  const { financeSection, orgId } = useParams<{ financeSection?: string; orgId?: string }>();
  const storedOrgId = useAppSelector((state) => state.auth.orgId);
  const selectedSalonId = useAppSelector((state) => state.auth.selectedSalonId);
  const user = useAppSelector((state) => state.auth.user);
  const role = user?.role;
  const isSuperAdminUser = role === 'super_admin';
  const salonId = (orgId ?? (isSuperAdminUser ? selectedSalonId : storedOrgId) ?? '').trim();

  // Role check: Salon Owner, Salon Admin, Salon Manager, Super Admin, and admin/owner aliases
  const isEmployeeOnly = role === ROLES.EMPLOYEE || role === ROLES.USER;
  const canBulkUpload = !isEmployeeOnly;

  const [bulkModalOpen, setBulkModalOpen] = useState(false);
  const [billsRefreshTrigger, setBillsRefreshTrigger] = useState(0);

  const activeSection: SectionKey = isSectionKey(financeSection) ? financeSection : 'bills';
  const [activeTabs, setActiveTabs] = useState<Record<SectionKey, string>>({
    bills: 'all',
    payroll: 'structure',
    expenses: 'all',
    tips: 'balance',
  });
  const [drawerOpen, setDrawerOpen] = useState(false);

  const currentSection = sectionItems.find((item) => item.key === activeSection) ?? sectionItems[0];
  const tabs = tabsBySection[activeSection];
  const activeTab = activeTabs[activeSection];

  const content = useMemo(() => {
    switch (activeSection) {
      case 'bills':
        return (
          <BillsSection
            salonId={salonId}
            activeTab={activeTab}
            canBulkUpload={canBulkUpload}
            onOpenBulkModal={() => setBulkModalOpen(true)}
            refreshTrigger={billsRefreshTrigger}
          />
        );
      case 'payroll':
        return <PayrollSection activeTab={activeTab} salonId={salonId} />;
      case 'expenses':
        return <ExpensesSection activeTab={activeTab} salonId={salonId} />;
      case 'tips':
        return <TipsManagementSection salonId={salonId} activeTab={activeTab} />;


      default:
        return null;
    }
  }, [activeSection, activeTab, salonId, canBulkUpload, billsRefreshTrigger]);

  return (
    <div className="min-h-screen bg-[var(--color-surface-bg)] p-3.5 sm:p-5 md:p-6 xl:p-8">
      <div className="mx-auto max-w-[1680px] space-y-5">
        <PageHeader
          section={currentSection.label}
          subtitle={currentSection.description}
          onOpenDrawer={() => setDrawerOpen(true)}
          canBulkUpload={activeSection === 'bills' && canBulkUpload}
          onOpenBulkModal={() => setBulkModalOpen(true)}
        />

        <main className="min-w-0 space-y-5">
          <div className="flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between">
            <TabNavigation
              tabs={tabs}
              value={activeTab}
              onChange={(value) => setActiveTabs((prev) => ({ ...prev, [activeSection]: value }))}
            />
          </div>
          {content}
        </main>
      </div>
      <SideDrawer open={drawerOpen} onClose={() => setDrawerOpen(false)} />
      <BulkBillingModal
        open={bulkModalOpen}
        salonId={salonId}
        onClose={() => setBulkModalOpen(false)}
        onSuccess={() => {
          setBillsRefreshTrigger((prev) => prev + 1);
        }}
      />
    </div>
  );
};

export default BillingFinance;
