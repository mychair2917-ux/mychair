import { HTTP_METHODS } from '../../../constants';
import { API_PATHS } from '../api/apiPaths';
import { baseApi } from '../api/baseApi';
import { ApiResponse } from '../api/Types';
import {
  AppointmentClient,
  AppointmentClientHistoryParams,
  AppointmentListItem,
  AppointmentProductOption,
  AppointmentSalonProductsParams,
  AppointmentSalonServicesParams,
  AppointmentListParams,
  AppointmentServiceOption,
  AppointmentStaffOption,
  BillByAppointmentParams,
  CheckClientPhoneParams,
  CreateAppointmentClientRequest,
  CreateFrontDeskAppointmentRequest,
  PaginatedAppointmentData,
  PhoneAvailability,
  QuickAppointmentRequest,
  SearchClientsParams,
  TodayAppointmentsData,
  TodayAppointmentsParams,
  UpdateAppointmentPaymentRequest,
} from './Types';
import type { BillDetail } from '../billing/Types';

export const appointmentsApi = baseApi.injectEndpoints({
  endpoints: (builder) => ({
    getRegisterTodayAppointments: builder.query<ApiResponse<TodayAppointmentsData>, TodayAppointmentsParams>({
      query: (params) => ({
        url: API_PATHS.APPOINTMENTS.REGISTER_TODAY,
        method: HTTP_METHODS.GET,
        params,
      }),
      providesTags: ['Appointments'],
    }),
    createQuickAppointment: builder.mutation<ApiResponse<any>, QuickAppointmentRequest>({
      query: (body) => ({
        url: API_PATHS.APPOINTMENTS.CREATE_QUICK,
        method: HTTP_METHODS.POST,
        body,
      }),
      invalidatesTags: ['Appointments', 'Dashboard', 'MyEarnings', 'Bills', 'Payroll', 'PayrollHistory'],
    }),
    getTodayAppointments: builder.query<ApiResponse<AppointmentListItem[]>, TodayAppointmentsParams>({
      query: (params) => ({
        url: API_PATHS.APPOINTMENTS.TODAY,
        method: HTTP_METHODS.GET,
        params,
      }),
      providesTags: ['Appointments'],
    }),
    searchAppointmentClients: builder.query<ApiResponse<AppointmentClient[]>, SearchClientsParams>({
      query: (params) => ({
        url: API_PATHS.APPOINTMENTS.CLIENTS,
        method: HTTP_METHODS.GET,
        params,
      }),
      providesTags: ['AppointmentClients'],
    }),
    checkAppointmentClientPhone: builder.query<
      ApiResponse<PhoneAvailability>,
      CheckClientPhoneParams
    >({
      query: ({ phone }) => ({
        url: API_PATHS.APPOINTMENTS.CLIENTS_CHECK_PHONE,
        method: HTTP_METHODS.GET,
        params: { phone },
      }),
    }),
    createAppointmentClient: builder.mutation<
      ApiResponse<AppointmentClient>,
      CreateAppointmentClientRequest
    >({
      query: (body) => ({
        url: API_PATHS.APPOINTMENTS.CLIENTS,
        method: HTTP_METHODS.POST,
        body,
      }),
      invalidatesTags: ['AppointmentClients'],
    }),
    getAppointmentClientHistory: builder.query<ApiResponse<AppointmentListItem[]>, AppointmentClientHistoryParams>({
      query: ({ id, salon_id }) => ({
        url: API_PATHS.APPOINTMENTS.CLIENT_HISTORY(id),
        method: HTTP_METHODS.GET,
        params: salon_id ? { salon_id } : undefined,
      }),
      providesTags: (_result, _error, { id }) => ['Appointments', { type: 'Appointments', id }],
    }),
    getAppointmentSalonServices: builder.query<
      ApiResponse<AppointmentServiceOption[]>,
      AppointmentSalonServicesParams
    >({
      query: (params) => ({
        url: API_PATHS.APPOINTMENTS.SALON_SERVICES,
        method: HTTP_METHODS.GET,
        params,
      }),
    }),
    getAppointmentSalonProducts: builder.query<
      ApiResponse<AppointmentProductOption[]>,
      AppointmentSalonProductsParams
    >({
      query: (params) => ({
        url: API_PATHS.APPOINTMENTS.SALON_PRODUCTS,
        method: HTTP_METHODS.GET,
        params,
      }),
    }),
    getAppointmentStaff: builder.query<ApiResponse<AppointmentStaffOption[]>, void>({
      query: () => ({
        url: API_PATHS.APPOINTMENTS.STAFF,
        method: HTTP_METHODS.GET,
      }),
    }),
    createFrontDeskAppointment: builder.mutation<
      ApiResponse<AppointmentListItem>,
      CreateFrontDeskAppointmentRequest
    >({
      query: (body) => ({
        url: API_PATHS.APPOINTMENTS.CREATE_FRONTDESK,
        method: HTTP_METHODS.POST,
        body,
      }),
      invalidatesTags: [
        'Appointments',
        'Bills',
        'Inventory',
        'Dashboard',
        'Notifications',
        'CustomerAnalytics',
        'Customers',
        'Tips',
        'MyEarnings',
        'Payroll',
        'PayrollHistory',
      ],
    }),
    updateFrontDeskAppointment: builder.mutation<
      ApiResponse<AppointmentListItem>,
      { id: string } & CreateFrontDeskAppointmentRequest
    >({
      query: ({ id, ...body }) => ({
        url: API_PATHS.APPOINTMENTS.UPDATE(id),
        method: HTTP_METHODS.PUT,
        body,
      }),
      invalidatesTags: [
        'Appointments',
        'Bills',
        'Inventory',
        'Dashboard',
        'Notifications',
        'CustomerAnalytics',
        'Customers',
        'Tips',
        'MyEarnings',
        'Payroll',
        'PayrollHistory',
      ],
    }),
    updateAppointmentPayment: builder.mutation<
      ApiResponse<AppointmentListItem>,
      UpdateAppointmentPaymentRequest
    >({
      query: ({ id, ...body }) => ({
        url: API_PATHS.APPOINTMENTS.UPDATE_PAYMENT(id),
        method: HTTP_METHODS.PUT,
        body,
      }),
      invalidatesTags: [
        'Appointments',
        'Bills',
        'Inventory',
        'Dashboard',
        'Notifications',
        'CustomerAnalytics',
        'Customers',
        'Tips',
        'MyEarnings',
        'Payroll',
        'PayrollHistory',
      ],
    }),
    listAppointments: builder.query<ApiResponse<PaginatedAppointmentData>, AppointmentListParams>({
      query: (params) => {
        const queryParams: Record<string, string | number> = {
          salon_id: params.salon_id,
        };
        if (params.page) queryParams.page = params.page;
        if (params.limit) queryParams.limit = params.limit;
        if (params.search) queryParams.search = params.search;
        if (params.status) queryParams.status = params.status;
        if (params.payment_status) queryParams.payment_status = params.payment_status;
        if (params.payment_method) queryParams.payment_method = params.payment_method;
        if (params.sort_by) queryParams.sort_by = params.sort_by;
        if (params.sort_order) queryParams.sort_order = params.sort_order;
        if (params.date_from) queryParams.date_from = params.date_from;
        if (params.date_to) queryParams.date_to = params.date_to;
        if (params.month !== undefined && params.month !== null) queryParams.month = params.month;
        if (params.year !== undefined && params.year !== null) queryParams.year = params.year;
        return {
          url: API_PATHS.APPOINTMENTS.LIST,
          method: HTTP_METHODS.GET,
          params: queryParams,
        };
      },
      providesTags: ['Appointments'],
    }),

    getBillByAppointment: builder.query<ApiResponse<BillDetail | null>, BillByAppointmentParams>({
      query: ({ salon_id, appointment_id }) => ({
        url: API_PATHS.BILLING.BILLS,
        method: HTTP_METHODS.GET,
        params: { salon_id, appointment_id, limit: 1 },
      }),
      transformResponse: (response: ApiResponse<{ items: BillDetail[] }>) => {
        const first = response?.data?.items?.[0] ?? null;
        return { ...response, data: first };
      },
      providesTags: ['Bills'],
    }),
    deleteAppointment: builder.mutation<ApiResponse<any>, string>({
      query: (id) => ({
        url: `/api/v1/appointments/${id}`,
        method: HTTP_METHODS.DELETE,
      }),
      invalidatesTags: ['Appointments', 'Dashboard', 'MyEarnings', 'Bills', 'Payroll', 'PayrollHistory'],
    }),
    getAppointmentDetail: builder.query<ApiResponse<AppointmentListItem>, string>({
      query: (id) => ({
        url: API_PATHS.APPOINTMENTS.DETAIL(id),
        method: HTTP_METHODS.GET,
      }),
      providesTags: ['Appointments'],
    }),
    generateAppointmentClientId: builder.query<ApiResponse<{ client_id: string }>, void>({
      query: () => ({
        url: API_PATHS.APPOINTMENTS.CLIENTS_GENERATE_ID,
        method: HTTP_METHODS.GET,
      }),
    }),
  }),
});

export const {
  useGetRegisterTodayAppointmentsQuery,
  useCreateQuickAppointmentMutation,
  useGetTodayAppointmentsQuery,
  useLazySearchAppointmentClientsQuery,
  useLazyCheckAppointmentClientPhoneQuery,
  useLazyGenerateAppointmentClientIdQuery,
  useCreateAppointmentClientMutation,
  useGetAppointmentClientHistoryQuery,
  useGetAppointmentSalonServicesQuery,
  useGetAppointmentSalonProductsQuery,
  useGetAppointmentStaffQuery,
  useCreateFrontDeskAppointmentMutation,
  useUpdateFrontDeskAppointmentMutation,
  useUpdateAppointmentPaymentMutation,
  useListAppointmentsQuery,
  useLazyGetBillByAppointmentQuery,
  useDeleteAppointmentMutation,
  useGetAppointmentDetailQuery,
  useLazyGetAppointmentDetailQuery,
} = appointmentsApi;
