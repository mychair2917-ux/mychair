import React, { useState, useEffect, useMemo, useRef } from 'react';
import { Plus, Trash2, UserPlus } from 'lucide-react';
import { Button, CommonDropdown, Input, Modal, Select } from '../common';
import ModalBody from '../common/Modal/ModalBody';
import ModalFooter from '../common/Modal/ModalFooter';
import ModalHeader from '../common/Modal/ModalHeader';
import { showToast } from '../common/Toast/toastService';
import { getApiErrorMessage } from '../../utils/apiErrors';
import { cn } from '../../utils/cn';
import { toDateTimeInputValue } from '../../utils/utilities';
import { useAppSelector } from '../../redux/hooks';
import { normalizeRole } from '../../config/rbac';
import { ROLES } from '../../constants';
import {
  useUpdateFrontDeskAppointmentMutation,
  useGetAppointmentSalonServicesQuery,
  useGetAppointmentSalonProductsQuery,
  useGetAppointmentStaffQuery,
} from '../../redux/slices/appointments/appointmentsApi';
import type {
  AppointmentListItem,
  AppointmentProductOption,
  PaymentBreakdownItem,
} from '../../redux/slices/appointments/Types';
import {
  EMPTY_SPLIT_AMOUNTS,
  SplitAmountsState,
  SplitPaymentSection,
  splitAmountsFromBreakdown,
  validateSplitPaymentAllocation,
} from '../billing/SplitPaymentSection';

export type ServiceRow = {
  id: string;
  salon_service_id: string;
  service_id: string;
  staff_id: string;
  price: string;
};

export type ProductRow = {
  id: string;
  salon_product_id: string;
  product_id: string;
  staff_id: string;
  price: string;
  quantity: string;
};

export type TipRow = {
  id: string;
  tip_id?: string;
  staff_id: string;
  amount: string;
};

export const paymentMethodOptions = [
  { value: 'CASH', label: 'Cash' },
  { value: 'UPI', label: 'UPI' },
  { value: 'CARD', label: 'Card' },
  { value: 'SPLIT', label: 'Split Payment' },
];

export const paymentStatusOptions = [
  { value: 'PAID', label: 'Paid' },
  { value: 'PENDING', label: 'Pending' },
  { value: 'PARTIALLY_PAID', label: 'Partial' },
];

export function canEditAppointment(role: string | undefined): boolean {
  const normalized = normalizeRole(role);
  return (
    normalized === ROLES.SUPER_ADMIN ||
    normalized === ROLES.SALON_OWNER ||
    normalized === ROLES.SALON_ADMIN ||
    normalized === ROLES.ADMIN ||
    normalized === ROLES.SALON_MANAGER ||
    normalized === 'manager' ||
    normalized === 'salon_manager'
  );
}

export function createRow(staffId: string = ''): ServiceRow {
  return { id: crypto.randomUUID(), salon_service_id: '', service_id: '', staff_id: staffId, price: '' };
}

export function createProductRow(staffId: string = ''): ProductRow {
  return {
    id: crypto.randomUUID(),
    salon_product_id: '',
    product_id: '',
    staff_id: staffId,
    price: '',
    quantity: '1',
  };
}

export function createTipRow(staffId: string = ''): TipRow {
  return {
    id: crypto.randomUUID(),
    staff_id: staffId,
    amount: '',
  };
}

export function isTipRowBlank(row: TipRow): boolean {
  return !row.staff_id && row.amount.trim() === '';
}

export function isTipRowComplete(row: TipRow): boolean {
  const amt = Number(row.amount);
  return Boolean(row.staff_id && row.amount.trim() !== '' && Number.isFinite(amt) && amt > 0);
}

export function hasValidPrice(value: string): boolean {
  return value.trim() !== '' && Number.isFinite(Number(value)) && Number(value) >= 0;
}

export function hasValidQuantity(value: string): boolean {
  const qty = Number(value);
  return value.trim() !== '' && Number.isInteger(qty) && qty >= 1;
}

export function isServiceRowComplete(row: ServiceRow): boolean {
  return Boolean(row.salon_service_id && row.staff_id && hasValidPrice(row.price));
}

export function isServiceRowBlank(row: ServiceRow): boolean {
  return !row.salon_service_id && !row.service_id && !row.staff_id && row.price.trim() === '';
}

export function isProductRowBlank(row: ProductRow): boolean {
  return (
    !row.salon_product_id &&
    !row.product_id &&
    !row.staff_id &&
    row.price.trim() === '' &&
    (row.quantity.trim() === '' || row.quantity.trim() === '1')
  );
}

export function isProductRowComplete(row: ProductRow): boolean {
  return Boolean(
    row.salon_product_id && row.staff_id && hasValidPrice(row.price) && hasValidQuantity(row.quantity)
  );
}

export function productLineTotal(unitPrice: string | number, quantity: string | number): number {
  const price = Number(unitPrice || 0);
  const qty = Math.max(1, Number(quantity || 1));
  return price * qty;
}

export { toDateTimeInputValue } from '../../utils/utilities';

export interface EditAppointmentModalProps {
  open: boolean;
  appointment: AppointmentListItem | null;
  salonId: string;
  onClose: () => void;
  onSuccess: () => void;
}

export const EditAppointmentModal: React.FC<EditAppointmentModalProps> = ({
  open,
  appointment,
  salonId,
  onClose,
  onSuccess,
}) => {
  const [updateAppointment, { isLoading: isUpdating }] = useUpdateFrontDeskAppointmentMutation();

  const { data: servicesData, isLoading: isLoadingSalonServices } = useGetAppointmentSalonServicesQuery(
    { salon_id: salonId },
    { skip: !open || !salonId }
  );
  const { data: productsData, isLoading: isLoadingSalonProducts } = useGetAppointmentSalonProductsQuery(
    { salon_id: salonId },
    { skip: !open || !salonId }
  );
  const { data: staffData } = useGetAppointmentStaffQuery(undefined, { skip: !open || !salonId });

  const services = servicesData?.data ?? [];
  const products = productsData?.data ?? [];
  const staff = staffData?.data ?? [];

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

  const userRole = useAppSelector((state) => state.auth.user?.role);
  const canEdit = canEditAppointment(userRole);

  const [serviceRows, setServiceRows] = useState<ServiceRow[]>([]);
  const [productRows, setProductRows] = useState<ProductRow[]>([]);
  const [tipRows, setTipRows] = useState<TipRow[]>([]);
  const [startDateTime, setStartDateTime] = useState('');
  const [paymentMethod, setPaymentMethod] = useState('CASH');
  const [splitAmounts, setSplitAmounts] = useState<SplitAmountsState>(EMPTY_SPLIT_AMOUNTS);
  const [paymentStatus, setPaymentStatus] = useState('PAID');
  const [paidAmount, setPaidAmount] = useState('');
  const [totalAmount, setTotalAmount] = useState('');
  const [notes, setNotes] = useState('');
  const [invalidServiceRowIds, setInvalidServiceRowIds] = useState<string[]>([]);
  const [invalidProductRowIds, setInvalidProductRowIds] = useState<string[]>([]);
  const [invalidTipRowIds, setInvalidTipRowIds] = useState<string[]>([]);
  const prevCalculatedTotalRef = useRef<number | null>(null);

  // Initialize modal state on open or appointment change
  useEffect(() => {
    if (!open || !appointment) return;

    try {
      const parsedDate = new Date(appointment.start_datetime);
      setStartDateTime(
        isNaN(parsedDate.getTime()) ? toDateTimeInputValue(new Date()) : toDateTimeInputValue(parsedDate)
      );
    } catch {
      setStartDateTime(toDateTimeInputValue(new Date()));
    }

    const rawMethod = (appointment.payment_type || '').trim().toUpperCase();
    const validSingleMethods = ['CASH', 'UPI', 'CARD'];
    const billingPaymentsBreakdown: PaymentBreakdownItem[] = (
      appointment.billing_details?.payments ?? []
    )
      .filter((p) => p.status !== 'FAILED' && p.status !== 'VOIDED' && p.status !== 'CANCELLED')
      .map((p) => ({
        method: p.payment_method,
        amount: Math.max(Number(p.amount || 0) - Number(p.refunded_amount || 0), 0),
      }))
      .filter((p) => p.amount > 0);
    const existingBreakdown: PaymentBreakdownItem[] =
      appointment.payment_breakdown && appointment.payment_breakdown.length > 0
        ? appointment.payment_breakdown
        : billingPaymentsBreakdown;
    const isExistingSplit =
      rawMethod === 'SPLIT' ||
      Boolean(appointment.is_split_payment) ||
      existingBreakdown.length > 1;
    const fallbackMethod =
      appointment.payment_methods?.find((m) => validSingleMethods.includes(m.toUpperCase()))?.toUpperCase() ||
      'CASH';
    setPaymentMethod(
      isExistingSplit ? 'SPLIT' : validSingleMethods.includes(rawMethod) ? rawMethod : fallbackMethod
    );
    setSplitAmounts(
      isExistingSplit
        ? splitAmountsFromBreakdown(existingBreakdown, appointment.payment_type, appointment.paid_amount)
        : EMPTY_SPLIT_AMOUNTS
    );

    const rawStatus = (appointment.payment_status || 'PAID').trim().toUpperCase();
    setPaymentStatus(
      rawStatus === 'PENDING' || rawStatus === 'PARTIALLY_PAID' ? rawStatus : 'PAID'
    );
    setPaidAmount(
      appointment.paid_amount != null && Number(appointment.paid_amount) > 0
        ? String(appointment.paid_amount)
        : ''
    );
    setNotes(appointment.notes || '');
    setInvalidServiceRowIds([]);
    setInvalidProductRowIds([]);

    const fullServices =
      appointment.all_services && appointment.all_services.length > 0
        ? appointment.all_services
        : appointment.services ?? [];

    const defaultStaffId = appointment.staff_user_id || appointment.staff_id || (staff[0]?.id ?? '');

    const initialServiceRows: ServiceRow[] =
      fullServices && fullServices.length > 0
        ? fullServices.map((s) => {
            const matched = services.find(
              (item) =>
                (s.salon_service_id && item.salon_service_id === s.salon_service_id) ||
                item.service_id === s.service_id ||
                item.salon_service_id === s.service_id ||
                item.service_name.toLowerCase() === (s.name || '').toLowerCase()
            );
            return {
              id: crypto.randomUUID(),
              salon_service_id: matched ? matched.salon_service_id : s.salon_service_id || s.service_id || '',
              service_id: matched?.service_id || s.service_id || '',
              staff_id: s.staff_user_id || s.staff_id || defaultStaffId,
              price: String(s.price),
            };
          })
        : [];
    setServiceRows(initialServiceRows);

    const fullProducts =
      appointment.all_products && appointment.all_products.length > 0
        ? appointment.all_products
        : appointment.products ?? [];

    const initialProductRows: ProductRow[] =
      fullProducts && fullProducts.length > 0
        ? fullProducts.map((p) => {
            const prodNameLower = (p.name || '').trim().toLowerCase();
            const matched = products.find(
              (item) =>
                (p.salon_product_id && item.salon_product_id === p.salon_product_id) ||
                item.product_id === p.product_id ||
                item.salon_product_id === p.product_id ||
                item.product_name.toLowerCase() === prodNameLower ||
                (item.brand_name &&
                  `${item.product_name} (${item.brand_name})`.toLowerCase() === prodNameLower)
            );
            return {
              id: crypto.randomUUID(),
              salon_product_id: matched ? matched.salon_product_id : p.salon_product_id || p.product_id || '',
              product_id: matched?.product_id || p.product_id || '',
              staff_id: p.staff_user_id || p.staff_id || defaultStaffId,
              quantity: String(p.quantity || 1),
              price: String(p.price),
            };
          })
        : [];
    setProductRows(initialProductRows);

    const initialTipRows: TipRow[] =
      appointment.tips && appointment.tips.length > 0
        ? appointment.tips.map((t) => ({
            id: crypto.randomUUID(),
            tip_id: t.tip_id || undefined,
            staff_id: t.staff_id || '',
            amount: String(Number(t.amount || 0)),
          }))
        : [];
    setTipRows(initialTipRows);
    setInvalidTipRowIds([]);

    const initialCalcTotal =
      initialServiceRows.reduce((sum, row) => sum + Number(row.price || 0), 0) +
      initialProductRows.reduce((sum, row) => sum + productLineTotal(row.price, row.quantity), 0) +
      initialTipRows.reduce((sum, row) => sum + Math.max(0, Number(row.amount || 0)), 0);
    prevCalculatedTotalRef.current = initialCalcTotal;
    setTotalAmount(
      appointment.total_price != null ? String(appointment.total_price) : String(initialCalcTotal)
    );
  }, [open, appointment]);

  // Backfill staff_id when staff options finish loading if any row is missing staff
  useEffect(() => {
    if (!staff || staff.length === 0) return;
    const fallbackStaffId = staff[0].id;

    setServiceRows((prev) =>
      prev.map((r) => (!r.staff_id ? { ...r, staff_id: fallbackStaffId } : r))
    );
    setProductRows((prev) =>
      prev.map((r) => (!r.staff_id ? { ...r, staff_id: fallbackStaffId } : r))
    );
  }, [staff]);

  // Backfill service options matching if services finished loading
  useEffect(() => {
    if (!services || services.length === 0) return;
    setServiceRows((prev) =>
      prev.map((r) => {
        if (r.salon_service_id && !r.service_id) {
          const matched = services.find((s) => s.salon_service_id === r.salon_service_id);
          if (matched?.service_id) return { ...r, service_id: matched.service_id };
        } else if (!r.salon_service_id && r.service_id) {
          const matched = services.find(
            (s) => s.service_id === r.service_id || s.salon_service_id === r.service_id
          );
          if (matched) return { ...r, salon_service_id: matched.salon_service_id };
        }
        return r;
      })
    );
  }, [services]);

  // Backfill product options matching if products finished loading
  useEffect(() => {
    if (!products || products.length === 0) return;
    setProductRows((prev) =>
      prev.map((r) => {
        const matched = products.find(
          (p) =>
            (r.salon_product_id && p.salon_product_id === r.salon_product_id) ||
            (r.product_id && (p.product_id === r.product_id || p.salon_product_id === r.product_id)) ||
            (r.salon_product_id && p.product_id === r.salon_product_id)
        );
        if (!matched) return r;
        if (
          r.salon_product_id === matched.salon_product_id &&
          r.product_id === (matched.product_id ?? '')
        ) {
          return r;
        }
        return {
          ...r,
          salon_product_id: matched.salon_product_id,
          product_id: matched.product_id ?? r.product_id,
        };
      })
    );
  }, [products]);

  const tipsTotal = useMemo(
    () =>
      tipRows.reduce((sum, row) => {
        const amt = Number(row.amount || 0);
        return amt > 0 && Number.isFinite(amt) ? sum + amt : sum;
      }, 0),
    [tipRows]
  );

  const calculatedTotal = useMemo(
    () =>
      serviceRows.reduce((sum, row) => sum + Number(row.price || 0), 0) +
      productRows.reduce((sum, row) => sum + productLineTotal(row.price, row.quantity), 0) +
      tipsTotal,
    [productRows, serviceRows, tipsTotal]
  );

  useEffect(() => {
    if (!open) return;
    if (prevCalculatedTotalRef.current === null || prevCalculatedTotalRef.current === calculatedTotal) {
      prevCalculatedTotalRef.current = calculatedTotal;
      return;
    }
    prevCalculatedTotalRef.current = calculatedTotal;
    setTotalAmount(String(calculatedTotal));
  }, [open, calculatedTotal]);

  const updateServiceRow = (rowId: string, field: keyof ServiceRow, value: string) => {
    setInvalidServiceRowIds((ids) => ids.filter((id) => id !== rowId));
    setServiceRows((rows) =>
      rows.map((row) => {
        if (row.id !== rowId) return row;
        if (field === 'salon_service_id') {
          const selectedService = services.find((service) => service.salon_service_id === value);
          const price = selectedService ? String(selectedService.price) : row.price;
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

  const lastAddSameStaffTimeRef = useRef<number>(0);

  const handleAddSameStaffService = (currentRow: ServiceRow) => {
    const now = Date.now();
    if (now - lastAddSameStaffTimeRef.current < 300) return;
    lastAddSameStaffTimeRef.current = now;

    const staffToCarry = currentRow.staff_id || staff[0]?.id || '';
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

  const handleSubmit = async () => {
    if (!appointment) return;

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

    if (invalidServiceIds.length > 0 || invalidProductIds.length > 0 || invalidTipIds.length > 0) {
      showToast('warning', 'Please complete or remove highlighted service, product, or tip rows.');
      return;
    }

    if (!serviceRowsToSubmit.length && !productRowsToSubmit.length) {
      showToast('warning', 'Please add at least one service or product');
      return;
    }

    const finalTotal = Number(totalAmount || calculatedTotal);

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

    const payload = {
      id: appointment.id,
      salon_id: salonId,
      customer_id: appointment.customer_id,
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
      booking_source: appointment.booking_source || 'WALK_IN',
      notes: notes.trim() || undefined,
    };

    try {
      const response = await updateAppointment(payload).unwrap();
      if (response.success) {
        showToast('success', response.message || 'Billing updated successfully');
        onSuccess();
        onClose();
      }
    } catch (err: unknown) {
      showToast('error', getApiErrorMessage(err, 'Failed to update billing'));
    }
  };

  if (!appointment || !canEdit) return null;

  return (
    <Modal open={open} onClose={onClose} size="lg">
      <ModalHeader>
        <div>
          <h2 className="text-xl font-semibold text-gray-900">Edit Billing</h2>
          <p className="mt-1 text-sm font-normal text-gray-500">
            {appointment.customer_name} · {appointment.customer_phone || ''}
          </p>
        </div>
      </ModalHeader>
      <ModalBody className="space-y-4 max-h-[75vh] overflow-y-auto">
        {/* Date & Time */}
        <div>
          <label className="mb-1 block text-xs font-medium text-gray-600">Start Time</label>
          <Input
            type="datetime-local"
            value={startDateTime}
            onChange={(event: React.ChangeEvent<HTMLInputElement>) => setStartDateTime(event.target.value)}
          />
        </div>

        {/* Services Section */}
        <div>
          <div className="mb-2 flex items-center justify-between">
            <label className="text-xs font-semibold text-gray-700">Services</label>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              icon={<Plus className="h-3.5 w-3.5" />}
              onClick={() => setServiceRows((rows) => [...rows, createRow(staff[0]?.id ?? '')])}
            >
              Add Service
            </Button>
          </div>
          <div className="space-y-2">
            {serviceRows.length === 0 ? (
              <p className="text-xs text-gray-400 italic">No services added.</p>
            ) : (
              serviceRows.map((row) => {
                const isInvalid = invalidServiceRowIds.includes(row.id);
                return (
                  <div
                    key={row.id}
                    className={cn(
                      'grid gap-2 rounded-xl border p-2.5 md:grid-cols-[1fr_1fr_110px_auto]',
                      isInvalid ? 'border-red-300 bg-red-50/70' : 'border-gray-100 bg-gray-50'
                    )}
                  >
                    <CommonDropdown
                      value={row.salon_service_id}
                      onChange={(value: string | string[]) =>
                        updateServiceRow(row.id, 'salon_service_id', Array.isArray(value) ? value[0] || '' : value)
                      }
                      options={serviceOptions}
                      placeholder="Search service"
                      searchable
                      loading={isLoadingSalonServices}
                    />
                    <Select
                      value={row.staff_id}
                      onChange={(event: React.ChangeEvent<HTMLSelectElement>) => updateServiceRow(row.id, 'staff_id', event.target.value)}
                      options={staffOptions}
                      placeholder="Service By"
                    />
                    <Input
                      type="number"
                      min="0"
                      placeholder="Price"
                      value={row.price}
                      onChange={(event: React.ChangeEvent<HTMLInputElement>) => updateServiceRow(row.id, 'price', event.target.value)}
                    />
                    <div className="flex items-center justify-end gap-1">
                      <Button
                        type="button"
                        variant="ghost"
                        className="!px-1.5 text-[var(--color-brand-gold-dark)] hover:bg-[var(--color-brand-gold-light)]/20 hover:text-[var(--color-brand-gold-dark)]"
                        title="Add another service for this staff"
                        aria-label="Add another service for this staff"
                        onClick={() => handleAddSameStaffService(row)}
                      >
                        <UserPlus className="h-4 w-4" />
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        className="!px-1.5 text-red-500 hover:text-red-700"
                        title="Remove service"
                        aria-label="Remove service"
                        onClick={() => removeServiceRow(row.id)}
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* Products Section */}
        <div>
          <div className="mb-2 flex items-center justify-between">
            <label className="text-xs font-semibold text-gray-700">Products</label>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              icon={<Plus className="h-3.5 w-3.5" />}
              onClick={() => setProductRows((rows) => [...rows, createProductRow(staff[0]?.id ?? '')])}
            >
              Add Product
            </Button>
          </div>
          <div className="space-y-2">
            {productRows.length === 0 ? (
              <p className="text-xs text-gray-400 italic">No products added.</p>
            ) : (
              productRows.map((row) => {
                const isInvalid = invalidProductRowIds.includes(row.id);
                return (
                  <div
                    key={row.id}
                    className={cn(
                      'grid gap-2 rounded-xl border p-2.5 md:grid-cols-[1.2fr_1fr_70px_100px_36px]',
                      isInvalid ? 'border-red-300 bg-red-50/70' : 'border-gray-100 bg-gray-50'
                    )}
                  >
                    <CommonDropdown
                      value={row.salon_product_id}
                      onChange={(value: string | string[]) =>
                        updateProductRow(row.id, 'salon_product_id', Array.isArray(value) ? value[0] || '' : value)
                      }
                      options={productOptions}
                      placeholder="Search product"
                      searchable
                      loading={isLoadingSalonProducts}
                    />
                    <Select
                      value={row.staff_id}
                      onChange={(event: React.ChangeEvent<HTMLSelectElement>) => updateProductRow(row.id, 'staff_id', event.target.value)}
                      options={staffOptions}
                      placeholder="Sold By"
                    />
                    <Input
                      type="number"
                      min="1"
                      placeholder="Qty"
                      value={row.quantity}
                      onChange={(event: React.ChangeEvent<HTMLInputElement>) => updateProductRow(row.id, 'quantity', event.target.value)}
                    />
                    <Input
                      type="number"
                      min="0"
                      placeholder="Unit price"
                      value={row.price}
                      onChange={(event: React.ChangeEvent<HTMLInputElement>) => updateProductRow(row.id, 'price', event.target.value)}
                    />
                    <Button
                      type="button"
                      variant="ghost"
                      className="!px-1.5 text-red-500 hover:text-red-700"
                      onClick={() => removeProductRow(row.id)}
                    >
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* Tips */}
        <div className="rounded-xl border border-gray-100 bg-gray-50/50 p-3">
          <div className="mb-2 flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-gray-800">Tips</h3>
              <p className="text-[11px] text-gray-500">Optional staff gratuity</p>
            </div>
            <div className="flex items-center gap-3">
              {tipsTotal > 0 && (
                <span className="text-xs font-semibold text-amber-800">
                  Total Tips: ₹{tipsTotal}
                </span>
              )}
              <Button
                type="button"
                variant="outline"
                size="sm"
                icon={<Plus className="h-3.5 w-3.5" />}
                onClick={() => setTipRows((rows) => [...rows, createTipRow()])}
              >
                Add Tip
              </Button>
            </div>
          </div>
          <div className="space-y-2">
            {tipRows.length === 0 ? (
              <p className="text-xs text-gray-400">No tips added.</p>
            ) : (
              tipRows.map((row) => {
                const isInvalid = invalidTipRowIds.includes(row.id);
                return (
                  <div
                    key={row.id}
                    className={cn(
                      'grid gap-2 rounded-lg border bg-white p-2 md:grid-cols-[1fr_140px_36px]',
                      isInvalid ? 'border-red-300 bg-red-50/40' : 'border-gray-200'
                    )}
                  >
                    <Select
                      value={row.staff_id}
                      onChange={(event: React.ChangeEvent<HTMLSelectElement>) =>
                        updateTipRow(row.id, 'staff_id', event.target.value)
                      }
                      options={staffOptions}
                      placeholder="Select staff"
                    />
                    <Input
                      type="number"
                      min="0.01"
                      step="0.01"
                      placeholder="Tip ₹"
                      value={row.amount}
                      onChange={(event: React.ChangeEvent<HTMLInputElement>) =>
                        updateTipRow(row.id, 'amount', event.target.value)
                      }
                    />
                    <Button
                      type="button"
                      variant="ghost"
                      className="!px-1.5 text-red-500 hover:text-red-700"
                      onClick={() => removeTipRow(row.id)}
                    >
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* Payment & Amount Details */}
        <div className="grid gap-3 md:grid-cols-2">
          <div>
            <label className="mb-1 block text-xs font-medium text-gray-600">Payment Method</label>
            <Select
              value={paymentMethod}
              onChange={(event: React.ChangeEvent<HTMLSelectElement>) => {
                const nextMethod = event.target.value;
                setPaymentMethod(nextMethod);
                if (nextMethod !== 'SPLIT') {
                  setSplitAmounts(EMPTY_SPLIT_AMOUNTS);
                }
              }}
              options={paymentMethodOptions}
              placeholder="Payment method"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-gray-600">Payment Status</label>
            <Select
              value={paymentStatus}
              onChange={(event: React.ChangeEvent<HTMLSelectElement>) => {
                setPaymentStatus(event.target.value);
                if (event.target.value !== 'PARTIALLY_PAID') setPaidAmount('');
              }}
              options={paymentStatusOptions}
              placeholder="Payment status"
            />
          </div>
        </div>

        <div className="grid gap-3 md:grid-cols-2">
          <div>
            <label className="mb-1 block text-xs font-medium text-gray-600">Total Amount (₹)</label>
            <Input
              type="number"
              min="0"
              placeholder={String(calculatedTotal)}
              value={totalAmount}
              onChange={(event: React.ChangeEvent<HTMLInputElement>) => setTotalAmount(event.target.value)}
            />
            <p className="mt-1 text-xs text-gray-500">
              Calculated: ₹{calculatedTotal}
              {tipsTotal > 0 ? ` (incl. ₹${tipsTotal} tips)` : ''}
            </p>
          </div>
          {paymentMethod !== 'SPLIT' && paymentStatus === 'PARTIALLY_PAID' && (
            <div>
              <label className="mb-1 block text-xs font-medium text-gray-600">Paid Amount (₹)</label>
              <Input
                type="number"
                min="0"
                placeholder="Enter paid amount"
                value={paidAmount}
                onChange={(event: React.ChangeEvent<HTMLInputElement>) => setPaidAmount(event.target.value)}
              />
            </div>
          )}
        </div>

        {paymentMethod === 'SPLIT' && paymentStatus !== 'PENDING' && (
          <SplitPaymentSection
            billTotal={Number(totalAmount || calculatedTotal)}
            amounts={splitAmounts}
            onChange={(next) => {
              setSplitAmounts(next);
              const totalVal = Number(totalAmount || calculatedTotal);
              const splitCheck = validateSplitPaymentAllocation(next, totalVal, paymentStatus);
              if (paymentStatus === 'PARTIALLY_PAID') {
                setPaidAmount(splitCheck.allocatedTotal > 0 ? String(splitCheck.allocatedTotal) : '');
              }
            }}
            paymentStatus={paymentStatus}
            compact
          />
        )}

        {/* Notes */}
        <div>
          <label className="mb-1 block text-xs font-medium text-gray-600">Notes</label>
          <textarea
            className="w-full rounded-xl border border-gray-200 p-2.5 text-sm outline-none focus:ring-2 focus:ring-[var(--color-brand-gold)]"
            rows={2}
            placeholder="Notes..."
            value={notes}
            onChange={(event: React.ChangeEvent<HTMLTextAreaElement>) => setNotes(event.target.value)}
          />
        </div>
      </ModalBody>
      <ModalFooter>
        <div className="flex justify-end gap-2">
          <Button variant="outline" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="button"
            isLoading={isUpdating}
            disabled={isUpdating}
            onClick={handleSubmit}
          >
            Save Changes
          </Button>
        </div>
      </ModalFooter>
    </Modal>
  );
};
