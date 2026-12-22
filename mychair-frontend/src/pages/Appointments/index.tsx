import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  ClipboardList,
  Download,
  Eye,
  Pencil,
  Plus,
  ReceiptText,
  Search,
  Sparkles,
  Trash2,
  UploadCloud,
  UserPlus,
} from 'lucide-react';
import { useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom';

import BulkBillingModal from '../../components/billing/BulkBillingModal';
import InvoiceDetailModal from '../../components/billing/InvoiceDetailModal';
import PaymentMethodBadge from '../../components/billing/PaymentMethodBadge';
import ServiceStaffCell from '../../components/billing/ServiceStaffCell';
import {
  EMPTY_SPLIT_AMOUNTS,
  SplitAmountsState,
  SplitPaymentSection,
  roundCurrency,
  splitAmountsFromBreakdown,
  validateSplitPaymentAllocation,
} from '../../components/billing/SplitPaymentSection';
import { formatCurrency } from '../../utils/currency';
import { useFeatureLockAccess } from '../../components/featureLock/FeatureLockGuard';
import { EditAppointmentModal, canEditAppointment } from '../../components/appointments/EditAppointmentModal';
import { Button, CommonDropdown, Input, Modal, MonthSelector, MONTH_NAMES, Select } from '../../components/common';
import ModalBody from '../../components/common/Modal/ModalBody';
import ModalFooter from '../../components/common/Modal/ModalFooter';
import ModalHeader from '../../components/common/Modal/ModalHeader';
import { useDebouncedSearch } from '../../hooks';
import { useAppointmentNotifications } from '../../hooks/useAppointmentNotifications';
import { generateLocalClientId } from '../../utils/clientId';
import { useAppSelector } from '../../redux/hooks';
import {
  useCreateAppointmentClientMutation,
  useCreateFrontDeskAppointmentMutation,
  useGetAppointmentClientHistoryQuery,
  useGetAppointmentSalonProductsQuery,
  useGetAppointmentSalonServicesQuery,
  useGetAppointmentStaffQuery,
  useGetRegisterTodayAppointmentsQuery,
  useLazyCheckAppointmentClientPhoneQuery,
  useLazyGenerateAppointmentClientIdQuery,
  useLazyGetAppointmentDetailQuery,
  useLazyGetBillByAppointmentQuery,
  useLazySearchAppointmentClientsQuery,
  useListAppointmentsQuery,
  useUpdateAppointmentPaymentMutation,
} from '../../redux/slices/appointments/appointmentsApi';
import { useLazyGetBillDetailQuery } from '../../redux/slices/billing/billingApi';
import type { BillDetail } from '../../redux/slices/billing/Types';
import {
  AppointmentClient,
  AppointmentListItem,
  AppointmentProductOption,
  AppointmentProductSnapshot,
  AppointmentServiceOption,
  AppointmentServiceSnapshot,
  AppointmentStaffOption,
  CreateFrontDeskAppointmentRequest,
  PaymentBreakdownItem,
  TodayAppointmentItem,
} from '../../redux/slices/appointments/Types';
import { getApiErrorMessage } from '../../utils/apiErrors';
import { cn } from '../../utils/cn';
import {
  formatDateDMY,
  formatTimeIST,
  formatTimeTo12Hour,
  getAppointmentTargetDate,
  getCurrentIstMonthYear,
  getTodayIstDateStr,
  toDateTimeInputValue,
} from '../../utils/utilities';
import { downloadInvoicePDF } from '../../utils/invoicePdf';
import { collapseAppointmentServiceRows } from '../../utils/serviceStaffDisplay';
import { showToast } from '../../components/common/Toast/toastService';
import { isSuperAdmin as checkSuperAdmin, normalizeRole } from '../../config/rbac';
import { ROLES, ROUTE_PATHS } from '../../constants';

/* ─── types ─────────────────────────────────────────────── */
type Tab = 'entry' | 'list';

type ServiceRow = {
  id: string;
  salon_service_id: string;
  service_id: string;
  staff_id: string;
  price: string;
  _prefillServiceName?: string;
  _prefillPricingType?: string | null;
  _prefillStaffUserId?: string;
  _prefillStaffName?: string;
};

type ProductRow = {
  id: string;
  salon_product_id: string;
  product_id: string;
  staff_id: string;
  price: string;
  quantity: string;
  _prefillProductName?: string;
  _prefillStaffUserId?: string;
  _prefillStaffName?: string;
};

type TipRow = {
  id: string;
  tip_id?: string;
  staff_id: string;
  amount: string;
  _prefillStaffUserId?: string;
  _prefillStaffName?: string;
};

/* ─── constants ──────────────────────────────────────────── */
const PAGE_SIZE = 15;

const paymentMethodOptions = [
  { value: 'CASH', label: 'Cash' },
  { value: 'UPI', label: 'UPI' },
  { value: 'CARD', label: 'Card' },
  { value: 'SPLIT', label: 'Split Payment' },
];

const paymentStatusOptions = [
  { value: 'PAID', label: 'Paid' },
  { value: 'PENDING', label: 'Pending' },
  { value: 'PARTIALLY_PAID', label: 'Partial' },
];

const clientGenderOptions = [
  { value: 'MALE', label: 'Male' },
  { value: 'FEMALE', label: 'Female' },
  { value: 'OTHER', label: 'Other' },
  { value: 'PREFER_NOT_TO_SAY', label: 'Prefer not to say' },
];

const paymentStatusStyles: Record<string, string> = {
  PAID: 'bg-emerald-100 text-emerald-700',
  PENDING: 'bg-amber-100 text-amber-700',
  PARTIALLY_PAID: 'bg-blue-100 text-blue-700',
};

const paymentStatusLabels: Record<string, string> = {
  PAID: 'Paid',
  PENDING: 'Pending',
  PARTIALLY_PAID: 'Partial',
};

function canUpdatePaymentStatus(status: string | undefined): boolean {
  const normalized = (status || '').toUpperCase();
  return normalized === 'PENDING' || normalized === 'PARTIALLY_PAID';
}

function nextPaymentStatusOptions(current: string): { value: string; label: string }[] {
  if ((current || '').toUpperCase() === 'PARTIALLY_PAID') {
    return [{ value: 'PAID', label: 'Paid (Complete)' }];
  }
  return [
    { value: 'PARTIALLY_PAID', label: 'Partial' },
    { value: 'PAID', label: 'Paid (Complete)' },
  ];
}

/* ─── helpers ────────────────────────────────────────────── */
function createRow(staffId: string = ''): ServiceRow {
  return { id: crypto.randomUUID(), salon_service_id: '', service_id: '', staff_id: staffId, price: '' };
}

function createProductRow(): ProductRow {
  return {
    id: crypto.randomUUID(),
    salon_product_id: '',
    product_id: '',
    staff_id: '',
    price: '',
    quantity: '1',
  };
}

function createTipRow(staffId: string = ''): TipRow {
  return {
    id: crypto.randomUUID(),
    staff_id: staffId,
    amount: '',
  };
}

function canManageMembership(role: string | undefined): boolean {
  const normalized = normalizeRole(role);
  return (
    normalized === ROLES.SUPER_ADMIN ||
    normalized === ROLES.SALON_OWNER ||
    normalized === ROLES.SALON_ADMIN ||
    normalized === ROLES.ADMIN ||
    normalized === ROLES.SALON_MANAGER
  );
}

function resolveServicePriceForClient(
  service: AppointmentServiceOption | undefined,
  isMember: boolean | undefined
): string {
  if (!service) return '';
  if (
    isMember &&
    service.member_price !== null &&
    service.member_price !== undefined
  ) {
    return String(service.member_price);
  }
  return String(service.price);
}

function hasValidPrice(value: string): boolean {
  return value.trim() !== '' && Number.isFinite(Number(value)) && Number(value) >= 0;
}

function hasValidQuantity(value: string): boolean {
  const qty = Number(value);
  return value.trim() !== '' && Number.isInteger(qty) && qty >= 1;
}

function isServiceRowComplete(row: ServiceRow): boolean {
  return Boolean(row.salon_service_id && row.staff_id && hasValidPrice(row.price));
}

function isServiceRowBlank(row: ServiceRow): boolean {
  return !row.salon_service_id && !row.service_id && !row.staff_id && row.price.trim() === '';
}

function isProductRowBlank(row: ProductRow): boolean {
  return (
    !row.salon_product_id &&
    !row.product_id &&
    !row.staff_id &&
    row.price.trim() === '' &&
    (row.quantity.trim() === '' || row.quantity.trim() === '1')
  );
}

function isProductRowComplete(row: ProductRow): boolean {
  return Boolean(
    row.salon_product_id && row.staff_id && hasValidPrice(row.price) && hasValidQuantity(row.quantity)
  );
}

function isTipRowBlank(row: TipRow): boolean {
  return !row.staff_id && row.amount.trim() === '';
}

function hasValidTipAmount(value: string): boolean {
  const num = Number(value);
  return value.trim() !== '' && Number.isFinite(num) && num > 0;
}

function isTipRowComplete(row: TipRow): boolean {
  return Boolean(row.staff_id && hasValidTipAmount(row.amount));
}

function productLineTotal(unitPrice: string | number, quantity: string | number): number {
  const price = Number(unitPrice || 0);
  const qty = Math.max(1, Number(quantity || 1));
  return price * qty;
}

function formatProductListLabel(product: {
  name: string;
  quantity?: number;
  display_name?: string;
}): string {
  // Quantity has its own column — product name must appear once.
  return product.display_name || product.name;
}

function formatClientDisplay(client: { name?: string | null; phone?: string | null }): string {
  const name = (client.name || '').trim();
  const phone = (client.phone || '').trim();
  if (name && phone) return `${name} (${phone})`;
  return name || phone;
}

function isBillableAppointmentStatus(status?: string | null): boolean {
  const upper = (status || '').trim().toUpperCase();
  return upper !== 'COMPLETED' && upper !== 'BILLED' && upper !== 'CANCELLED';
}

function findMatchingSalonService(
  services: AppointmentServiceOption[],
  svc: Partial<AppointmentServiceSnapshot>
): AppointmentServiceOption | undefined {
  const targetSalonServiceId = (svc.salon_service_id || '').trim();
  const targetServiceId = (svc.service_id || '').trim();
  const targetName = (svc.name || '').trim().toLowerCase();

  return services.find(
    (item) =>
      (targetSalonServiceId && item.salon_service_id === targetSalonServiceId) ||
      (targetServiceId && item.salon_service_id === targetServiceId) ||
      (targetServiceId && item.service_id === targetServiceId) ||
      (targetName && item.service_name.trim().toLowerCase() === targetName)
  );
}

function findMatchingSalonProduct(
  products: AppointmentProductOption[],
  prod: Partial<AppointmentProductSnapshot>
): AppointmentProductOption | undefined {
  const targetSalonProductId = (prod.salon_product_id || '').trim();
  const targetProductId = (prod.product_id || '').trim();
  const targetName = (prod.name || '').trim().toLowerCase();

  return products.find(
    (item) =>
      (targetSalonProductId && item.salon_product_id === targetSalonProductId) ||
      (targetProductId && item.salon_product_id === targetProductId) ||
      (targetProductId && item.product_id === targetProductId) ||
      (targetName && item.product_name.trim().toLowerCase() === targetName)
  );
}

function findMatchingStaffId(
  staff: AppointmentStaffOption[],
  preferredUserId?: string | null,
  rawStaffId?: string | null,
  staffName?: string | null
): string {
  const userId = (preferredUserId || '').trim();
  if (userId && staff.some((member) => member.id === userId)) {
    return userId;
  }
  const rawId = (rawStaffId || '').trim();
  if (rawId && staff.some((member) => member.id === rawId)) {
    return rawId;
  }
  const cleanedName = (staffName || '').trim().toLowerCase();
  if (cleanedName) {
    const byName = staff.find((member) => member.name.trim().toLowerCase() === cleanedName);
    if (byName) return byName.id;
  }
  return userId || rawId || '';
}

function resolvePrefilledServicePrice(
  svc: Partial<AppointmentServiceSnapshot>,
  matchedService: AppointmentServiceOption | undefined,
  isMember: boolean | undefined
): string {
  if (svc.price !== undefined && svc.price !== null && Number.isFinite(Number(svc.price))) {
    const numericPrice = Number(svc.price);
    if (
      !svc.pricing_type &&
      isMember &&
      matchedService &&
      matchedService.member_price !== null &&
      matchedService.member_price !== undefined &&
      Math.abs(numericPrice - matchedService.price) < 0.01
    ) {
      return String(matchedService.member_price);
    }
    return String(svc.price);
  }
  return resolveServicePriceForClient(matchedService, isMember);
}

function formatTime(value?: string | null): string {
  return formatTimeIST(value, '-');
}

/* ─── List tab skeleton row ─────────────────────────────── */
const SkeletonRow: React.FC = () => (
  <tr>
    {Array.from({ length: 15 }).map((_, i) => (
      <td key={i} className="px-3 py-3">
        <div className="h-4 animate-pulse rounded bg-gray-200" />
      </td>
    ))}
  </tr>
);

/* ─── Payment update modal ───────────────────────────────── */
const PaymentUpdateModal: React.FC<{
  open: boolean;
  appointment: AppointmentListItem | null;
  isLoading: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    payment_status: 'PAID' | 'PARTIALLY_PAID';
    paid_amount?: number;
    payment_type?: string;
    payments?: PaymentBreakdownItem[];
    idempotency_key?: string;
  }) => Promise<void>;
}> = ({ open, appointment, isLoading, onClose, onSubmit }) => {
  const [nextStatus, setNextStatus] = useState('PAID');
  const [paidAmount, setPaidAmount] = useState('');
  const [paymentType, setPaymentType] = useState('CASH');
  const [splitAmounts, setSplitAmounts] = useState<SplitAmountsState>(EMPTY_SPLIT_AMOUNTS);
  const [idempotencyKey, setIdempotencyKey] = useState('');

  useEffect(() => {
    if (!appointment || !open) return;
    const options = nextPaymentStatusOptions(appointment.payment_status);
    setNextStatus(options[0]?.value ?? 'PAID');
    setPaidAmount(
      appointment.payment_status === 'PARTIALLY_PAID'
        ? String(appointment.paid_amount || '')
        : ''
    );
    const existingMethod = (appointment.payment_type || '').trim().toUpperCase();
    const isExistingSplit =
      existingMethod === 'SPLIT' ||
      Boolean(appointment.is_split_payment) ||
      (appointment.payment_breakdown?.length ?? 0) > 1;
    setPaymentType(isExistingSplit ? 'SPLIT' : existingMethod || 'CASH');
    setSplitAmounts(EMPTY_SPLIT_AMOUNTS);
    setIdempotencyKey(crypto.randomUUID());
  }, [appointment, open]);

  if (!appointment) return null;

  const total = Number(appointment.total_price || 0);
  const alreadyPaid = Number(appointment.paid_amount || 0);
  const remainingToCollect = roundCurrency(Math.max(0, total - alreadyPaid));
  const splitValidation =
    paymentType === 'SPLIT'
      ? validateSplitPaymentAllocation(splitAmounts, remainingToCollect, nextStatus)
      : null;

  const remainingPreview =
    paymentType === 'SPLIT' && splitValidation
      ? roundCurrency(Math.max(0, remainingToCollect - splitValidation.allocatedTotal))
      : nextStatus === 'PARTIALLY_PAID' && paidAmount
        ? Math.max(0, total - Number(paidAmount))
        : nextStatus === 'PAID'
          ? 0
          : Math.max(0, total - alreadyPaid);

  const handleSubmit = async () => {
    if (paymentType === 'SPLIT') {
      if (!splitValidation || !splitValidation.valid) {
        showToast('warning', splitValidation?.error || 'Enter a valid split payment breakdown');
        return;
      }
      if (nextStatus === 'PARTIALLY_PAID') {
        if (splitValidation.allocatedTotal >= remainingToCollect - 0.005) {
          showToast('warning', 'For partial payment, collected amount must be less than remaining balance');
          return;
        }
        await onSubmit({
          payment_status: 'PARTIALLY_PAID',
          paid_amount: roundCurrency(alreadyPaid + splitValidation.allocatedTotal),
          payment_type: 'SPLIT',
          payments: splitValidation.breakdown,
          idempotency_key: idempotencyKey || undefined,
        });
        return;
      }
      await onSubmit({
        payment_status: 'PAID',
        payment_type: 'SPLIT',
        payments: splitValidation.breakdown,
        idempotency_key: idempotencyKey || undefined,
      });
      return;
    }

    if (nextStatus === 'PARTIALLY_PAID') {
      const amount = Number(paidAmount);
      if (!paidAmount || !Number.isFinite(amount) || amount <= 0) {
        showToast('warning', 'Enter a valid paid amount');
        return;
      }
      if (amount <= alreadyPaid) {
        showToast('warning', 'Paid amount must be greater than amount already paid');
        return;
      }
      if (amount >= total) {
        showToast('warning', 'For partial payment, amount must be less than total');
        return;
      }
      await onSubmit({
        payment_status: 'PARTIALLY_PAID',
        paid_amount: amount,
        payment_type: paymentType,
        idempotency_key: idempotencyKey || undefined,
      });
      return;
    }
    await onSubmit({
      payment_status: 'PAID',
      payment_type: paymentType,
      idempotency_key: idempotencyKey || undefined,
    });
  };

  return (
    <Modal open={open} onClose={onClose} size="md" isShowIcon>
      <ModalHeader>
        <div>
          <h2 className="text-xl font-semibold text-gray-900">Update payment status</h2>
          <p className="mt-1 text-sm font-normal text-gray-500">
            {appointment.customer_name} · {formatDateDMY(appointment.start_datetime)}
          </p>
        </div>
      </ModalHeader>
      <ModalBody className="space-y-4">
        <div className="rounded-xl bg-gray-50 p-3 text-sm">
          <div className="flex justify-between gap-3">
            <span className="text-gray-500">Current status</span>
            <span className="font-medium text-gray-900">
              {paymentStatusLabels[appointment.payment_status] ?? appointment.payment_status}
            </span>
          </div>
          <div className="mt-1 flex justify-between gap-3">
            <span className="text-gray-500">Total</span>
            <span className="font-medium text-gray-900">₹{total}</span>
          </div>
          <div className="mt-1 flex justify-between gap-3">
            <span className="text-gray-500">Already paid</span>
            <span className="font-medium text-gray-900">₹{alreadyPaid}</span>
          </div>
        </div>
        <div>
          <label className="mb-1 block text-xs font-medium text-gray-600">New payment status</label>
          <Select
            value={nextStatus}
            onChange={(e) => {
              setNextStatus(e.target.value);
              if (e.target.value !== 'PARTIALLY_PAID') setPaidAmount('');
            }}
            options={nextPaymentStatusOptions(appointment.payment_status)}
            placeholder="Select status"
          />
        </div>
        <div>
          <label className="mb-1 block text-xs font-medium text-gray-600">Payment method</label>
          <Select
            value={paymentType}
            onChange={(e) => setPaymentType(e.target.value)}
            options={paymentMethodOptions}
            placeholder="Payment method"
          />
        </div>
        {paymentType === 'SPLIT' ? (
          <div className="space-y-2">
            {alreadyPaid > 0 && (
              <p className="text-xs text-gray-500">
                Enter this payment&apos;s split breakdown for remaining balance of ₹{remainingToCollect.toFixed(2)}.
              </p>
            )}
            <SplitPaymentSection
              billTotal={remainingToCollect}
              amounts={splitAmounts}
              onChange={setSplitAmounts}
              paymentStatus={nextStatus}
              compact
            />
          </div>
        ) : (
          <>
            {nextStatus === 'PARTIALLY_PAID' && (
              <div className="space-y-2 rounded-xl border border-violet-200 bg-violet-50 p-3">
                <label className="mb-1 block text-xs font-medium text-violet-700">
                  Paid amount <span className="text-red-500">*</span>
                </label>
                <Input
                  type="number"
                  min={alreadyPaid + 0.01}
                  max={total - 0.01}
                  placeholder="Enter total amount paid so far"
                  value={paidAmount}
                  onChange={(e) => setPaidAmount(e.target.value)}
                />
                <div className="flex justify-between text-sm">
                  <span className="text-gray-600">Remaining</span>
                  <span className="font-semibold text-amber-700">₹{remainingPreview.toFixed(2)}</span>
                </div>
              </div>
            )}
            {nextStatus === 'PAID' && (
              <p className="text-sm text-emerald-700">
                Marking as paid will set paid amount to the full total (₹{total}).
              </p>
            )}
          </>
        )}
      </ModalBody>
      <ModalFooter>
        <Button type="button" variant="secondary" onClick={onClose}>
          Cancel
        </Button>
        <Button type="button" isLoading={isLoading} onClick={handleSubmit}>
          Update status
        </Button>
      </ModalFooter>
    </Modal>
  );
};


/* ─── Appointment List Tab ───────────────────────────────── */
const AppointmentListTab: React.FC<{
  salonId: string;
  highlightAppointmentId?: string | null;
  initialSearch?: string;
  onHighlightConsumed?: () => void;
}> = ({ salonId, highlightAppointmentId = null, initialSearch = '', onHighlightConsumed }) => {
  const { month: istMonth, year: istYear } = getCurrentIstMonthYear();
  const [selectedMonth, setSelectedMonth] = useState<number>(istMonth);
  const [selectedYear, setSelectedYear] = useState<number>(istYear);

  const [page, setPage] = useState(1);
  const [search, setSearch] = useState(initialSearch);
  const [paymentStatusFilter, setPaymentStatusFilter] = useState('');
  const [paymentMethodFilter, setPaymentMethodFilter] = useState('');
  const [sortBy] = useState('billing_created_at');
  const [sortOrder, setSortOrder] = useState<'desc' | 'asc'>('desc');
  const [debouncedSearch, setDebouncedSearch] = useState(initialSearch);
  const [downloadingBillId, setDownloadingBillId] = useState<string | null>(null);
  const [viewingInvoiceId, setViewingInvoiceId] = useState<string | null>(null);
  const [viewingInvoiceDetail, setViewingInvoiceDetail] = useState<BillDetail | null>(null);
  const [updatingAppointment, setUpdatingAppointment] = useState<AppointmentListItem | null>(null);
  const [editingAppointment, setEditingAppointment] = useState<AppointmentListItem | null>(null);
  const [activeHighlightId, setActiveHighlightId] = useState<string | null>(highlightAppointmentId);
  const searchTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const highlightTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const handleMonthChange = (newMonth: number, newYear: number) => {
    setSelectedMonth(newMonth);
    setSelectedYear(newYear);
    setPage(1);
  };

  const userRole = useAppSelector((state) => state.auth.user?.role);
  const canEdit = canEditAppointment(userRole);
  const normalizedUserRole = normalizeRole(userRole);
  const isEmployeeOnly = normalizedUserRole === ROLES.EMPLOYEE || normalizedUserRole === ROLES.USER;
  const canBulkUpload = !isEmployeeOnly;

  const [bulkModalOpen, setBulkModalOpen] = useState(false);

  const [fetchBillByAppointment] = useLazyGetBillByAppointmentQuery();
  const [fetchBillDetail] = useLazyGetBillDetailQuery();
  const [updatePayment, { isLoading: isUpdatingPayment }] = useUpdateAppointmentPaymentMutation();

  useEffect(() => {
    if (!initialSearch) return;
    setSearch(initialSearch);
    setDebouncedSearch(initialSearch);
    setPage(1);
  }, [initialSearch]);

  useEffect(() => {
    if (!highlightAppointmentId) return;
    setActiveHighlightId(highlightAppointmentId);
    if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current);
    highlightTimerRef.current = setTimeout(() => {
      setActiveHighlightId(null);
      onHighlightConsumed?.();
    }, 8000);
    return () => {
      if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current);
    };
  }, [highlightAppointmentId]); // eslint-disable-line react-hooks/exhaustive-deps -- consume once per highlight id

  const handleSearchChange = (val: string) => {
    setSearch(val);
    if (searchTimerRef.current) {
      clearTimeout(searchTimerRef.current);
    }
    searchTimerRef.current = setTimeout(() => {
      setDebouncedSearch(val);
      setPage(1);
    }, 400);
  };

  const { data, isLoading, isFetching, isError, refetch } = useListAppointmentsQuery(
    {
      salon_id: salonId,
      page,
      limit: PAGE_SIZE,
      search: debouncedSearch || undefined,
      payment_status: paymentStatusFilter || undefined,
      payment_method: paymentMethodFilter || undefined,
      status: 'Completed', // Only show billed/completed appointments in the billing list
      sort_by: sortBy,
      sort_order: sortOrder,
      month: selectedMonth,
      year: selectedYear,
    },
    { skip: !salonId }
  );

  const items = useMemo(() => data?.data?.items ?? [], [data?.data?.items]);
  const displayItems = useMemo(() => collapseAppointmentServiceRows(items), [items]);
  const total = data?.data?.total ?? 0;
  const totalPages = data?.data?.pages ?? 1;
  const startItem = total === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const endItem = Math.min(page * PAGE_SIZE, total);

  useEffect(() => {
    if (!activeHighlightId || items.length === 0) return;
    const el = document.querySelector(`[data-appointment-id="${activeHighlightId}"]`);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, [activeHighlightId, items]);

  const handlePaymentUpdate = async (payload: {
    payment_status: 'PAID' | 'PARTIALLY_PAID';
    paid_amount?: number;
    payment_type?: string;
    payments?: PaymentBreakdownItem[];
    idempotency_key?: string;
  }) => {
    if (!updatingAppointment) return;
    try {
      const response = await updatePayment({
        id: updatingAppointment.id,
        ...payload,
      }).unwrap();
      if (response.success) {
        showToast('success', response.message || 'Payment status updated');
        setUpdatingAppointment(null);
      }
    } catch (err: unknown) {
      showToast('error', getApiErrorMessage(err, 'Failed to update payment status'));
    }
  };

  return (
    <div className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white shadow-soft overflow-hidden">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center gap-3 border-b border-[var(--color-border-soft)] p-3.5 sm:p-5">
        <div className="relative w-full min-w-0 flex-1 sm:min-w-48">
          <Search className="absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--color-text-tertiary)]" />
          <Input
            placeholder="Search client name or phone..."
            value={search}
            onChange={(e) => handleSearchChange(e.target.value)}
            className="!pl-10"
          />
        </div>
        <MonthSelector
          month={selectedMonth}
          year={selectedYear}
          onChange={handleMonthChange}
          idPrefix="appointments-history-month-selector"
        />
        <div className="w-full sm:w-48">
          <Select
            aria-label="Filter by payment status"
            value={paymentStatusFilter}
            onChange={(e) => {
              setPaymentStatusFilter(e.target.value);
              setPage(1);
            }}
            options={[
              { value: '', label: 'All payment statuses' },
              ...paymentStatusOptions,
            ]}
            placeholder="Filter payment status"
          />
        </div>
        <div className="w-full sm:w-48">
          <Select
            aria-label="Filter by payment method"
            value={paymentMethodFilter}
            onChange={(e) => {
              setPaymentMethodFilter(e.target.value);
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
        </div>
        <Button
          type="button"
          variant="outline"
          className="!px-3.5 !py-2 text-xs font-semibold"
          onClick={() => setSortOrder((prev) => (prev === 'desc' ? 'asc' : 'desc'))}
        >
          Date {sortOrder === 'desc' ? '↓' : '↑'}
        </Button>
        {canBulkUpload && (
          <Button
            id="btn-bulk-upload-appointments"
            type="button"
            className="!px-4 !py-2 text-xs font-bold rounded-xl bg-[var(--color-brand-gold)] hover:brightness-105 text-white gap-2 shadow-xs ml-auto flex items-center whitespace-nowrap"
            icon={<UploadCloud className="h-4 w-4 text-white" />}
            onClick={() => setBulkModalOpen(true)}
          >
            Bulk Upload
          </Button>
        )}
        {isFetching && !isLoading && (
          <span className="text-xs text-[var(--color-text-secondary)] font-medium">Refreshing...</span>
        )}
      </div>

      {/* Table */}
      <div className="overflow-x-auto">
        <table className="min-w-full divide-y divide-[var(--color-border-soft)] text-xs">
          <thead className="bg-[var(--color-surface-bg)] text-[var(--color-text-secondary)] text-[11px] uppercase tracking-wider font-semibold border-b border-[var(--color-border-soft)]">
            <tr>
              <th className="px-4 py-3.5 text-left font-semibold">ID</th>
              <th className="px-4 py-3.5 text-left font-semibold">Client</th>
              <th className="px-4 py-3.5 text-left font-semibold">Phone</th>
              <th className="px-4 py-3.5 text-left font-semibold">Services</th>
              <th className="px-4 py-3.5 text-left font-semibold">Products</th>
              <th className="px-4 py-3.5 text-right font-semibold">Quantity</th>
              <th className="px-4 py-3.5 text-left font-semibold">Service By</th>
              <th className="px-4 py-3.5 text-left font-semibold">Sold By</th>
              <th className="px-4 py-3.5 text-left font-semibold">Date & Time</th>
              <th className="px-4 py-3.5 text-left font-semibold">Notes</th>
              <th className="px-4 py-3.5 text-left font-semibold">Payment Status</th>
              <th className="px-4 py-3.5 text-left font-semibold">Payment Method</th>
              <th className="px-4 py-3.5 text-left font-semibold">Payment</th>
              <th className="px-4 py-3.5 text-right font-semibold">Bill</th>
              <th className="px-4 py-3.5 text-right font-semibold">Action</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-100 bg-white">
            {isLoading ? (
              Array.from({ length: 6 }).map((_, i) => <SkeletonRow key={i} />)
            ) : isError ? (
              <tr>
                <td colSpan={15} className="px-3 py-12 text-center text-sm text-red-500">
                  Failed to load billing history. Please try again.
                </td>
              </tr>
            ) : displayItems.length === 0 ? (
              <tr>
                <td colSpan={15} className="px-3 py-16 text-center">
                  <div className="flex flex-col items-center gap-2">
                    <CalendarDays className="h-10 w-10 text-gray-300" />
                    <p className="text-sm font-medium text-gray-500">
                      No billing records found for {MONTH_NAMES[selectedMonth - 1]} {selectedYear}.
                    </p>
                    {(debouncedSearch || paymentStatusFilter || paymentMethodFilter) && (
                      <p className="text-xs text-gray-400">Try adjusting your filters</p>
                    )}
                  </div>
                </td>
              </tr>
            ) : (
              displayItems.map((appt) => {
                const rowKey = appt.row_id || appt.id;
                const isHighlighted = activeHighlightId === appt.id;
                return (
                  <tr
                    key={rowKey}
                    data-appointment-id={appt.id}
                    className={cn(
                      'transition-colors',
                      isHighlighted
                        ? 'bg-amber-50 ring-2 ring-inset ring-[var(--color-brand-gold)]'
                        : 'hover:bg-gray-50'
                    )}
                  >
                    <td className="px-3 py-3 font-mono text-xs text-gray-500">
                      {appt.bill_reference || appt.id.slice(-8).toUpperCase()}
                    </td>
                    <td className="px-3 py-3 font-medium text-gray-900">{appt.customer_name}</td>
                    <td className="px-3 py-3 text-gray-600">{appt.customer_phone || '-'}</td>
                    <td className="px-3 py-3 text-gray-600 max-w-40">
                      <span className="line-clamp-2">
                        {appt.services.map((s) => s.name).join(', ') || '-'}
                      </span>
                    </td>
                    <td className="px-3 py-3 text-gray-600 max-w-40">
                      <span className="line-clamp-2">
                        {appt.products.map((p) => formatProductListLabel(p)).join(', ') || '-'}
                      </span>
                    </td>
                    <td className="px-3 py-3 text-right text-gray-600 tabular-nums">
                      {appt.quantity != null ? appt.quantity : '-'}
                    </td>
                    <td className="px-3 py-3 text-gray-600">
                      <ServiceStaffCell staffText={appt.service_by} tooltipTitle="Service By" />
                    </td>
                    <td className="px-3 py-3 text-gray-600">{appt.sold_by || '-'}</td>
                    <td className="px-3 py-3 text-gray-600 whitespace-nowrap">
                      {(() => {
                        const billTimestamp =
                          appt.billing_created_at ||
                          appt.invoice_created_at ||
                          appt.finalized_at ||
                          appt.start_datetime ||
                          appt.created_at;
                        return (
                          <>
                            <p className="font-medium text-gray-900">{formatDateDMY(billTimestamp)}</p>
                            <p className="text-xs text-gray-500">{formatTime(billTimestamp)}</p>
                          </>
                        );
                      })()}
                    </td>
                    <td className="px-3 py-3 text-gray-600 max-w-[160px] md:max-w-[200px]">
                      {appt.notes ? (
                        <div className="relative group inline-block max-w-full">
                          <span
                            className="block truncate font-normal text-gray-700 cursor-help"
                            title={appt.notes}
                          >
                            {appt.notes}
                          </span>
                          <div className="pointer-events-none absolute bottom-full left-0 z-50 mb-1.5 hidden w-max max-w-xs rounded-xl bg-gray-900 px-3 py-2 text-xs font-normal text-white shadow-xl group-hover:block transition-all duration-150 break-words whitespace-normal">
                            <div className="font-semibold text-amber-300 text-[10px] uppercase tracking-wider mb-0.5">Notes</div>
                            {appt.notes}
                          </div>
                        </div>
                      ) : (
                        <span className="text-gray-400">-</span>
                      )}
                    </td>
                    <td className="px-3 py-3">
                      <span
                        className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${paymentStatusStyles[appt.payment_status] ?? 'bg-gray-100 text-gray-600'}`}
                      >
                        {paymentStatusLabels[appt.payment_status] ?? appt.payment_status}
                      </span>
                    </td>
                    <td className="px-3 py-3 whitespace-nowrap">
                      <PaymentMethodBadge
                        paymentMethod={appt.payment_type}
                        paymentMethods={appt.payment_methods}
                        paymentBreakdown={appt.payment_breakdown}
                        isSplitPayment={appt.is_split_payment}
                        refundedAmount={appt.refunded_amount}
                      />
                    </td>
                    <td className="px-3 py-3 whitespace-nowrap">
                      <div>
                        <p className="font-medium text-gray-900">{formatCurrency(appt.total_price)}</p>
                        {Number(appt.tip_amount || 0) > 0 && (
                          <p className="text-[11px] font-medium text-amber-700">
                            Incl. Tip {formatCurrency(Number(appt.tip_amount || 0))}
                          </p>
                        )}
                        {canUpdatePaymentStatus(appt.payment_status) && (
                          <p className="text-xs text-gray-500">
                            Paid {formatCurrency(appt.paid_amount || 0)}
                          </p>
                        )}
                      </div>
                    </td>
                    <td className="px-3 py-3 text-right">
                      <div className="inline-flex items-center justify-end gap-1">
                        <Button
                          type="button"
                          variant="ghost"
                          className="!px-2 !py-1 text-xs"
                          title={appt.payment_status === 'PENDING' ? 'No invoice yet' : 'View invoice'}
                          disabled={viewingInvoiceId === rowKey}
                          onClick={async () => {
                            if (appt.payment_status === 'PENDING') {
                              showToast('warning', 'No invoice available — payment is still pending.');
                              return;
                            }
                            setViewingInvoiceId(rowKey);
                            try {
                              const listRes = await fetchBillByAppointment({
                                salon_id: salonId,
                                appointment_id: appt.id,
                              }).unwrap();
                              if (!listRes.data) {
                                showToast('warning', 'No invoice found for this appointment.');
                                return;
                              }
                              const detailRes = await fetchBillDetail(listRes.data.id).unwrap();
                              if (detailRes.data) {
                                setViewingInvoiceDetail(detailRes.data);
                              } else {
                                showToast('warning', 'Invoice detail unavailable.');
                              }
                            } catch {
                              showToast('error', 'Failed to fetch invoice. Please try again.');
                            } finally {
                              setViewingInvoiceId(null);
                            }
                          }}
                        >
                          <Eye className="h-4 w-4 text-gray-600" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          className="!px-2 !py-1 text-xs"
                          title={appt.payment_status === 'PENDING' ? 'No bill yet' : 'Download bill'}
                          disabled={downloadingBillId === rowKey}
                          onClick={async () => {
                            if (appt.payment_status === 'PENDING') {
                              showToast('warning', 'No bill available — payment is still pending.');
                              return;
                            }
                            setDownloadingBillId(rowKey);
                            try {
                              const listRes = await fetchBillByAppointment({
                                salon_id: salonId,
                                appointment_id: appt.id,
                              }).unwrap();
                              if (!listRes.data) {
                                showToast('warning', 'No bill found for this appointment.');
                                return;
                              }
                              const detailRes = await fetchBillDetail(listRes.data.id).unwrap();
                              if (detailRes.data) {
                                downloadInvoicePDF(detailRes.data);
                              } else {
                                downloadInvoicePDF(listRes.data);
                              }
                            } catch {
                              showToast('error', 'Failed to fetch bill. Please try again.');
                            } finally {
                              setDownloadingBillId(null);
                            }
                          }}
                        >
                          {downloadingBillId === rowKey ? (
                            <span className="text-xs text-gray-400">…</span>
                          ) : appt.payment_status === 'PENDING' ? (
                            <ReceiptText className="h-4 w-4 text-gray-300" />
                          ) : (
                            <Download className="h-4 w-4 text-[var(--color-brand-gold)]" />
                          )}
                        </Button>
                      </div>
                    </td>
                    <td className="px-3 py-3 text-right">
                      {canEdit ? (
                        <Button
                          type="button"
                          variant="ghost"
                          className="!px-2 !py-1 text-xs text-[var(--color-brand-gold)]"
                          title="Edit billing"
                          onClick={() => setEditingAppointment(appt)}
                        >
                          <Pencil className="h-4 w-4" />
                        </Button>
                      ) : (
                        <span className="text-xs text-gray-300">—</span>
                      )}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {/* Pagination */}
      {
        !isLoading && total > 0 && (
          <div className="flex flex-col gap-3 border-t border-gray-100 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-xs text-gray-500">
              Showing <span className="font-medium">{startItem}–{endItem}</span> of{' '}
              <span className="font-medium">{total}</span> entries
            </p>
            <div className="flex flex-wrap items-center gap-1">
              <Button
                type="button"
                variant="ghost"
                className="!px-2 !py-1"
                onClick={() => setPage((p) => p - 1)}
                disabled={page <= 1 || isFetching}
              >
                <ChevronLeft className="h-4 w-4" />
              </Button>
              {Array.from({ length: Math.min(totalPages, 7) }, (_, i) => {
                const pn =
                  totalPages <= 7
                    ? i + 1
                    : page <= 4
                      ? i + 1
                      : page >= totalPages - 3
                        ? totalPages - 6 + i
                        : page - 3 + i;
                if (pn < 1 || pn > totalPages) return null;
                return (
                  <button
                    key={pn}
                    type="button"
                    onClick={() => setPage(pn)}
                    disabled={isFetching}
                    className={`flex h-7 w-7 items-center justify-center rounded-lg text-xs font-medium transition-colors ${pn === page
                      ? 'bg-[var(--color-brand-gold)] text-white'
                      : 'text-gray-600 hover:bg-gray-100'
                      }`}
                  >
                    {pn}
                  </button>
                );
              })}
              <Button
                type="button"
                variant="ghost"
                className="!px-2 !py-1"
                onClick={() => setPage((p) => p + 1)}
                disabled={page >= totalPages || isFetching}
              >
                <ChevronRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        )
      }

      <PaymentUpdateModal
        open={Boolean(updatingAppointment)}
        appointment={updatingAppointment}
        isLoading={isUpdatingPayment}
        onClose={() => setUpdatingAppointment(null)}
        onSubmit={handlePaymentUpdate}
      />

      <EditAppointmentModal
        open={Boolean(editingAppointment)}
        appointment={editingAppointment}
        salonId={salonId}
        onClose={() => setEditingAppointment(null)}
        onSuccess={() => {
          setEditingAppointment(null);
          refetch();
        }}
      />

      <BulkBillingModal
        open={bulkModalOpen}
        salonId={salonId}
        onClose={() => setBulkModalOpen(false)}
        onSuccess={() => {
          refetch();
        }}
      />
      {viewingInvoiceDetail && (
        <InvoiceDetailModal
          detail={viewingInvoiceDetail}
          onClose={() => setViewingInvoiceDetail(null)}
        />
      )}
    </div >
  );
};

/* ─── Main Appointments Page ─────────────────────────────── */
const Appointments: React.FC = () => {
  const { orgId } = useParams<{ orgId: string }>();
  const location = useLocation();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const storedOrgId = useAppSelector((state) => state.auth.orgId);
  const selectedSalonId = useAppSelector((state) => state.auth.selectedSalonId);
  const role = useAppSelector((state) => state.auth.user?.role);
  const isSuperAdmin = checkSuperAdmin(role);
  const allowMembership = canManageMembership(role);
  const salonId = (orgId ?? (isSuperAdmin ? selectedSalonId : storedOrgId) ?? '').trim();

  useAppointmentNotifications(salonId);

  const appointmentIdParam = (searchParams.get('appointmentId') || '').trim();
  const preselectFromState = (
    location.state as { preselectAppointment?: TodayAppointmentItem } | null
  )?.preselectAppointment;

  const [selectedAppointmentForBilling, setSelectedAppointmentForBilling] = useState<TodayAppointmentItem | null>(null);
  const [activeTab, setActiveTab] = useState<Tab>('entry');
  const [highlightAppointmentId, setHighlightAppointmentId] = useState<string | null>(null);
  const [listSearchSeed, setListSearchSeed] = useState('');

  const openAppointmentInList = (item: AppointmentListItem) => {
    setListSearchSeed(item.customer_phone || item.customer_name || '');
    setHighlightAppointmentId(item.id);
    setActiveTab('list');
  };

  const defaultStart = useMemo(() => {
    const date = new Date();
    date.setMinutes(date.getMinutes() + 5);
    return toDateTimeInputValue(date);
  }, []);

  const [clientSearch, setClientSearch] = useState('');
  const [clientSearchResults, setClientSearchResults] = useState<AppointmentClient[]>([]);
  const [hasClientSearched, setHasClientSearched] = useState(false);
  const [selectedClient, setSelectedClient] = useState<AppointmentClient | null>(null);
  const [quickAddOpen, setQuickAddOpen] = useState(false);
  const [clientForm, setClientForm] = useState({
    name: '',
    phone: '',
    email: '',
    gender: '',
    dob: '',
    anniversary_date: '',
    is_member: false,
  });
  const [clientPhoneError, setClientPhoneError] = useState('');
  const [serviceRows, setServiceRows] = useState<ServiceRow[]>([createRow()]);
  const [productRows, setProductRows] = useState<ProductRow[]>([]);
  const [tipRows, setTipRows] = useState<TipRow[]>([]);
  const [invalidServiceRowIds, setInvalidServiceRowIds] = useState<string[]>([]);
  const [invalidProductRowIds, setInvalidProductRowIds] = useState<string[]>([]);
  const [invalidTipRowIds, setInvalidTipRowIds] = useState<string[]>([]);
  const [paymentMethod, setPaymentMethod] = useState('');
  const [paymentStatus, setPaymentStatus] = useState('');
  const [paidAmount, setPaidAmount] = useState('');
  const [splitAmounts, setSplitAmounts] = useState<SplitAmountsState>(EMPTY_SPLIT_AMOUNTS);
  const [startDateTime, setStartDateTime] = useState(defaultStart);
  const [notes, setNotes] = useState('');
  const [showOosConfirmModal, setShowOosConfirmModal] = useState(false);
  const [oosProductsToConfirm, setOosProductsToConfirm] = useState<string[]>([]);
  const [pendingSubmitData, setPendingSubmitData] = useState<CreateFrontDeskAppointmentRequest | null>(null);
  const [sendWhatsApp, setSendWhatsApp] = useState<boolean>(false);
  const [sendBillPdf, setSendBillPdf] = useState<boolean>(false);

  const [showDropdown, setShowDropdown] = useState(false);
  const [highlightedIndex, setHighlightedIndex] = useState(-1);
  const [isFullSearch, setIsFullSearch] = useState(false);
  const dropdownRef = useRef<HTMLDivElement>(null);
  const skipClientSearchValueRef = useRef<string | null>(null);
  const hydratedAppointmentIdRef = useRef<string | null>(null);
  const inFlightDetailIdRef = useRef<string | null>(null);
  const completedDetailIdRef = useRef<string | null>(null);
  const lastAddSameStaffTimeRefMain = useRef<number>(0);
  const submitIdempotencyKeyRef = useRef<string | null>(null);
  const submitPayloadHashRef = useRef<string | null>(null);

  const { canRender: canFetchAppointmentsToday } = useFeatureLockAccess('appointments');
  const { data: todayRegisterData } = useGetRegisterTodayAppointmentsQuery(
    { salon_id: salonId, date: getTodayIstDateStr() },
    { skip: !salonId || !canFetchAppointmentsToday }
  );
  const activeTodayAppointments = useMemo(() => {
    const rawItems = todayRegisterData?.data?.items || [];
    return rawItems.filter((item) => isBillableAppointmentStatus(item.status));
  }, [todayRegisterData]);

  const { data: servicesData, isLoading: isLoadingSalonServices } = useGetAppointmentSalonServicesQuery(
    { salon_id: salonId },
    { skip: !salonId }
  );
  const { data: productsData, isLoading: isLoadingSalonProducts } = useGetAppointmentSalonProductsQuery(
    { salon_id: salonId },
    { skip: !salonId }
  );
  const { data: staffData } = useGetAppointmentStaffQuery(undefined, { skip: !salonId });
  const { data: historyData, isFetching: isHistoryLoading } = useGetAppointmentClientHistoryQuery(
    { id: selectedClient?.id ?? '', salon_id: salonId || undefined },
    { skip: !selectedClient }
  );
  const [fetchAppointmentDetail, { isFetching: isLoadingAppointmentDetail }] =
    useLazyGetAppointmentDetailQuery();
  const [searchClients, { isFetching: isSearchingClients }] =
    useLazySearchAppointmentClientsQuery();
  const [checkClientPhone] = useLazyCheckAppointmentClientPhoneQuery();
  const [triggerGenerateId, { isLoading: isGeneratingId }] = useLazyGenerateAppointmentClientIdQuery();
  const [createClient, { isLoading: isCreatingClient }] = useCreateAppointmentClientMutation();
  const [createAppointment, { isLoading: isSubmitting }] = useCreateFrontDeskAppointmentMutation();

  const services = useMemo(() => servicesData?.data ?? [], [servicesData]);
  const products = useMemo(() => productsData?.data ?? [], [productsData]);
  const staff = useMemo(() => staffData?.data ?? [], [staffData]);
  const history = historyData?.data ?? [];

  const clearAppointmentQueryAndState = useCallback(() => {
    if (searchParams.has('appointmentId')) {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.delete('appointmentId');
          return next;
        },
        { replace: true }
      );
    }
    if (preselectFromState) {
      const nextParams = new URLSearchParams(searchParams);
      nextParams.delete('appointmentId');
      const nextSearch = nextParams.toString();
      navigate(
        {
          pathname: location.pathname,
          search: nextSearch ? `?${nextSearch}` : '',
        },
        { replace: true, state: {} }
      );
    }
  }, [location.pathname, navigate, preselectFromState, searchParams, setSearchParams]);

  const applyAppointmentToBillingForm = useCallback(
    (
      appt: TodayAppointmentItem | AppointmentListItem,
      options: { showNotification?: boolean; syncUrl?: boolean } = {}
    ) => {
      if (!isBillableAppointmentStatus(appt.status)) {
        const isCancelled = (appt.status || '').trim().toUpperCase() === 'CANCELLED';
        showToast(
          isCancelled ? 'warning' : 'info',
          isCancelled
            ? 'Cancelled appointments cannot be billed.'
            : 'This appointment has already been billed.'
        );
        return false;
      }

      const targetDate =
        getAppointmentTargetDate({
          appointment_date: appt.appointment_date || undefined,
          appointment_time: appt.appointment_time || undefined,
          start_datetime: appt.start_datetime,
        }) || (appt.start_datetime ? new Date(appt.start_datetime) : null);

      const appointmentDateStr =
        appt.appointment_date ||
        (targetDate && !isNaN(targetDate.getTime()) ? toDateTimeInputValue(targetDate).slice(0, 10) : '');
      const appointmentTimeStr =
        appt.appointment_time ||
        (targetDate && !isNaN(targetDate.getTime()) ? toDateTimeInputValue(targetDate).slice(11, 16) : '');

      const normalizedAppt: TodayAppointmentItem = {
        id: appt.id,
        salon_id: appt.salon_id,
        customer_id: appt.customer_id,
        customer_name: appt.customer_name || 'Client',
        customer_phone: appt.customer_phone || '',
        customer_is_member: Boolean(appt.customer_is_member),
        customer_email: appt.customer_email ?? null,
        customer_gender: appt.customer_gender ?? null,
        staff_id: appt.staff_id ?? null,
        staff_user_id: appt.staff_user_id ?? null,
        staff_name: appt.staff_name ?? null,
        appointment_date: appointmentDateStr,
        appointment_time: appointmentTimeStr,
        type: 'type' in appt && appt.type ? appt.type : 'Appointment',
        status: appt.status,
        start_datetime: appt.start_datetime,
        notes: appt.notes || '',
        total_price: appt.total_price,
        booking_source: appt.booking_source,
        payment_type: appt.payment_type ?? null,
        payment_status: appt.payment_status,
        paid_amount: appt.paid_amount,
        services: appt.services ?? [],
        products: appt.products ?? [],
      };

      setActiveTab('entry');
      setSelectedAppointmentForBilling(normalizedAppt);

      if (appt.customer_id) {
        const clientObj: AppointmentClient = {
          id: appt.customer_id,
          name: appt.customer_name || 'Client',
          phone: appt.customer_phone || '',
          email: appt.customer_email ?? null,
          gender: appt.customer_gender ?? null,
          is_member: Boolean(appt.customer_is_member),
        };
        const displayName = formatClientDisplay(clientObj);
        skipClientSearchValueRef.current = displayName;
        setSelectedClient(clientObj);
        setClientSearch(displayName);
      } else {
        skipClientSearchValueRef.current = '';
        setSelectedClient(null);
        setClientSearch('');
      }

      setClientSearchResults([]);
      setHasClientSearched(false);
      setIsFullSearch(false);
      setShowDropdown(false);
      setQuickAddOpen(false);
      setInvalidServiceRowIds([]);
      setInvalidProductRowIds([]);

      if (targetDate && !isNaN(targetDate.getTime())) {
        setStartDateTime(toDateTimeInputValue(targetDate));
      }

      setNotes(appt.notes || '');
      setPaidAmount('');
      setPaymentMethod(appt.payment_type || '');
      setSplitAmounts(
        appt.payment_type === 'SPLIT'
          ? splitAmountsFromBreakdown(undefined, appt.payment_type, appt.paid_amount)
          : EMPTY_SPLIT_AMOUNTS
      );
      setPaymentStatus('');

      const defaultApptStaffId = findMatchingStaffId(
        staff,
        appt.staff_user_id,
        appt.staff_id,
        appt.staff_name
      );

      const apptServices = appt.services ?? [];
      const mappedServices: ServiceRow[] = apptServices.map((svc) => {
        const matchedService = findMatchingSalonService(services, svc);
        const resolvedStaffId = findMatchingStaffId(
          staff,
          svc.staff_user_id ?? appt.staff_user_id,
          svc.staff_id ?? appt.staff_id,
          svc.staff_name ?? appt.staff_name
        );
        return {
          id: crypto.randomUUID(),
          salon_service_id: matchedService?.salon_service_id || svc.salon_service_id || '',
          service_id: matchedService?.service_id || svc.service_id || '',
          staff_id: resolvedStaffId,
          price: resolvePrefilledServicePrice(svc, matchedService, Boolean(appt.customer_is_member)),
          _prefillServiceName: svc.name,
          _prefillPricingType: svc.pricing_type ?? null,
          _prefillStaffUserId: svc.staff_user_id || appt.staff_user_id || undefined,
          _prefillStaffName: svc.staff_name || appt.staff_name || undefined,
        };
      });

      const apptProducts = appt.products ?? [];
      const mappedProducts: ProductRow[] = apptProducts.map((prod) => {
        const matchedProduct = findMatchingSalonProduct(products, prod);
        const resolvedStaffId = findMatchingStaffId(
          staff,
          prod.staff_user_id ?? appt.staff_user_id,
          prod.staff_id ?? appt.staff_id,
          prod.staff_name ?? appt.staff_name
        );
        return {
          id: crypto.randomUUID(),
          salon_product_id: matchedProduct?.salon_product_id || prod.salon_product_id || '',
          product_id: matchedProduct?.product_id || prod.product_id || '',
          staff_id: resolvedStaffId,
          price:
            prod.price !== undefined && prod.price !== null && Number.isFinite(Number(prod.price))
              ? String(prod.price)
              : matchedProduct
                ? String(matchedProduct.price)
                : '',
          quantity: String(Math.max(1, Number(prod.quantity || 1))),
          _prefillProductName: prod.name,
          _prefillStaffUserId: prod.staff_user_id || appt.staff_user_id || undefined,
          _prefillStaffName: prod.staff_name || appt.staff_name || undefined,
        };
      });

      if (mappedServices.length > 0) {
        setServiceRows(mappedServices);
      } else if (mappedProducts.length > 0) {
        setServiceRows([]);
      } else {
        setServiceRows([
          {
            ...createRow(defaultApptStaffId),
            _prefillStaffUserId: appt.staff_user_id || undefined,
            _prefillStaffName: appt.staff_name || undefined,
          },
        ]);
      }
      setProductRows(mappedProducts);
      const apptTips = ('tips' in appt && Array.isArray(appt.tips) ? appt.tips : []) as Array<{
        tip_id?: string | null;
        staff_id?: string;
        staff_name?: string;
        amount?: number;
      }>;
      setTipRows(
        apptTips.map((tip) => ({
          id: crypto.randomUUID(),
          tip_id: tip.tip_id || undefined,
          staff_id: findMatchingStaffId(staff, undefined, tip.staff_id, tip.staff_name),
          amount: tip.amount != null ? String(tip.amount) : '',
          _prefillStaffName: tip.staff_name || undefined,
        }))
      );
      setInvalidTipRowIds([]);

      if (options.syncUrl) {
        setSearchParams(
          (prev) => {
            const next = new URLSearchParams(prev);
            next.set('appointmentId', appt.id);
            return next;
          },
          { replace: true }
        );
      }

      if (options.showNotification) {
        const timeLabel = formatTimeTo12Hour(appointmentTimeStr, appt.start_datetime);
        showToast('info', `Loaded appointment for ${normalizedAppt.customer_name} (${timeLabel})`);
        const formEl = document.getElementById('billing-form-section');
        if (formEl) {
          formEl.scrollIntoView({ behavior: 'smooth' });
        }
      }

      return true;
    },
    [products, services, setSearchParams, staff]
  );

  const handleClearAppointmentSelection = useCallback(() => {
    skipClientSearchValueRef.current = '';
    hydratedAppointmentIdRef.current = null;
    inFlightDetailIdRef.current = null;
    completedDetailIdRef.current = null;
    submitIdempotencyKeyRef.current = null;
    submitPayloadHashRef.current = null;
    setSelectedAppointmentForBilling(null);
    setSelectedClient(null);
    setClientSearch('');
    setClientSearchResults([]);
    setHasClientSearched(false);
    setIsFullSearch(false);
    setShowDropdown(false);
    setServiceRows([createRow()]);
    setProductRows([]);
    setTipRows([]);
    setPaidAmount('');
    setPaymentMethod('');
    setSplitAmounts(EMPTY_SPLIT_AMOUNTS);
    setPaymentStatus('');
    setStartDateTime(defaultStart);
    setNotes('');
    setInvalidServiceRowIds([]);
    setInvalidProductRowIds([]);
    setInvalidTipRowIds([]);
    clearAppointmentQueryAndState();
  }, [clearAppointmentQueryAndState, defaultStart]);

  const handleSelectAppointmentForBilling = useCallback(
    (appt: TodayAppointmentItem) => {
      hydratedAppointmentIdRef.current = appt.id;
      completedDetailIdRef.current = null;
      const applied = applyAppointmentToBillingForm(appt, {
        showNotification: true,
        syncUrl: true,
      });
      if (!applied) {
        hydratedAppointmentIdRef.current = null;
        clearAppointmentQueryAndState();
      }
    },
    [applyAppointmentToBillingForm, clearAppointmentQueryAndState]
  );

  useEffect(() => {
    const targetId = appointmentIdParam || preselectFromState?.id || '';
    if (!targetId || !salonId) return;

    let cancelled = false;

    if (
      preselectFromState &&
      preselectFromState.id === targetId &&
      hydratedAppointmentIdRef.current !== targetId
    ) {
      const applied = applyAppointmentToBillingForm(preselectFromState, { showNotification: true });
      if (applied) {
        hydratedAppointmentIdRef.current = targetId;
      } else {
        clearAppointmentQueryAndState();
        return;
      }
    }

    if (completedDetailIdRef.current !== targetId && inFlightDetailIdRef.current !== targetId) {
      inFlightDetailIdRef.current = targetId;
      fetchAppointmentDetail(targetId)
        .unwrap()
        .then((res) => {
          if (cancelled) return;
          inFlightDetailIdRef.current = null;
          const detail = res?.data;
          if (!detail) return;
          completedDetailIdRef.current = targetId;
          const alreadyHydrated = hydratedAppointmentIdRef.current === targetId;
          const applied = applyAppointmentToBillingForm(detail, {
            showNotification: !alreadyHydrated,
          });
          if (!applied) {
            hydratedAppointmentIdRef.current = null;
            handleClearAppointmentSelection();
            return;
          }
          hydratedAppointmentIdRef.current = targetId;
        })
        .catch(() => {
          if (cancelled) return;
          inFlightDetailIdRef.current = null;
          if (hydratedAppointmentIdRef.current !== targetId) {
            showToast('error', 'Failed to load selected appointment details.');
            clearAppointmentQueryAndState();
          }
        });
    }

    return () => {
      cancelled = true;
      if (inFlightDetailIdRef.current === targetId && completedDetailIdRef.current !== targetId) {
        inFlightDetailIdRef.current = null;
      }
    };
  }, [
    appointmentIdParam,
    applyAppointmentToBillingForm,
    clearAppointmentQueryAndState,
    fetchAppointmentDetail,
    handleClearAppointmentSelection,
    preselectFromState,
    salonId,
  ]);

  // Reconcile prefilled service rows once salon services catalog finishes loading
  useEffect(() => {
    if (services.length === 0) return;
    setServiceRows((prev) => {
      let changed = false;
      const next = prev.map((row) => {
        if (row.salon_service_id || (!row.service_id && !row._prefillServiceName)) {
          return row;
        }
        const matched = findMatchingSalonService(services, {
          salon_service_id: row.salon_service_id,
          service_id: row.service_id,
          name: row._prefillServiceName || '',
        });
        if (!matched) return row;
        changed = true;
        const resolvedPrice =
          row.price !== ''
            ? resolvePrefilledServicePrice(
              {
                price: Number(row.price),
                pricing_type: row._prefillPricingType,
              },
              matched,
              selectedClient?.is_member
            )
            : resolveServicePriceForClient(matched, selectedClient?.is_member);
        return {
          ...row,
          salon_service_id: matched.salon_service_id,
          service_id: matched.service_id ?? row.service_id,
          price: resolvedPrice,
        };
      });
      return changed ? next : prev;
    });
  }, [services, selectedClient?.is_member]);

  // Reconcile prefilled product rows once salon products catalog finishes loading
  useEffect(() => {
    if (products.length === 0) return;
    setProductRows((prev) => {
      let changed = false;
      const next = prev.map((row) => {
        if (row.salon_product_id || (!row.product_id && !row._prefillProductName)) {
          return row;
        }
        const matched = findMatchingSalonProduct(products, {
          salon_product_id: row.salon_product_id,
          product_id: row.product_id,
          name: row._prefillProductName || '',
        });
        if (!matched) return row;
        changed = true;
        return {
          ...row,
          salon_product_id: matched.salon_product_id,
          product_id: matched.product_id ?? row.product_id,
          price: row.price !== '' ? row.price : String(matched.price),
        };
      });
      return changed ? next : prev;
    });
  }, [products]);

  // Reconcile prefilled staff selections once staff list finishes loading
  useEffect(() => {
    if (staff.length === 0) return;
    setServiceRows((prev) => {
      let changed = false;
      const next = prev.map((row) => {
        const isValidStaff = row.staff_id && staff.some((m) => m.id === row.staff_id);
        if (isValidStaff) return row;
        if (!row._prefillStaffUserId && !row._prefillStaffName && !row.staff_id) return row;
        const matchedId = findMatchingStaffId(
          staff,
          row._prefillStaffUserId,
          row.staff_id,
          row._prefillStaffName
        );
        if (!matchedId || !staff.some((m) => m.id === matchedId) || matchedId === row.staff_id) {
          return row;
        }
        changed = true;
        return { ...row, staff_id: matchedId };
      });
      return changed ? next : prev;
    });

    setProductRows((prev) => {
      let changed = false;
      const next = prev.map((row) => {
        const isValidStaff = row.staff_id && staff.some((m) => m.id === row.staff_id);
        if (isValidStaff) return row;
        if (!row._prefillStaffUserId && !row._prefillStaffName && !row.staff_id) return row;
        const matchedId = findMatchingStaffId(
          staff,
          row._prefillStaffUserId,
          row.staff_id,
          row._prefillStaffName
        );
        if (!matchedId || !staff.some((m) => m.id === matchedId) || matchedId === row.staff_id) {
          return row;
        }
        changed = true;
        return { ...row, staff_id: matchedId };
      });
      return changed ? next : prev;
    });

    setTipRows((prev) => {
      let changed = false;
      const next = prev.map((row) => {
        const isValidStaff = row.staff_id && staff.some((m) => m.id === row.staff_id);
        if (isValidStaff) return row;
        if (!row._prefillStaffUserId && !row._prefillStaffName && !row.staff_id) return row;
        const matchedId = findMatchingStaffId(
          staff,
          row._prefillStaffUserId,
          row.staff_id,
          row._prefillStaffName
        );
        if (!matchedId || !staff.some((m) => m.id === matchedId) || matchedId === row.staff_id) {
          return row;
        }
        changed = true;
        return { ...row, staff_id: matchedId };
      });
      return changed ? next : prev;
    });
  }, [staff]);

  const handleGenerateClientFormId = async () => {
    try {
      const res = await triggerGenerateId().unwrap();
      if (res.data?.client_id) {
        setClientPhoneError('');
        setClientForm((prev) => ({ ...prev, phone: res.data.client_id }));
        return;
      }
    } catch {
      // fallback
    }
    const fallbackId = generateLocalClientId();
    setClientPhoneError('');
    setClientForm((prev) => ({ ...prev, phone: fallbackId }));
  };

  const debouncedClientSearch = useDebouncedSearch(clientSearch, 250);

  useEffect(() => {
    if (
      skipClientSearchValueRef.current !== null &&
      debouncedClientSearch === skipClientSearchValueRef.current
    ) {
      skipClientSearchValueRef.current = null;
      return;
    }

    const term = debouncedClientSearch.trim();
    if (!term) {
      setClientSearchResults([]);
      setHasClientSearched(false);
      setIsFullSearch(false);
      if (!clientSearch.trim() && skipClientSearchValueRef.current === null) {
        setSelectedClient(null);
      }
      setShowDropdown(false);
      return;
    }

    if (selectedClient && term === formatClientDisplay(selectedClient)) {
      return;
    }

    const fetchSuggestions = async () => {
      try {
        const response = await searchClients({ search: term }).unwrap();
        setClientSearchResults(response.data ?? []);
        setHasClientSearched(true);
        setShowDropdown(true);
        setHighlightedIndex(-1);
      } catch {
        setClientSearchResults([]);
        setHasClientSearched(true);
      }
    };

    void fetchSuggestions();
  }, [clientSearch, debouncedClientSearch, searchClients, selectedClient]);

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
        setShowDropdown(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
    };
  }, []);

  const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (!showDropdown) return;

    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setHighlightedIndex((prevIndex) =>
        prevIndex < clientSearchResults.length - 1 ? prevIndex + 1 : 0
      );
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setHighlightedIndex((prevIndex) =>
        prevIndex > 0 ? prevIndex - 1 : clientSearchResults.length - 1
      );
    } else if (event.key === 'Enter') {
      event.preventDefault();
      if (highlightedIndex >= 0 && highlightedIndex < clientSearchResults.length) {
        applyClientSelection(clientSearchResults[highlightedIndex]);
      } else if (clientSearch.trim()) {
        void handleClientSearch(event);
      }
    } else if (event.key === 'Escape') {
      setShowDropdown(false);
    }
  };

  const serviceOptions = services.map((service) => ({
    value: service.salon_service_id,
    label: service.service_name,
  }));
  const productOptions = products.map((product: AppointmentProductOption) => {
    const stockQty = product.stock_quantity;
    const isOos = stockQty !== undefined && stockQty <= 0;
    return {
      value: product.salon_product_id,
      label: isOos
        ? `${product.product_name} (${stockQty !== undefined && stockQty < 0 ? `Stock: ${stockQty}` : 'Out of Stock'})`
        : product.product_name,
    };
  });
  const staffOptions = staff.map((member) => ({ value: member.id, label: member.name }));

  const summaryBreakdown = useMemo(() => {
    let servicesSubtotal = 0;
    let productsSubtotal = 0;
    let originalSubtotal = 0;
    let membershipDiscount = 0;

    serviceRows.forEach((row) => {
      const item = services.find((service) => service.salon_service_id === row.salon_service_id);
      if (!item) {
        if (row.price !== '' && Number.isFinite(Number(row.price))) {
          const val = Number(row.price);
          originalSubtotal += val;
          servicesSubtotal += val;
        }
        return;
      }
      const appliedPrice = Number(row.price !== '' ? row.price : (selectedClient?.is_member && item.member_price !== null && item.member_price !== undefined ? item.member_price : item.price));
      const normalPrice = item.price;
      const hasMemberDiscount = Boolean(
        selectedClient?.is_member &&
        item.member_price !== null &&
        item.member_price !== undefined &&
        item.price > item.member_price &&
        appliedPrice === item.member_price
      );
      if (hasMemberDiscount) {
        originalSubtotal += normalPrice;
        membershipDiscount += (normalPrice - item.member_price!);
        servicesSubtotal += appliedPrice;
      } else {
        originalSubtotal += appliedPrice;
        servicesSubtotal += appliedPrice;
      }
    });

    productRows.forEach((row) => {
      const item = products.find((product) => product.salon_product_id === row.salon_product_id);
      if (!item) {
        if (row.price !== '' && Number.isFinite(Number(row.price))) {
          const qty = Math.max(1, Number(row.quantity || 1));
          const val = productLineTotal(row.price, qty);
          originalSubtotal += val;
          productsSubtotal += val;
        }
        return;
      }
      const qty = Math.max(1, Number(row.quantity || 1));
      const lineTotal = productLineTotal(row.price || item.price, qty);
      originalSubtotal += lineTotal;
      productsSubtotal += lineTotal;
    });

    const tipsTotal = tipRows.reduce((sum, row) => {
      const amt = Number(row.amount || 0);
      return amt > 0 && Number.isFinite(amt) ? sum + amt : sum;
    }, 0);

    const netTotal = Math.max(0, originalSubtotal - membershipDiscount) + tipsTotal;
    return {
      servicesSubtotal,
      productsSubtotal,
      tipsTotal,
      originalSubtotal,
      membershipDiscount,
      netTotal,
    };
  }, [serviceRows, productRows, tipRows, services, products, selectedClient]);

  const calculatedTotal = summaryBreakdown.netTotal;

  const isFormValid = useMemo(() => {
    if (!salonId || !selectedClient) return false;

    const serviceRowsToSubmit = serviceRows.filter((row) => !isServiceRowBlank(row));
    const invalidServiceCount = serviceRowsToSubmit.filter((row) => !isServiceRowComplete(row)).length;

    const productRowsToSubmit = productRows.filter((row) => !isProductRowBlank(row));
    const invalidProductCount = productRowsToSubmit.filter((row) => !isProductRowComplete(row)).length;

    const tipRowsToSubmit = tipRows.filter((row) => !isTipRowBlank(row));
    const invalidTipCount = tipRowsToSubmit.filter((row) => !isTipRowComplete(row)).length;

    if (invalidServiceCount > 0 || invalidProductCount > 0 || invalidTipCount > 0) return false;
    if (serviceRowsToSubmit.length === 0 && productRowsToSubmit.length === 0) return false;

    if (!paymentMethod || !paymentStatus) return false;

    const finalTotal = calculatedTotal;
    if (paymentMethod === 'SPLIT') {
      if (paymentStatus !== 'PENDING') {
        const splitCheck = validateSplitPaymentAllocation(splitAmounts, finalTotal, paymentStatus);
        if (!splitCheck.valid) return false;
      }
      if (paymentStatus === 'PARTIALLY_PAID') {
        const splitCheck = validateSplitPaymentAllocation(splitAmounts, finalTotal, paymentStatus);
        if (splitCheck.allocatedTotal <= 0 || splitCheck.allocatedTotal >= finalTotal) return false;
      }
      return true;
    }

    if (paymentStatus === 'PARTIALLY_PAID') {
      const pa = Number(paidAmount);
      if (!paidAmount || pa <= 0 || pa >= finalTotal) return false;
    }

    return true;
  }, [
    salonId,
    selectedClient,
    serviceRows,
    productRows,
    tipRows,
    paymentMethod,
    paymentStatus,
    paidAmount,
    splitAmounts,
    calculatedTotal,
  ]);

  if (isSuperAdmin && !salonId) {
    return (
      <div className="min-h-screen bg-gray-50 p-4 md:p-6 xl:p-8">
        <div className="rounded-2xl border border-amber-200 bg-amber-50 p-5 text-sm text-amber-800">
          Select a salon from the header to manage appointments.
        </div>
      </div>
    );
  }

  const prefillQuickAddFromSearch = (term: string) => {
    const digits = term.replace(/\D/g, '');
    const looksLikePhone = digits.length >= 6 && /^[\d\s+\-()]+$/.test(term);
    setClientForm((prev) => ({
      ...prev,
      name: looksLikePhone ? prev.name : term,
      phone: looksLikePhone ? term.trim() : prev.phone,
    }));
    setClientPhoneError('');
    setQuickAddOpen(true);
  };

  const handleClientSearch = async (event: React.FormEvent) => {
    event.preventDefault();
    const term = clientSearch.trim();
    if (term.length < 2) {
      showToast('warning', 'Enter at least 2 characters to search clients');
      return;
    }
    try {
      const response = await searchClients({ search: term }).unwrap();
      const matches = response.data ?? [];
      setClientSearchResults(matches);
      setHasClientSearched(true);
      setIsFullSearch(true);
      setShowDropdown(false);
      if (matches.length === 0) {
        prefillQuickAddFromSearch(term);
      } else {
        setQuickAddOpen(false);
      }
    } catch {
      setClientSearchResults([]);
      setHasClientSearched(true);
      setIsFullSearch(true);
      setShowDropdown(false);
      showToast('error', 'Failed to search clients');
    }
  };

  const handleClientPhoneBlur = async () => {
    const phone = clientForm.phone.trim();
    if (phone.length < 6) {
      setClientPhoneError('');
      return;
    }
    try {
      const result = await checkClientPhone({ phone }).unwrap();
      if (result.data?.exists && result.data.message) {
        setClientPhoneError(result.data.message);
      } else {
        setClientPhoneError('');
      }
    } catch {
      // Backend create remains the source of truth; ignore pre-check failures.
      setClientPhoneError('');
    }
  };

  const handleCreateClient = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!clientForm.name.trim() || !clientForm.phone.trim()) {
      showToast('warning', 'Name and phone number are required');
      return;
    }
    if (!clientForm.gender) {
      showToast('warning', 'Gender is required');
      return;
    }
    try {
      const phoneCheck = await checkClientPhone({ phone: clientForm.phone.trim() }).unwrap();
      if (phoneCheck.data?.exists && phoneCheck.data.message) {
        setClientPhoneError(phoneCheck.data.message);
        showToast('error', phoneCheck.data.message);
        return;
      }
      if (phoneCheck.data?.valid === false && phoneCheck.data?.message) {
        setClientPhoneError(phoneCheck.data.message);
        showToast('error', phoneCheck.data.message);
        return;
      }
      const response = await createClient({
        name: clientForm.name.trim(),
        phone: clientForm.phone.trim(),
        email: clientForm.email.trim() || undefined,
        gender: clientForm.gender,
        dob: clientForm.is_member ? (clientForm.dob || undefined) : undefined,
        anniversary_date: clientForm.is_member ? (clientForm.anniversary_date || undefined) : undefined,
        ...(allowMembership ? { is_member: Boolean(clientForm.is_member) } : {}),
      }).unwrap();
      if (response.data) {
        const displayName = response.data.name || response.data.phone || '';
        skipClientSearchValueRef.current = displayName;
        setSelectedClient(response.data);
        setClientForm({ name: '', phone: '', email: '', gender: '', dob: '', anniversary_date: '', is_member: false });
        setClientPhoneError('');
        setQuickAddOpen(false);
        setClientSearchResults([response.data]);
        setHasClientSearched(true);
        setClientSearch(displayName);
        showToast('success', 'Client added');
      }
    } catch (err: unknown) {
      const message = getApiErrorMessage(err, 'Failed to add client');
      setClientPhoneError(message);
      showToast('error', message);
    }
  };

  const applyClientSelection = (client: AppointmentClient) => {
    const displayName = formatClientDisplay(client);
    skipClientSearchValueRef.current = displayName;
    setSelectedClient(client);
    setClientSearch(displayName);
    setShowDropdown(false);
    setClientSearchResults([]);
    setHasClientSearched(false);
    setServiceRows((rows) =>
      rows.map((row) => {
        if (!row.salon_service_id) return row;
        const selectedService = services.find(
          (service) => service.salon_service_id === row.salon_service_id
        );
        return {
          ...row,
          price: resolveServicePriceForClient(selectedService, client.is_member),
        };
      })
    );
  };

  const updateServiceRow = (rowId: string, field: keyof ServiceRow, value: string) => {
    setInvalidServiceRowIds((ids) => ids.filter((id) => id !== rowId));
    setServiceRows((rows) =>
      rows.map((row) => {
        if (row.id !== rowId) return row;
        if (field === 'salon_service_id') {
          const selectedService = services.find((service) => service.salon_service_id === value);
          const price = resolveServicePriceForClient(selectedService, selectedClient?.is_member);
          return {
            ...row,
            salon_service_id: value,
            service_id: selectedService?.service_id ?? '',
            price,
          };
        }
        return { ...row, [field]: value };
      })
    );
  };
  const updateProductRow = (rowId: string, field: keyof ProductRow, value: string) => {
    setInvalidProductRowIds((ids) => ids.filter((id) => id !== rowId));
    setProductRows((rows) =>
      rows.map((row) => {
        if (row.id !== rowId) return row;
        if (field === 'salon_product_id') {
          const selectedProduct = products.find((product) => product.salon_product_id === value);
          const price = selectedProduct ? String(selectedProduct.price) : row.price;
          return {
            ...row,
            salon_product_id: value,
            product_id: selectedProduct?.product_id ?? '',
            price,
          };
        }
        return { ...row, [field]: value };
      })
    );
  };

  const handleAddSameStaffServiceMain = (currentRow: ServiceRow) => {
    const now = Date.now();
    if (now - lastAddSameStaffTimeRefMain.current < 300) return;
    lastAddSameStaffTimeRefMain.current = now;

    const staffToCarry = currentRow.staff_id || '';
    const newRow = createRow(staffToCarry);

    setServiceRows((rows) => {
      const index = rows.findIndex((r) => r.id === currentRow.id);
      if (index !== -1) {
        const updated = [...rows];
        updated.splice(index + 1, 0, newRow);
        return updated;
      }
      return [...rows, newRow];
    });
  };

  const removeServiceRow = (rowId: string) => {
    setServiceRows((rows) => rows.filter((row) => row.id !== rowId));
    setInvalidServiceRowIds((ids) => ids.filter((id) => id !== rowId));
  };
  const removeProductRow = (rowId: string) => {
    setProductRows((rows) => rows.filter((row) => row.id !== rowId));
    setInvalidProductRowIds((ids) => ids.filter((id) => id !== rowId));
  };

  const updateTipRow = (rowId: string, field: keyof TipRow, value: string) => {
    setInvalidTipRowIds((ids) => ids.filter((id) => id !== rowId));
    setTipRows((rows) =>
      rows.map((row) => (row.id === rowId ? { ...row, [field]: value } : row))
    );
  };

  const removeTipRow = (rowId: string) => {
    setTipRows((rows) => rows.filter((row) => row.id !== rowId));
    setInvalidTipRowIds((ids) => ids.filter((id) => id !== rowId));
  };

  const effectiveTotal = calculatedTotal;
  const remainingAmount =
    paymentStatus === 'PARTIALLY_PAID' && paidAmount
      ? Math.max(0, effectiveTotal - Number(paidAmount))
      : 0;

  const resetEntryForm = () => {
    skipClientSearchValueRef.current = '';
    hydratedAppointmentIdRef.current = null;
    inFlightDetailIdRef.current = null;
    completedDetailIdRef.current = null;
    submitIdempotencyKeyRef.current = null;
    submitPayloadHashRef.current = null;
    setSelectedClient(null);
    setSelectedAppointmentForBilling(null);
    setServiceRows([createRow()]);
    setProductRows([]);
    setTipRows([]);
    setPaidAmount('');
    setPaymentStatus('');
    setPaymentMethod('');
    setSplitAmounts(EMPTY_SPLIT_AMOUNTS);
    setStartDateTime(defaultStart);
    setNotes('');
    setSendWhatsApp(false);
    setSendBillPdf(false);
    setClientSearch('');
    setQuickAddOpen(false);
    setClientForm({ name: '', phone: '', email: '', gender: '', dob: '', anniversary_date: '', is_member: false });
    setInvalidServiceRowIds([]);
    setInvalidProductRowIds([]);
    setInvalidTipRowIds([]);
    clearAppointmentQueryAndState();
  };

  const executeSubmit = async (payload: CreateFrontDeskAppointmentRequest) => {
    try {
      const response = await createAppointment(payload).unwrap();
      if (response && (response.success ?? true)) {
        showToast('success', response.message || 'Billing submitted successfully');
        resetEntryForm();
      }
    } catch (err: unknown) {
      showToast('error', getApiErrorMessage(err, 'Failed to submit billing'));
    }
  };

  const handleSubmit = async () => {
    if (!salonId) {
      showToast('error', 'Salon not identified. Please refresh the page.');
      return;
    }
    if (!selectedClient) {
      showToast('warning', 'Select or add a client first');
      return;
    }
    const serviceRowsToSubmit = serviceRows.filter((row) => !isServiceRowBlank(row));
    const invalidServiceIds = serviceRowsToSubmit
      .filter((row) => !isServiceRowComplete(row))
      .map((row) => row.id);
    const productRowsToSubmit = productRows.filter((row) => !isProductRowBlank(row));
    const invalidProductIds = productRowsToSubmit
      .filter((row) => !isProductRowComplete(row))
      .map((row) => row.id);
    const tipRowsToSubmit = tipRows.filter((row) => !isTipRowBlank(row));
    const invalidTipIds = tipRowsToSubmit
      .filter((row) => !isTipRowComplete(row))
      .map((row) => row.id);

    setInvalidServiceRowIds(invalidServiceIds);
    setInvalidProductRowIds(invalidProductIds);
    setInvalidTipRowIds(invalidTipIds);

    if (invalidServiceIds.length || invalidProductIds.length || invalidTipIds.length) {
      showToast('warning', 'Complete the highlighted service, product, or tip rows before submitting');
      return;
    }

    if (!serviceRowsToSubmit.length && !productRowsToSubmit.length) {
      showToast('warning', 'Add at least one service or product');
      return;
    }

    if (!paymentMethod) {
      showToast('warning', 'Please select a payment method');
      return;
    }

    if (!paymentStatus) {
      showToast('warning', 'Please select a payment status');
      return;
    }

    const finalTotal = calculatedTotal;

    let splitPayload: PaymentBreakdownItem[] | undefined;
    let resolvedPaidAmount = paymentStatus === 'PARTIALLY_PAID' ? Number(paidAmount) : undefined;

    if (paymentMethod === 'SPLIT' && paymentStatus !== 'PENDING') {
      const splitValidation = validateSplitPaymentAllocation(splitAmounts, finalTotal, paymentStatus);
      if (!splitValidation.valid) {
        showToast('warning', splitValidation.error || 'Enter a valid split payment breakdown');
        return;
      }
      if (paymentStatus === 'PARTIALLY_PAID' && splitValidation.allocatedTotal >= finalTotal) {
        showToast('warning', 'Paid amount must be less than total for partially paid status');
        return;
      }
      splitPayload = splitValidation.breakdown;
      resolvedPaidAmount = splitValidation.allocatedTotal;
    } else if (paymentStatus === 'PARTIALLY_PAID') {
      const pa = Number(paidAmount);
      if (!paidAmount || pa <= 0) {
        showToast('warning', 'Enter the paid amount for partially paid status');
        return;
      }
      if (pa >= finalTotal) {
        showToast('warning', 'Paid amount must be less than total for partially paid status');
        return;
      }
    }

    const basePayload = {
      salon_id: salonId,
      customer_id: selectedClient.id,
      appointment_id: selectedAppointmentForBilling?.id || undefined,
      start_datetime: new Date(
        startDateTime.includes('+') || startDateTime.endsWith('Z')
          ? startDateTime
          : `${startDateTime}:00+05:30`
      ).toISOString(),
      services: serviceRowsToSubmit.map((row) => ({
        service_id: row.service_id || undefined,
        salon_service_id: row.salon_service_id,
        staff_id: row.staff_id,
        price: Number(row.price || 0),
      })),
      products: productRowsToSubmit.map((row) => ({
        product_id: row.product_id || undefined,
        salon_product_id: row.salon_product_id,
        staff_id: row.staff_id,
        price: Number(row.price || 0),
        quantity: Math.max(1, Number(row.quantity || 1)),
      })),
      tips: tipRowsToSubmit.map((row) => ({
        tip_id: row.tip_id,
        staff_id: row.staff_id,
        amount: Number(row.amount),
      })),
      payment_type: paymentMethod,
      payment_status: paymentStatus,
      paid_amount: resolvedPaidAmount,
      payments: splitPayload,
      total_amount: finalTotal,
      booking_source: selectedAppointmentForBilling ? 'APPOINTMENT' : 'WALK_IN',
      notes: notes.trim() || undefined,
      send_whatsapp: sendWhatsApp,
      send_bill_pdf: sendWhatsApp ? sendBillPdf : false,
    };

    const payloadFingerprint = JSON.stringify(basePayload);
    if (submitPayloadHashRef.current !== payloadFingerprint || !submitIdempotencyKeyRef.current) {
      submitPayloadHashRef.current = payloadFingerprint;
      submitIdempotencyKeyRef.current = crypto.randomUUID();
    }

    const payload: CreateFrontDeskAppointmentRequest = {
      ...basePayload,
      idempotency_key: submitIdempotencyKeyRef.current,
    };

    const oosProducts = productRowsToSubmit
      .map((row) => {
        const item = products.find((p) => p.salon_product_id === row.salon_product_id);
        if (item && item.stock_quantity !== undefined && item.stock_quantity <= 0) {
          return item.product_name;
        }
        return null;
      })
      .filter((name): name is string => name !== null);

    if (oosProducts.length > 0) {
      setOosProductsToConfirm(oosProducts);
      setPendingSubmitData(payload);
      setShowOosConfirmModal(true);
      return;
    }

    await executeSubmit(payload);
  };

  return (
    <div className="min-h-screen bg-[var(--color-surface-bg)]/30 p-3.5 sm:p-5 md:p-6 lg:p-8">
      <div className="mx-auto max-w-[1600px] space-y-6">
        {/* Page header */}
        <div className="flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-center">
          <div>
            <div className="mb-2.5 inline-flex items-center gap-2 rounded-full bg-[var(--color-brand-gold)]/10 px-3.5 py-1 text-xs font-semibold text-[var(--color-brand-gold-dark)]">
              <ReceiptText className="h-3.5 w-3.5" />
              Billing & POS
            </div>
            <h1 className="text-2xl font-bold text-[var(--color-text-primary)] md:text-3xl">
              Billing
            </h1>
            <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
              Process payments and manage POS workflow.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <Button
              variant="outline"
              onClick={() => navigate(orgId ? `/orgs/${orgId}/${ROUTE_PATHS.APPOINTMENT_REGISTER}` : `/${ROUTE_PATHS.ADMIN_APPOINTMENT_REGISTER}`)}
              className="flex items-center gap-2"
            >
              <CalendarDays className="h-4 w-4" />
              Go to Appointments
            </Button>

            {/* Tab switcher - top-right */}
            <div className="flex w-full sm:w-auto items-center rounded-2xl border border-[var(--color-border-soft)] bg-white p-1 shadow-soft">
              <button
                type="button"
                onClick={() => setActiveTab('entry')}
                className={`flex flex-1 sm:flex-initial items-center justify-center gap-2 rounded-xl px-3 sm:px-4 py-2 text-xs sm:text-sm font-semibold transition-all ${activeTab === 'entry'
                  ? 'bg-[var(--color-brand-gold)] text-white shadow-xs'
                  : 'text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)]'
                  }`}
              >
                <ReceiptText className="h-4 w-4 shrink-0" />
                Billing Entry
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('list')}
                className={`flex flex-1 sm:flex-initial items-center justify-center gap-2 rounded-xl px-3 sm:px-4 py-2 text-xs sm:text-sm font-semibold transition-all ${activeTab === 'list'
                  ? 'bg-[var(--color-brand-gold)] text-white shadow-xs'
                  : 'text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)]'
                  }`}
              >
                <ClipboardList className="h-4 w-4 shrink-0" />
                History & Bills
              </button>
            </div>

            <div className="rounded-2xl border border-[var(--color-border-strong)] bg-[var(--color-surface-muted)] px-4 py-2.5 text-xs text-[var(--color-brand-gold-dark)] font-bold">
              Today: {formatDateDMY(getTodayIstDateStr())}
            </div>
          </div>
        </div>

        {/* ── Entry Tab ── */}
        {activeTab === 'entry' && (
          <div className="space-y-6">
            <div className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(420px,1fr)_340px]">
              {/* Entry form */}
              <main className="min-w-0 space-y-6">
                <section id="billing-form-section" className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 sm:p-6 shadow-soft">
                  {/* Appointment Link Bar */}
                  <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--color-border-strong)] bg-[var(--color-surface-muted)]/60 p-3.5">
                    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 sm:gap-3">
                      <label className="text-xs text-[var(--color-text-secondary)] font-semibold uppercase tracking-wide">Appointment:</label>
                      <select
                        value={selectedAppointmentForBilling?.id || ''}
                        onChange={(e) => {
                          const val = e.target.value;
                          if (!val) {
                            handleClearAppointmentSelection();
                          } else {
                            const found = activeTodayAppointments.find((a) => a.id === val);
                            if (found) handleSelectAppointmentForBilling(found);
                          }
                        }}
                        className="min-w-0 max-w-full flex-1 sm:flex-initial rounded-xl border border-[var(--color-border-soft)] bg-white px-3 py-1.5 text-xs font-semibold text-[var(--color-text-primary)] focus:outline-none focus:border-[var(--color-brand-gold)] focus:ring-1 focus:ring-[var(--color-brand-gold)]"
                      >
                        <option value="">-- Direct Walk-in --</option>
                        {selectedAppointmentForBilling &&
                          !activeTodayAppointments.some((a) => a.id === selectedAppointmentForBilling.id) && (
                            <option value={selectedAppointmentForBilling.id}>
                              {formatTimeTo12Hour(
                                selectedAppointmentForBilling.appointment_time,
                                selectedAppointmentForBilling.start_datetime
                              )}{' '}
                              - {selectedAppointmentForBilling.customer_name} (
                              {selectedAppointmentForBilling.customer_phone})
                            </option>
                          )}
                        {activeTodayAppointments.map((appt) => (
                          <option key={appt.id} value={appt.id}>
                            {formatTimeTo12Hour(appt.appointment_time, appt.start_datetime)} - {appt.customer_name} ({appt.customer_phone})
                          </option>
                        ))}
                      </select>
                      {isLoadingAppointmentDetail && (
                        <span className="text-xs font-medium text-[var(--color-brand-gold-dark)]">
                          Loading appointment...
                        </span>
                      )}
                    </div>
                    {selectedAppointmentForBilling && (
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        <span className="inline-flex items-center rounded-full bg-amber-50 border border-amber-200/70 px-2.5 py-0.5 font-mono font-semibold text-amber-800">
                          Ref #{selectedAppointmentForBilling.id.slice(-8).toUpperCase()}
                        </span>
                        <span className="inline-flex items-center rounded-full bg-blue-50 border border-blue-200/70 px-2.5 py-0.5 font-semibold text-blue-700">
                          {selectedAppointmentForBilling.status}
                        </span>
                        <button
                          type="button"
                          onClick={handleClearAppointmentSelection}
                          className="text-xs font-semibold text-gray-500 hover:text-gray-800 underline"
                        >
                          Clear
                        </button>
                      </div>
                    )}
                  </div>

                  <div className="mb-4 flex items-center justify-between">
                    <div>
                      <h2 className="font-bold text-[var(--color-text-primary)] text-base">Client</h2>
                      <p className="text-sm text-[var(--color-text-secondary)]">Search by phone or name, then select history.</p>
                    </div>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      icon={<Plus className="h-4 w-4" />}
                      onClick={() => setQuickAddOpen((open) => !open)}
                    >
                      Add
                    </Button>
                  </div>
                  <form onSubmit={handleClientSearch} className="relative flex flex-wrap gap-2 sm:flex-nowrap">
                    <div ref={dropdownRef} className="relative min-w-0 flex-1">
                      <Input
                        placeholder="Phone number or client name"
                        value={clientSearch}
                        onChange={(event) => {
                          const val = event.target.value;
                          setClientSearch(val);
                          setIsFullSearch(false);
                          if (
                            selectedClient &&
                            val !== selectedClient.name &&
                            val !== `${selectedClient.name} (${selectedClient.phone})` &&
                            val !== selectedClient.phone
                          ) {
                            setSelectedClient(null);
                          }
                          if (hasClientSearched) {
                            setHasClientSearched(false);
                            setClientSearchResults([]);
                          }
                        }}
                        onKeyDown={handleKeyDown}
                        onFocus={() => {
                          if (clientSearchResults.length > 0) {
                            setShowDropdown(true);
                          }
                        }}
                      />

                      {isSearchingClients && (
                        <div className="absolute right-3 top-1/2 -translate-y-1/2 flex items-center">
                          <svg className="animate-spin h-4 w-4 text-[var(--color-brand-gold)]" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
                            <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"></circle>
                            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
                          </svg>
                        </div>
                      )}

                      {!isSearchingClients && selectedClient && (
                        <div className="absolute right-3 top-1/2 -translate-y-1/2 flex items-center gap-1.5">
                          <span className="text-xs font-semibold text-emerald-700 bg-emerald-50 px-1.5 py-0.5 rounded border border-emerald-200 flex items-center gap-0.5">
                            ✓
                          </span>
                          <button
                            type="button"
                            onClick={() => {
                              setClientSearch('');
                              setSelectedClient(null);
                              setClientSearchResults([]);
                              setHasClientSearched(false);
                              setShowDropdown(false);
                              setIsFullSearch(false);
                            }}
                            className="text-gray-400 hover:text-gray-600 font-medium text-sm transition"
                            title="Clear selection"
                          >
                            ✕
                          </button>
                        </div>
                      )}

                      {showDropdown && (clientSearchResults.length > 0 || (hasClientSearched && clientSearch.trim().length > 0)) && (
                        <div className="absolute z-50 left-0 right-0 mt-1 bg-white border border-[var(--color-border-soft)] rounded-xl shadow-lg max-h-60 overflow-y-auto divide-y divide-[var(--color-border-soft)]">
                          {clientSearchResults.map((client, index) => (
                            <div
                              key={client.id}
                              onClick={() => applyClientSelection(client)}
                              onMouseEnter={() => setHighlightedIndex(index)}
                              className={cn(
                                "p-3 cursor-pointer transition text-left",
                                index === highlightedIndex ? "bg-amber-50" : "bg-white"
                              )}
                            >
                              <div className="flex items-center justify-between">
                                <span className="font-semibold text-[var(--color-text-primary)] text-sm">
                                  {client.name}
                                  {client.is_member && (
                                    <span className="ml-2 text-xs font-semibold text-indigo-700 bg-indigo-50 px-1.5 py-0.5 rounded border border-indigo-200">
                                      Member
                                    </span>
                                  )}
                                </span>
                                {client.gender && (
                                  <span className="text-xs px-2 py-0.5 rounded-full bg-gray-100 text-gray-600 capitalize">
                                    {client.gender.toLowerCase()}
                                  </span>
                                )}
                              </div>
                              <div className="flex items-center justify-between text-xs text-[var(--color-text-secondary)] mt-1">
                                <span>{client.phone}</span>
                                {client.email && <span className="truncate max-w-[200px]">{client.email}</span>}
                              </div>
                            </div>
                          ))}
                          {clientSearchResults.length === 0 && (
                            <div className="p-4 text-center text-sm text-[var(--color-text-secondary)]">
                              No clients found
                              {!quickAddOpen && (
                                <button
                                  type="button"
                                  className="mt-2 block w-full text-[var(--color-brand-gold)] font-medium hover:underline text-center text-xs"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    prefillQuickAddFromSearch(clientSearch.trim());
                                    setShowDropdown(false);
                                  }}
                                >
                                  + Add New Client
                                </button>
                              )}
                            </div>
                          )}
                          {clientSearchResults.length >= 10 && (
                            <div className="p-2 bg-[var(--color-surface-bg)] text-center border-t border-[var(--color-border-soft)]">
                              <button
                                type="button"
                                className="text-xs text-[var(--color-brand-gold)] font-medium hover:underline"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setIsFullSearch(true);
                                  setShowDropdown(false);
                                }}
                              >
                                View all matching clients
                              </button>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                    <Button type="submit" isLoading={isSearchingClients} icon={<Search className="h-4 w-4" />}>
                      Search
                    </Button>
                  </form>

                  {isFullSearch && clientSearchResults.length > 0 && (
                    <div className="mt-4 grid gap-2 md:grid-cols-2">
                      {clientSearchResults.map((client) => (
                        <button
                          key={client.id}
                          type="button"
                          onClick={() => applyClientSelection(client)}
                          className={`rounded-xl border p-3 text-left transition hover:border-[var(--color-brand-gold)] ${selectedClient?.id === client.id
                            ? 'border-[var(--color-brand-gold)] bg-amber-50'
                            : 'border-[var(--color-border-soft)] bg-white'
                            }`}
                        >
                          <p className="font-semibold text-[var(--color-text-primary)]">{client.name}</p>
                          <p className="text-xs font-semibold text-indigo-700">
                            {client.is_member ? 'Member' : 'Non-member'}
                          </p>
                          <p className="text-sm text-[var(--color-text-secondary)]">{client.phone}</p>
                        </button>
                      ))}
                    </div>
                  )}

                  {isFullSearch && clientSearchResults.length === 0 && !isSearchingClients && (
                    <div className="mt-4 rounded-2xl border border-dashed border-[var(--color-border-strong)] bg-[var(--color-surface-bg)]/50 p-4">
                      <p className="text-sm text-[var(--color-text-secondary)]">
                        No client found for &ldquo;{clientSearch.trim()}&rdquo;.
                      </p>
                      {!quickAddOpen && (
                        <Button
                          type="button"
                          variant="secondary"
                          size="sm"
                          className="mt-3"
                          icon={<Plus className="h-4 w-4" />}
                          onClick={() => prefillQuickAddFromSearch(clientSearch.trim())}
                        >
                          Quick add client
                        </Button>
                      )}
                    </div>
                  )}

                  {quickAddOpen && (
                    <form onSubmit={handleCreateClient} className="mt-4 rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/50 p-4">
                      <h3 className="mb-3 text-sm font-bold text-[var(--color-text-primary)]">Quick add client</h3>
                      <div className="grid gap-3 md:grid-cols-3">
                        <Input
                          placeholder="Name *"
                          value={clientForm.name}
                          onChange={(event) => setClientForm({ ...clientForm, name: event.target.value })}
                        />
                        <div>
                          <div className="flex flex-wrap gap-2 sm:flex-nowrap">
                            <Input
                              placeholder="Phone / Mobile *"
                              value={clientForm.phone}
                              onChange={(event) => {
                                setClientPhoneError('');
                                setClientForm({ ...clientForm, phone: event.target.value });
                              }}
                              onBlur={() => {
                                void handleClientPhoneBlur();
                              }}
                              className={cn('flex-1', clientPhoneError ? 'border-red-400' : undefined)}
                            />
                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              onClick={handleGenerateClientFormId}
                              disabled={isGeneratingId}
                              className="whitespace-nowrap px-3 text-xs font-semibold"
                            >
                              Generate ID
                            </Button>
                          </div>
                          {clientPhoneError && (
                            <p className="mt-1 text-xs text-red-500">{clientPhoneError}</p>
                          )}
                        </div>
                        <Input
                          placeholder="Email optional"
                          value={clientForm.email}
                          onChange={(event) => setClientForm({ ...clientForm, email: event.target.value })}
                        />
                        <div className="flex flex-wrap items-end gap-3">
                          <div className="min-w-0 flex-1">
                            <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">Gender *</label>
                            <Select
                              value={clientForm.gender}
                              onChange={(event) =>
                                setClientForm({ ...clientForm, gender: event.target.value })
                              }
                              options={clientGenderOptions}
                              placeholder="Select Gender"
                            />
                          </div>
                          {allowMembership && (
                            <label className="mb-2 flex shrink-0 items-center gap-2 text-sm font-semibold text-[var(--color-text-primary)] cursor-pointer">
                              <input
                                type="checkbox"
                                checked={clientForm.is_member}
                                onChange={(event) => {
                                  const isMember = event.target.checked;
                                  setClientForm({
                                    ...clientForm,
                                    is_member: isMember,
                                    dob: isMember ? clientForm.dob : '',
                                    anniversary_date: isMember ? clientForm.anniversary_date : '',
                                  });
                                }}
                                className="h-4 w-4 rounded border-gray-300 text-[var(--color-brand-gold)] focus:ring-[var(--color-brand-gold)]"
                              />
                              Member
                            </label>
                          )}
                        </div>
                        {clientForm.is_member && (
                          <>
                            <div>
                              <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">Birthday (DOB)</label>
                              <Input
                                type="date"
                                value={clientForm.dob}
                                onChange={(event) => setClientForm({ ...clientForm, dob: event.target.value })}
                              />
                            </div>
                            <div>
                              <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">Anniversary Date</label>
                              <Input
                                type="date"
                                value={clientForm.anniversary_date}
                                onChange={(event) => setClientForm({ ...clientForm, anniversary_date: event.target.value })}
                              />
                            </div>
                          </>
                        )}
                      </div>
                      <Button type="submit" className="mt-3" isLoading={isCreatingClient}>
                        Save client
                      </Button>
                    </form>
                  )}
                </section>

                <section className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 sm:p-6 shadow-soft">
                  <div className="mb-4 flex items-center justify-between gap-2">
                    <div>
                      <h2 className="font-bold text-[var(--color-text-primary)] text-base">Services</h2>
                      <p className="text-sm text-[var(--color-text-secondary)]">Add multiple service with assigned staff.</p>
                    </div>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      icon={<Plus className="h-4 w-4" />}
                      onClick={() => setServiceRows((rows) => [...rows, createRow()])}
                    >
                      Add
                    </Button>
                  </div>
                  <div className="space-y-3">
                    {serviceRows.length === 0 ? (
                      <p className="rounded-2xl border border-dashed border-[var(--color-border-strong)] bg-[var(--color-surface-bg)]/50 p-4 text-sm text-[var(--color-text-secondary)]">
                        No services added yet. You can sell products without a service.
                      </p>
                    ) : (
                      serviceRows.map((row) => {
                        const isInvalid = invalidServiceRowIds.includes(row.id);
                        const selectedService = services.find((s) => s.salon_service_id === row.salon_service_id);
                        const isMemberApplied = Boolean(
                          selectedClient?.is_member &&
                          selectedService &&
                          selectedService.member_price !== null &&
                          selectedService.member_price !== undefined &&
                          selectedService.price > selectedService.member_price &&
                          Number(row.price) === selectedService.member_price
                        );
                        const discountSavings = isMemberApplied && selectedService ? selectedService.price - selectedService.member_price! : 0;

                        return (
                          <div
                            key={row.id}
                            className={cn(
                              'grid gap-3 rounded-2xl border p-3 md:grid-cols-[1fr_1fr_120px_auto]',
                              isInvalid
                                ? 'border-red-300 bg-red-50/70 ring-1 ring-red-200'
                                : 'border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/50'
                            )}
                          >
                            <CommonDropdown
                              value={row.salon_service_id}
                              onChange={(value) => updateServiceRow(row.id, 'salon_service_id', String(value))}
                              options={serviceOptions}
                              placeholder="Search service"
                              searchable
                              loading={isLoadingSalonServices}
                            />
                            <Select
                              value={row.staff_id}
                              onChange={(event) => updateServiceRow(row.id, 'staff_id', event.target.value)}
                              options={staffOptions}
                              placeholder="Service By"
                            />
                            <Input
                              type="number"
                              min="0"
                              placeholder="Price"
                              value={row.price}
                              onChange={(event) => updateServiceRow(row.id, 'price', event.target.value)}
                            />
                            <div className="flex items-center justify-end gap-1">
                              <Button
                                type="button"
                                variant="ghost"
                                className="!px-2 text-[var(--color-brand-gold-dark)] hover:bg-[var(--color-brand-gold-light)]/20 hover:text-[var(--color-brand-gold-dark)]"
                                title="Add another service for this staff"
                                aria-label="Add another service for this staff"
                                onClick={() => handleAddSameStaffServiceMain(row)}
                              >
                                <UserPlus className="h-4 w-4" />
                              </Button>
                              <Button
                                type="button"
                                variant="ghost"
                                className="!px-2 text-red-600 hover:bg-red-50 hover:text-red-700"
                                title="Remove service"
                                aria-label="Remove service"
                                onClick={() => removeServiceRow(row.id)}
                              >
                                <Trash2 className="h-4 w-4" />
                              </Button>
                            </div>
                            {isMemberApplied && (
                              <div className="md:col-span-4 mt-0.5 flex items-center gap-1.5 text-xs text-emerald-700 font-semibold bg-emerald-50 border border-emerald-200 rounded-xl px-3 py-1.5">
                                <Sparkles className="h-4 w-4 text-emerald-600 flex-shrink-0" />
                                <span>Member Savings: ₹{discountSavings} discount applied (Normal ₹{selectedService?.price} → Member ₹{selectedService?.member_price})</span>
                              </div>
                            )}
                            {isInvalid && (
                              <p className="text-xs font-medium text-red-600 md:col-span-4">
                                Select a service, assign staff, and enter a valid price.
                              </p>
                            )}
                          </div>
                        );
                      })
                    )}
                  </div>
                </section>

                <section className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 sm:p-6 shadow-soft">
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h2 className="font-bold text-[var(--color-text-primary)] text-base">Tips</h2>
                      <p className="text-sm text-[var(--color-text-secondary)]">
                        Assign optional staff tips (excluded from service revenue and incentives).
                      </p>
                    </div>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      icon={<Plus className="h-4 w-4" />}
                      onClick={() => setTipRows((rows) => [...rows, createTipRow()])}
                    >
                      Add Tip
                    </Button>
                  </div>
                  <div className="space-y-2.5">
                    {tipRows.length === 0 ? (
                      <p className="rounded-2xl border border-dashed border-[var(--color-border-strong)] bg-[var(--color-surface-bg)]/50 p-3.5 text-sm text-[var(--color-text-secondary)]">
                        No tips added yet.
                      </p>
                    ) : (
                      tipRows.map((row) => {
                        const isInvalid = invalidTipRowIds.includes(row.id);
                        return (
                          <div
                            key={row.id}
                            className={`grid gap-3 rounded-2xl border p-3.5 md:grid-cols-[1fr_180px_44px] ${isInvalid
                              ? 'border-red-300 bg-red-50/40'
                              : 'border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60'
                              }`}
                          >
                            <Select
                              aria-label="Tip staff"
                              value={row.staff_id}
                              onChange={(event) => updateTipRow(row.id, 'staff_id', event.target.value)}
                              options={staffOptions}
                              placeholder="Select Staff"
                            />
                            <Input
                              type="number"
                              min="0.01"
                              step="0.01"
                              aria-label="Tip amount"
                              placeholder="Tip Amount (₹)"
                              value={row.amount}
                              onChange={(event) => updateTipRow(row.id, 'amount', event.target.value)}
                            />
                            <Button
                              type="button"
                              variant="ghost"
                              className="!px-2 text-red-600 hover:bg-red-50 hover:text-red-700"
                              title="Remove tip"
                              onClick={() => removeTipRow(row.id)}
                            >
                              <Trash2 className="h-4 w-4" />
                            </Button>
                            {isInvalid && (
                              <p className="text-xs font-medium text-red-600 md:col-span-3">
                                Select a staff member and enter a tip amount greater than 0, or remove this row.
                              </p>
                            )}
                          </div>
                        );
                      })
                    )}
                    <div className="flex items-center justify-between pt-1 text-xs font-semibold text-[var(--color-text-secondary)]">
                      <span>Total Tips</span>
                      <span className="text-sm font-bold text-[var(--color-text-primary)]">
                        ₹{summaryBreakdown.tipsTotal.toFixed(2).replace(/\.00$/, '')}
                      </span>
                    </div>
                  </div>
                </section>

                <section className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 sm:p-6 shadow-soft">
                  <div className="mb-4 flex items-center justify-between gap-2">
                    <div>
                      <h2 className="font-bold text-[var(--color-text-primary)] text-base">Products</h2>
                      <p className="text-sm text-[var(--color-text-secondary)]">Add products with quantity and sold-by staff.</p>
                    </div>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      icon={<Plus className="h-4 w-4" />}
                      onClick={() => setProductRows((rows) => [...rows, createProductRow()])}
                    >
                      Add
                    </Button>
                  </div>
                  <div className="space-y-3">
                    {productRows.length === 0 ? (
                      <p className="rounded-2xl border border-dashed border-[var(--color-border-strong)] bg-[var(--color-surface-bg)]/50 p-4 text-sm text-[var(--color-text-secondary)]">
                        No products added yet.
                      </p>
                    ) : (
                      productRows.map((row) => {
                        const isInvalid = invalidProductRowIds.includes(row.id);

                        return (
                          <div
                            key={row.id}
                            className={cn(
                              'grid gap-3 rounded-2xl border p-3 md:grid-cols-[1.2fr_1fr_80px_110px_40px]',
                              isInvalid
                                ? 'border-red-300 bg-red-50/70 ring-1 ring-red-200'
                                : 'border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/50'
                            )}
                          >
                            <CommonDropdown
                              value={row.salon_product_id}
                              onChange={(value) => updateProductRow(row.id, 'salon_product_id', String(value))}
                              options={productOptions}
                              placeholder="Search product"
                              searchable
                              loading={isLoadingSalonProducts}
                            />
                            <Select
                              value={row.staff_id}
                              onChange={(event) => updateProductRow(row.id, 'staff_id', event.target.value)}
                              options={staffOptions}
                              placeholder="Sold By"
                            />
                            <Input
                              type="number"
                              min="1"
                              step="1"
                              placeholder="Qty"
                              value={row.quantity}
                              onChange={(event) => updateProductRow(row.id, 'quantity', event.target.value)}
                            />
                            <Input
                              type="number"
                              min="0"
                              placeholder="Unit price"
                              value={row.price}
                              onChange={(event) => updateProductRow(row.id, 'price', event.target.value)}
                            />
                            <Button
                              type="button"
                              variant="ghost"
                              className="!px-2 text-red-600 hover:bg-red-50 hover:text-red-700"
                              onClick={() => removeProductRow(row.id)}
                            >
                              <Trash2 className="h-4 w-4" />
                            </Button>
                            {isInvalid && (
                              <p className="text-xs font-medium text-red-600 md:col-span-5">
                                Complete this product row (product, sold by, qty, price) or remove it.
                              </p>
                            )}
                          </div>
                        );
                      })
                    )}
                  </div>
                </section>

                <section className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 sm:p-6 shadow-soft">
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h2 className="font-bold text-[var(--color-text-primary)] text-base">Tips</h2>
                      <p className="text-sm text-[var(--color-text-secondary)]">
                        Assign optional staff tips (excluded from service revenue and incentives).
                      </p>
                    </div>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      icon={<Plus className="h-4 w-4" />}
                      onClick={() => setTipRows((rows) => [...rows, createTipRow()])}
                    >
                      Add Tip
                    </Button>
                  </div>
                  <div className="space-y-2.5">
                    {tipRows.length === 0 ? (
                      <p className="rounded-2xl border border-dashed border-[var(--color-border-strong)] bg-[var(--color-surface-bg)]/50 p-3.5 text-sm text-[var(--color-text-secondary)]">
                        No tips added yet.
                      </p>
                    ) : (
                      tipRows.map((row) => {
                        const isInvalid = invalidTipRowIds.includes(row.id);
                        return (
                          <div
                            key={row.id}
                            className={`grid gap-3 rounded-2xl border p-3.5 md:grid-cols-[1fr_180px_44px] ${isInvalid
                              ? 'border-red-300 bg-red-50/40'
                              : 'border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60'
                              }`}
                          >
                            <Select
                              aria-label="Tip staff"
                              value={row.staff_id}
                              onChange={(event) => updateTipRow(row.id, 'staff_id', event.target.value)}
                              options={staffOptions}
                              placeholder="Select Staff"
                            />
                            <Input
                              type="number"
                              min="0.01"
                              step="0.01"
                              aria-label="Tip amount"
                              placeholder="Tip Amount (₹)"
                              value={row.amount}
                              onChange={(event) => updateTipRow(row.id, 'amount', event.target.value)}
                            />
                            <Button
                              type="button"
                              variant="ghost"
                              className="!px-2 text-red-600 hover:bg-red-50 hover:text-red-700"
                              title="Remove tip"
                              onClick={() => removeTipRow(row.id)}
                            >
                              <Trash2 className="h-4 w-4" />
                            </Button>
                            {isInvalid && (
                              <p className="text-xs font-medium text-red-600 md:col-span-3">
                                Select a staff member and enter a tip amount greater than 0, or remove this row.
                              </p>
                            )}
                          </div>
                        );
                      })
                    )}
                    <div className="flex items-center justify-between pt-1 text-xs font-semibold text-[var(--color-text-secondary)]">
                      <span>Total Tips</span>
                      <span className="text-sm font-bold text-[var(--color-text-primary)]">
                        ₹{summaryBreakdown.tipsTotal.toFixed(2).replace(/\.00$/, '')}
                      </span>
                    </div>
                  </div>
                </section>

                <section className="rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 sm:p-6 shadow-soft">
                  <h2 className="font-bold text-[var(--color-text-primary)] text-base">Previous history</h2>
                  {!selectedClient ? (
                    <p className="mt-3 text-sm text-[var(--color-text-secondary)]">Select a client to view previous services.</p>
                  ) : isHistoryLoading ? (
                    <p className="mt-3 text-sm text-[var(--color-text-secondary)]">Loading history...</p>
                  ) : history.length === 0 ? (
                    <p className="mt-3 text-sm text-[var(--color-text-secondary)]">No previous billing history for this client.</p>
                  ) : (
                    <div className="mt-3 grid gap-3 md:grid-cols-2">
                      {history.slice(0, 5).map((item) => {
                        const canUpdate = canUpdatePaymentStatus(item.payment_status);
                        return (
                          <div key={item.id} className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60 p-3.5 text-sm">
                            <div className="flex items-start justify-between gap-2">
                              <div>
                                <p className="font-bold text-[var(--color-text-primary)]">
                                  {formatDateDMY(item.start_datetime)}
                                </p>
                                <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                                  {[
                                    ...item.services.map((s) => s.name),
                                    ...item.products.map((p) => p.name),
                                  ].join(', ')}
                                </p>
                              </div>
                              <span
                                className={`inline-flex shrink-0 rounded-full px-2.5 py-0.5 text-xs font-semibold ${paymentStatusStyles[item.payment_status] ?? 'bg-gray-100 text-gray-600'}`}
                              >
                                {paymentStatusLabels[item.payment_status] ?? item.payment_status}
                              </span>
                            </div>
                            {canUpdate && (
                              <div className="mt-3">
                                <Button
                                  type="button"
                                  variant="secondary"
                                  size="sm"
                                  className="!px-2.5 !py-1 text-xs"
                                  icon={<Pencil className="h-3.5 w-3.5" />}
                                  onClick={() => openAppointmentInList(item)}
                                >
                                  Update payment
                                </Button>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>
              </main>

              {/* Bill summary */}
              <aside className="min-w-0 rounded-[1.5rem] border border-[var(--color-border-soft)] bg-white p-4 sm:p-6 shadow-soft xl:sticky xl:top-6 xl:self-start">
                <div className="mb-4 flex items-center gap-2">
                  <ReceiptText className="h-5 w-5 text-[var(--color-brand-gold)]" />
                  <h2 className="font-bold text-[var(--color-text-primary)] text-lg">Bill summary</h2>
                </div>
                <div className="space-y-4">
                  <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60 p-4">
                    <p className="text-xs font-semibold uppercase tracking-wider text-[var(--color-text-secondary)]">Client</p>
                    <p className="mt-1 font-bold text-[var(--color-text-primary)]">
                      {selectedClient?.name ?? 'No client selected'}
                    </p>
                    {selectedClient && (
                      <p className="text-xs font-semibold text-indigo-700">
                        {selectedClient.is_member ? 'Member' : 'Non-member'}
                      </p>
                    )}
                    <p className="text-xs text-[var(--color-text-secondary)] mt-0.5">{selectedClient?.phone}</p>
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">Start time</label>
                    <Input
                      type="datetime-local"
                      value={startDateTime}
                      onChange={(event) => setStartDateTime(event.target.value)}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">
                      Payment method <span className="text-red-500">*</span>
                    </label>
                    <Select
                      value={paymentMethod}
                      onChange={(event) => {
                        const nextMethod = event.target.value;
                        setPaymentMethod(nextMethod);
                        if (nextMethod !== 'SPLIT') {
                          setSplitAmounts(EMPTY_SPLIT_AMOUNTS);
                        }
                      }}
                      options={paymentMethodOptions}
                      placeholder="Select payment method"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">
                      Payment status <span className="text-red-500">*</span>
                    </label>
                    <Select
                      value={paymentStatus}
                      onChange={(event) => {
                        setPaymentStatus(event.target.value);
                        if (event.target.value !== 'PARTIALLY_PAID') setPaidAmount('');
                      }}
                      options={paymentStatusOptions}
                      placeholder="Select payment status"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">Total amount</label>
                    <Input
                      type="number"
                      min="0"
                      readOnly
                      className="bg-gray-50 cursor-not-allowed"
                      placeholder={String(calculatedTotal)}
                      value={String(calculatedTotal)}
                    />
                    <p className="mt-1 text-xs text-[var(--color-text-secondary)]">Auto-calculated: ₹{calculatedTotal}</p>
                  </div>
                  {paymentMethod === 'SPLIT' && paymentStatus !== 'PENDING' && (
                    <SplitPaymentSection
                      billTotal={effectiveTotal}
                      amounts={splitAmounts}
                      onChange={(next) => {
                        setSplitAmounts(next);
                        const validation = validateSplitPaymentAllocation(
                          next,
                          effectiveTotal,
                          paymentStatus || 'PAID'
                        );
                        if (paymentStatus === 'PARTIALLY_PAID') {
                          setPaidAmount(
                            validation.allocatedTotal > 0 ? String(validation.allocatedTotal) : ''
                          );
                        }
                      }}
                      paymentStatus={paymentStatus || 'PAID'}
                      compact
                    />
                  )}
                  {paymentMethod !== 'SPLIT' && paymentStatus === 'PARTIALLY_PAID' && (
                    <div className="rounded-2xl border border-violet-200 bg-violet-50/70 p-4 space-y-3">
                      <div>
                        <label className="mb-1 block text-xs font-semibold text-violet-700">
                          Paid amount <span className="text-red-500">*</span>
                        </label>
                        <Input
                          type="number"
                          min="0"
                          max={effectiveTotal - 0.01}
                          placeholder="Enter amount paid"
                          value={paidAmount}
                          onChange={(event) => {
                            const val = event.target.value;
                            if (Number(val) >= effectiveTotal) return;
                            setPaidAmount(val);
                          }}
                        />
                      </div>
                      <div className="flex items-center justify-between rounded-xl bg-white px-3 py-2 border border-violet-100">
                        <span className="text-xs font-semibold text-gray-600">Remaining amount</span>
                        <span className="text-sm font-bold text-amber-700">
                          ₹{remainingAmount.toFixed(2)}
                        </span>
                      </div>
                    </div>
                  )}
                  <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60 p-4 text-sm">
                    <p className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">Items</p>
                    <div className="mt-2 space-y-2 text-[var(--color-text-primary)] font-medium">
                      {serviceRows.map((row) => {
                        const item = services.find((service) => service.salon_service_id === row.salon_service_id);
                        const fallbackName = row._prefillServiceName;
                        if (!item && (!fallbackName || row.price === '')) return null;
                        const appliedPrice = Number(row.price !== '' ? row.price : item?.price ?? 0);
                        const isMemberDiscount = Boolean(
                          selectedClient?.is_member &&
                          item &&
                          item.member_price !== null &&
                          item.member_price !== undefined &&
                          item.price > item.member_price &&
                          appliedPrice === item.member_price
                        );
                        const savings = isMemberDiscount && item ? item.price - item.member_price! : 0;

                        return (
                          <div key={row.id} className="border-b border-dashed border-[var(--color-border-soft)] pb-2 last:border-0 last:pb-0">
                            <div className="flex items-center justify-between gap-3 text-xs">
                              <span>{item?.service_name || fallbackName}</span>
                              <div className="flex items-center gap-1.5">
                                {isMemberDiscount && item && (
                                  <span className="text-[11px] text-gray-400 line-through">₹{item.price}</span>
                                )}
                                <span className="font-semibold">₹{appliedPrice}</span>
                              </div>
                            </div>
                            {isMemberDiscount && (
                              <div className="mt-0.5 flex items-center justify-between text-[11px] font-semibold text-emerald-700">
                                <span>Member Discount</span>
                                <span>-₹{savings}</span>
                              </div>
                            )}
                          </div>
                        );
                      })}
                      {productRows.map((row) => {
                        const item = products.find((product) => product.salon_product_id === row.salon_product_id);
                        const fallbackName = row._prefillProductName;
                        if (!item && (!fallbackName || row.price === '')) return null;
                        const qty = Math.max(1, Number(row.quantity || 1));
                        const lineTotal = productLineTotal(row.price || item?.price || 0, qty);
                        return (
                          <div key={row.id} className="flex items-center justify-between gap-3 text-xs">
                            <span>
                              {item?.product_name || fallbackName}
                              {qty > 1 ? ` × ${qty}` : ''}
                            </span>
                            <span className="font-semibold">₹{lineTotal}</span>
                          </div>
                        );
                      })}
                      {tipRows.map((row) => {
                        const tipAmt = Number(row.amount || 0);
                        if (!row.staff_id || !Number.isFinite(tipAmt) || tipAmt <= 0) return null;
                        const staffMember = staff.find((m) => m.id === row.staff_id);
                        const staffLabel = staffMember?.name || row._prefillStaffName || 'Staff';
                        return (
                          <div key={row.id} className="flex items-center justify-between gap-3 text-xs text-amber-800">
                            <span>Tip – {staffLabel}</span>
                            <span className="font-semibold">₹{tipAmt}</span>
                          </div>
                        );
                      })}
                    </div>

                    {(summaryBreakdown.membershipDiscount > 0 || summaryBreakdown.tipsTotal > 0) && (
                      <div className="mt-3 pt-3 border-t border-[var(--color-border-soft)] space-y-1.5 text-xs">
                        {summaryBreakdown.servicesSubtotal > 0 && (
                          <div className="flex justify-between text-[var(--color-text-secondary)]">
                            <span>Services</span>
                            <span>₹{summaryBreakdown.servicesSubtotal}</span>
                          </div>
                        )}
                        {summaryBreakdown.productsSubtotal > 0 && (
                          <div className="flex justify-between text-[var(--color-text-secondary)]">
                            <span>Products</span>
                            <span>₹{summaryBreakdown.productsSubtotal}</span>
                          </div>
                        )}
                        {summaryBreakdown.membershipDiscount > 0 && (
                          <div className="flex justify-between font-semibold text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1">
                            <span>Membership Discount</span>
                            <span>-₹{summaryBreakdown.membershipDiscount}</span>
                          </div>
                        )}
                        {summaryBreakdown.tipsTotal > 0 && (
                          <div className="flex justify-between font-semibold text-amber-800">
                            <span>Tips</span>
                            <span>₹{summaryBreakdown.tipsTotal}</span>
                          </div>
                        )}
                        <div className="flex justify-between pt-1 border-t border-[var(--color-border-soft)] font-bold text-[var(--color-text-primary)]">
                          <span>Grand Total</span>
                          <span>₹{calculatedTotal}</span>
                        </div>
                      </div>
                    )}
                  </div>
                  <textarea
                    className="min-h-24 w-full rounded-2xl border border-[var(--color-border-soft)] bg-white p-3 text-sm outline-none transition-all focus:border-[var(--color-brand-gold)] focus:ring-1 focus:ring-[var(--color-brand-gold)]"
                    placeholder="Notes for stylist or front desk"
                    value={notes}
                    onChange={(event) => setNotes(event.target.value)}
                  />

                  {/* Optional WhatsApp outbound controls */}
                  <div className="space-y-3 rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-muted)]/40 p-3.5">
                    <label className="flex items-start gap-2.5 cursor-pointer select-none">
                      <input
                        type="checkbox"
                        id="billing-send-whatsapp"
                        checked={sendWhatsApp}
                        onChange={(e) => {
                          const checked = e.target.checked;
                          setSendWhatsApp(checked);
                          if (!checked) {
                            setSendBillPdf(false);
                          }
                        }}
                        className="mt-0.5 h-4 w-4 rounded border-[var(--color-border-strong)] text-[var(--color-brand-gold-dark)] focus:ring-[var(--color-brand-gold)]"
                      />
                      <div className="flex flex-col">
                        <span className="text-xs font-semibold text-[var(--color-text-primary)]">
                          Send WhatsApp
                        </span>
                        <span className="text-[11px] leading-tight text-[var(--color-text-secondary)]">
                          Send a service completion message to the client's WhatsApp number.
                        </span>
                      </div>
                    </label>

                    <label
                      className={cn(
                        'flex items-start gap-2.5 select-none transition-opacity',
                        sendWhatsApp ? 'cursor-pointer opacity-100' : 'cursor-not-allowed opacity-50'
                      )}
                    >
                      <input
                        type="checkbox"
                        id="billing-send-bill-pdf"
                        disabled={!sendWhatsApp}
                        checked={sendBillPdf}
                        onChange={(e) => setSendBillPdf(e.target.checked)}
                        className="mt-0.5 h-4 w-4 rounded border-[var(--color-border-strong)] text-[var(--color-brand-gold-dark)] focus:ring-[var(--color-brand-gold)] disabled:cursor-not-allowed"
                      />
                      <div className="flex flex-col">
                        <span className="text-xs font-semibold text-[var(--color-text-primary)]">
                          Send Bill PDF
                        </span>
                        <span className="text-[11px] leading-tight text-[var(--color-text-secondary)]">
                          Attach the generated invoice PDF to the WhatsApp message.
                        </span>
                      </div>
                    </label>
                  </div>

                  <Button
                    fullWidth
                    type="button"
                    isLoading={isSubmitting}
                    disabled={!isFormValid || isSubmitting}
                    onClick={handleSubmit}
                    className={cn(
                      !isFormValid && 'opacity-50 cursor-not-allowed bg-gray-300 text-gray-500 shadow-none border-transparent hover:bg-gray-300 hover:text-gray-500'
                    )}
                  >
                    Submit Billing
                  </Button>
                </div>
              </aside>
            </div>
          </div>
        )}

        {/* ── List Tab ── */}
        {activeTab === 'list' && (
          <AppointmentListTab
            salonId={salonId}
            highlightAppointmentId={highlightAppointmentId}
            initialSearch={listSearchSeed}
            onHighlightConsumed={() => {
              setHighlightAppointmentId(null);
              setListSearchSeed('');
            }}
          />
        )}

        {/* Out of Stock Confirmation Modal */}
        <Modal open={showOosConfirmModal} onClose={() => setShowOosConfirmModal(false)}>
          <ModalHeader>
            Confirm Out of Stock Sale
          </ModalHeader>
          <ModalBody>
            <div className="space-y-4">
              <p className="text-sm text-gray-600">
                The following products are currently marked as **Out of Stock**:
              </p>
              <ul className="list-inside list-disc space-y-1 text-sm font-semibold text-red-600">
                {oosProductsToConfirm.map((name, index) => (
                  <li key={index}>{name}</li>
                ))}
              </ul>
              <p className="text-sm text-gray-500">
                Would you like to proceed with the checkout anyway? The system will record these as out-of-stock sales and adjust the inventory accordingly.
              </p>
            </div>
          </ModalBody>
          <ModalFooter>
            <div className="flex w-full flex-col-reverse justify-end gap-2.5 sm:flex-row sm:gap-3">
              <Button
                variant="outline"
                type="button"
                onClick={() => {
                  setShowOosConfirmModal(false);
                  setPendingSubmitData(null);
                }}
              >
                Cancel
              </Button>
              <Button
                type="button"
                onClick={() => {
                  setShowOosConfirmModal(false);
                  if (pendingSubmitData) {
                    void executeSubmit(pendingSubmitData);
                  }
                }}
              >
                Continue Anyway
              </Button>
            </div>
          </ModalFooter>
        </Modal>
      </div>
    </div>
  );
};

export default Appointments;
