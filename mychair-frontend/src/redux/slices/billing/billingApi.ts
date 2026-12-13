import { HTTP_METHODS } from '../../../constants';
import { API_PATHS } from '../api/apiPaths';
import { baseApi } from '../api/baseApi';
import { ApiResponse } from '../api/Types';
import {
  BillDetail,
  BillListParams,
  BulkBillingBatchSummary,
  EditBulkRowPayload,
  PaginatedBillData,
  PaginatedBulkBatches,
  PaginatedTipAdjustments,
  PaginatedTipLedger,
  PaginatedTipPayouts,
  RecordTipPayoutPayload,
  RefundPaymentPayload,
  RefundPaymentRecord,
  StaffTipRecord,
  StaffTipSummaryRow,
  TipAdjustmentRecord,
  TipPayoutRecord,
  TipQueryParams,
  TipSummary,
} from './Types';

export const billingApi = baseApi.injectEndpoints({
  endpoints: (builder) => ({
    listBills: builder.query<ApiResponse<PaginatedBillData>, BillListParams>({
      query: (params) => {
        const queryParams: Record<string, string | number> = {
          salon_id: params.salon_id,
        };
        if (params.page) queryParams.page = params.page;
        if (params.limit) queryParams.limit = params.limit;
        if (params.payment_status) queryParams.payment_status = params.payment_status;
        if (params.bill_status) queryParams.bill_status = params.bill_status;
        if (params.payment_method) queryParams.payment_method = params.payment_method;
        if (params.staff_id) queryParams.staff_id = params.staff_id;
        if (params.staff_name) queryParams.staff_name = params.staff_name;
        if (params.branch_id) queryParams.branch_id = params.branch_id;
        if (params.startDate) queryParams.startDate = params.startDate;
        if (params.endDate) queryParams.endDate = params.endDate;
        if (params.month !== undefined && params.month !== null) queryParams.month = params.month;
        if (params.year !== undefined && params.year !== null) queryParams.year = params.year;
        if (params.search) queryParams.search = params.search;
        return {
          url: API_PATHS.BILLING.BILLS,
          method: HTTP_METHODS.GET,
          params: queryParams,
        };
      },
      providesTags: ['Bills'],
    }),
    getBillingHistory: builder.query<ApiResponse<PaginatedBillData>, BillListParams>({
      query: (params) => {
        const queryParams: Record<string, string | number> = {
          salon_id: params.salon_id,
        };
        if (params.page) queryParams.page = params.page;
        if (params.limit) queryParams.limit = params.limit;
        if (params.payment_status) queryParams.payment_status = params.payment_status;
        if (params.bill_status) queryParams.bill_status = params.bill_status;
        if (params.payment_method) queryParams.payment_method = params.payment_method;
        if (params.staff_id) queryParams.staff_id = params.staff_id;
        if (params.staff_name) queryParams.staff_name = params.staff_name;
        if (params.branch_id) queryParams.branch_id = params.branch_id;
        if (params.startDate) queryParams.startDate = params.startDate;
        if (params.endDate) queryParams.endDate = params.endDate;
        if (params.month !== undefined && params.month !== null) queryParams.month = params.month;
        if (params.year !== undefined && params.year !== null) queryParams.year = params.year;
        if (params.search) queryParams.search = params.search;
        return {
          url: API_PATHS.BILLING.HISTORY,
          method: HTTP_METHODS.GET,
          params: queryParams,
        };
      },
      providesTags: ['Bills'],
    }),
    getBillDetail: builder.query<ApiResponse<BillDetail>, string>({
      query: (billId) => ({
        url: API_PATHS.BILLING.BILL_DETAIL(billId),
        method: HTTP_METHODS.GET,
      }),
      providesTags: (_result, _error, billId) => ['Bills', { type: 'Bills', id: billId }],
    }),
    validateBulkUpload: builder.mutation<ApiResponse<BulkBillingBatchSummary>, FormData>({
      query: (formData) => ({
        url: API_PATHS.BILLING.BULK_VALIDATE,
        method: HTTP_METHODS.POST,
        body: formData,
      }),
    }),
    confirmBulkUpload: builder.mutation<
      ApiResponse<BulkBillingBatchSummary>,
      {
        batch_id: string;
        salon_id: string;
        staff_mappings?: Record<string, string>;
        deduct_inventory?: boolean;
      }
    >({
      query: (payload) => ({
        url: API_PATHS.BILLING.BULK_CONFIRM,
        method: HTTP_METHODS.POST,
        body: payload,
      }),
      invalidatesTags: ['Bills', 'Appointments', 'Dashboard', 'MyEarnings', 'Payroll', 'PayrollHistory'],
    }),
    listBulkBatches: builder.query<
      ApiResponse<PaginatedBulkBatches>,
      { salon_id: string; page?: number; limit?: number }
    >({
      query: ({ salon_id, page = 1, limit = 10 }) => ({
        url: API_PATHS.BILLING.BULK_BATCHES,
        method: HTTP_METHODS.GET,
        params: { salon_id, page, limit },
      }),
    }),
    getBulkBatchDetail: builder.query<
      ApiResponse<BulkBillingBatchSummary>,
      { batch_id: string; salon_id: string }
    >({
      query: ({ batch_id, salon_id }) => ({
        url: API_PATHS.BILLING.BULK_BATCH_DETAIL(batch_id),
        method: HTTP_METHODS.GET,
        params: { salon_id },
      }),
    }),
    downloadServiceTemplate: builder.query<Blob, { salon_id?: string } | void>({
      query: (arg) => ({
        url: API_PATHS.BILLING.BULK_TEMPLATE_SERVICE,
        method: HTTP_METHODS.GET,
        params: arg?.salon_id ? { salon_id: arg.salon_id } : undefined,
        responseHandler: (response: Response) => response.blob(),
      }),
    }),
    downloadProductTemplate: builder.query<Blob, { salon_id?: string } | void>({
      query: (arg) => ({
        url: API_PATHS.BILLING.BULK_TEMPLATE_PRODUCT,
        method: HTTP_METHODS.GET,
        params: arg?.salon_id ? { salon_id: arg.salon_id } : undefined,
        responseHandler: (response: Response) => response.blob(),
      }),
    }),
    downloadFailedRecords: builder.query<Blob, { batch_id: string; salon_id: string }>({
      query: ({ batch_id, salon_id }) => ({
        url: API_PATHS.BILLING.BULK_FAILED_RECORDS(batch_id),
        method: HTTP_METHODS.GET,
        params: { salon_id },
        responseHandler: (response: Response) => response.blob(),
      }),
    }),
    downloadBatchSummary: builder.query<Blob, { batch_id: string; salon_id: string }>({
      query: ({ batch_id, salon_id }) => ({
        url: API_PATHS.BILLING.BULK_SUMMARY(batch_id),
        method: HTTP_METHODS.GET,
        params: { salon_id },
        responseHandler: (response: Response) => response.blob(),
      }),
    }),
    downloadGeneratedClientIds: builder.query<Blob, { batch_id: string; salon_id: string }>({
      query: ({ batch_id, salon_id }) => ({
        url: API_PATHS.BILLING.BULK_GENERATED_CLIENT_IDS(batch_id),
        method: HTTP_METHODS.GET,
        params: { salon_id },
        responseHandler: (response: Response) => response.blob(),
      }),
    }),
    editBulkRow: builder.mutation<
      ApiResponse<BulkBillingBatchSummary>,
      { batch_id: string; excel_row: number; salon_id: string; data: EditBulkRowPayload }
    >({
      query: ({ batch_id, excel_row, salon_id, data }) => ({
        url: API_PATHS.BILLING.BULK_EDIT_ROW(batch_id, excel_row),
        method: HTTP_METHODS.PUT,
        params: { salon_id },
        body: data,
      }),
    }),
    getTipsSummary: builder.query<ApiResponse<TipSummary>, TipQueryParams | void>({
      query: (params) => ({
        url: API_PATHS.BILLING.TIPS_SUMMARY,
        method: HTTP_METHODS.GET,
        params: params ?? undefined,
      }),
      providesTags: ['Tips'],
    }),
    getStaffTipsSummary: builder.query<ApiResponse<StaffTipSummaryRow[]>, TipQueryParams | void>({
      query: (params) => ({
        url: API_PATHS.BILLING.TIPS_STAFF_SUMMARY,
        method: HTTP_METHODS.GET,
        params: params ?? undefined,
      }),
      providesTags: ['Tips', 'TipPayouts'],
    }),
    listTipsLedger: builder.query<ApiResponse<PaginatedTipLedger>, TipQueryParams | void>({
      query: (params) => ({
        url: API_PATHS.BILLING.TIPS_LEDGER,
        method: HTTP_METHODS.GET,
        params: params ?? undefined,
      }),
      providesTags: ['Tips', 'TipPayouts'],
    }),
    getInvoiceTips: builder.query<
      ApiResponse<{ invoice_id: string; items: StaffTipRecord[]; adjustments: TipAdjustmentRecord[] }>,
      string
    >({
      query: (invoiceId) => ({
        url: API_PATHS.BILLING.TIPS_BY_INVOICE(invoiceId),
        method: HTTP_METHODS.GET,
      }),
      providesTags: ['Tips'],
    }),
    recordTipPayout: builder.mutation<ApiResponse<TipPayoutRecord>, RecordTipPayoutPayload>({
      query: (body) => ({
        url: API_PATHS.BILLING.TIPS_PAYOUTS,
        method: HTTP_METHODS.POST,
        body,
      }),
      invalidatesTags: ['Tips', 'TipPayouts', 'MyEarnings'],
    }),
    listTipPayouts: builder.query<ApiResponse<PaginatedTipPayouts>, TipQueryParams | void>({
      query: (params) => ({
        url: API_PATHS.BILLING.TIPS_PAYOUTS,
        method: HTTP_METHODS.GET,
        params: params ?? undefined,
      }),
      providesTags: ['TipPayouts'],
    }),
    listTipAdjustments: builder.query<
      ApiResponse<PaginatedTipAdjustments>,
      { salon_id?: string; staff_id?: string; status?: string; page?: number; limit?: number } | void
    >({
      query: (params) => ({
        url: API_PATHS.BILLING.TIPS_ADJUSTMENTS,
        method: HTTP_METHODS.GET,
        params: params ?? undefined,
      }),
      providesTags: ['Tips', 'TipPayouts'],
    }),
    settleTipAdjustment: builder.mutation<
      ApiResponse<TipAdjustmentRecord>,
      { adjustmentId: string; settlement_note?: string }
    >({
      query: ({ adjustmentId, settlement_note }) => ({
        url: API_PATHS.BILLING.TIPS_ADJUSTMENT_SETTLE(adjustmentId),
        method: HTTP_METHODS.POST,
        body: settlement_note ? { settlement_note } : {},
      }),
      invalidatesTags: ['Tips', 'TipPayouts', 'MyEarnings'],
    }),
    recordRefund: builder.mutation<RefundPaymentRecord, RefundPaymentPayload>({
      query: ({ payment_id, amount, reason, idempotency_key }) => ({
        url: API_PATHS.BILLING.PAYMENT_REFUND(payment_id),
        method: HTTP_METHODS.POST,
        body: {
          amount,
          ...(reason ? { reason } : {}),
          idempotency_key: (idempotency_key || '').trim() || createRefundIdempotencyKey(payment_id),
        },
      }),
      invalidatesTags: [
        'Bills',
        'Appointments',
        'Dashboard',
        'CustomerAnalytics',
        'Customers',
        'Tips',
        'TipPayouts',
        'MyEarnings',
      ],
    }),
  }),
});

export const createRefundIdempotencyKey = (paymentId: string): string => {
  const rand =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  return `refund-${paymentId}-${rand}`;
};

export const {
  useListBillsQuery,
  useLazyListBillsQuery,
  useGetBillingHistoryQuery,
  useLazyGetBillingHistoryQuery,
  useLazyGetBillDetailQuery,
  useRecordRefundMutation,
  useValidateBulkUploadMutation,
  useConfirmBulkUploadMutation,
  useListBulkBatchesQuery,
  useGetBulkBatchDetailQuery,
  useLazyDownloadServiceTemplateQuery,
  useLazyDownloadProductTemplateQuery,
  useLazyDownloadFailedRecordsQuery,
  useLazyDownloadBatchSummaryQuery,
  useLazyDownloadGeneratedClientIdsQuery,
  useEditBulkRowMutation,
  useGetTipsSummaryQuery,
  useGetStaffTipsSummaryQuery,
  useListTipsLedgerQuery,
  useGetInvoiceTipsQuery,
  useRecordTipPayoutMutation,
  useListTipPayoutsQuery,
  useListTipAdjustmentsQuery,
  useSettleTipAdjustmentMutation,
} = billingApi;


