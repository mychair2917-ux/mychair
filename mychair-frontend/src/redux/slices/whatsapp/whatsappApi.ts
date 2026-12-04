import { baseApi } from '../api/baseApi';
import { API_PATHS } from '../api/apiPaths';

export interface WhatsAppAccount {
  id?: string;
  salon_id: string;
  connected?: boolean;
  connection_mode: 'OWN_NUMBER' | 'MYCHAIR_NUMBER' | (string & {});
  connection_type: 'COEXISTENCE' | 'API_ONLY' | 'SHARED_CENTRAL' | (string & {});
  provider: 'fast2sms' | 'meta' | (string & {});
  status:
    | 'CONNECTED'
    | 'DISCONNECTED'
    | 'ERROR'
    | 'FAILED'
    | 'PENDING'
    | 'AUTHORIZED'
    | 'VERIFICATION_REQUIRED'
    | 'COEXISTENCE_REQUIRED'
    | 'PHONE_SETUP_REQUIRED'
    | 'PHONE_SELECTION_REQUIRED'
    | (string & {});
  connection_status:
    | 'ACTIVE'
    | 'MIGRATION_REQUIRED'
    | 'COEXISTENCE_REQUIRED'
    | 'VERIFICATION_REQUIRED'
    | 'PHONE_SETUP_REQUIRED'
    | 'PHONE_SELECTION_REQUIRED'
    | 'AUTHORIZED'
    | (string & {});
  verification_status?: 'VERIFIED' | 'PENDING' | 'UNVERIFIED' | (string & {});
  coexistence_eligible?: boolean;
  coexistence_status?: string;
  waba_id?: string | null;
  phone_number_id?: string | null;
  business_phone_number?: string | null;
  sender_number?: string | null;
  central_phone_number?: string | null;
  fast2sms_sender_id?: string | null;
  display_name?: string | null;
  quality_rating?: string | null;
  messaging_limit?: string | null;
  last_error?: string | null;
  connected_at?: string | null;
  disconnected_at?: string | null;
  last_synced_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  features: {
    billing_enabled: boolean;
    appointment_confirmations_enabled: boolean;
    appointment_reminders_enabled: boolean;
    birthday_messages_enabled: boolean;
    marketing_enabled: boolean;
  };
  templates: Record<string, string>;
}

export interface WhatsAppConfigResponse {
  app_id?: string | null;
  config_id?: string | null;
  oauth_redirect_uri?: string | null;
  configured: boolean;
  provider?: 'fast2sms' | 'meta' | (string & {});
  coexistence_supported?: boolean;
  central_number_available?: boolean;
  central_phone_number?: string | null;
}

export interface WhatsAppConnectionModePayload {
  salon_id?: string;
  connection_mode: 'OWN_NUMBER' | 'MYCHAIR_NUMBER';
  connection_type?: 'COEXISTENCE' | 'API_ONLY' | 'SHARED_CENTRAL';
  phone_number?: string;
  phone_number_id?: string;
  waba_id?: string;
  fast2sms_sender_id?: string;
  display_name?: string;
  verify_with_provider?: boolean;
}

export interface WhatsAppEmbeddedSignupPayload {
  salon_id?: string;
  code?: string;
  waba_id?: string;
  phone_number_id?: string;
}

export interface WhatsAppConnectPayload {
  salon_id?: string;
  waba_id: string;
  phone_number_id: string;
  business_phone_number: string;
  display_name?: string;
  access_token: string;
  connection_status?: string;
  connection_type?: 'COEXISTENCE' | 'API_ONLY';
  fast2sms_sender_id?: string;
}

export interface WhatsAppSettingsUpdatePayload {
  salon_id?: string;
  features?: Partial<WhatsAppAccount['features']>;
  templates?: Record<string, string>;
}

export interface WhatsAppTestMessagePayload {
  salon_id?: string;
  recipient_phone: string;
}

export interface WhatsAppSendSessionMessagePayload {
  salon_id?: string;
  customer_id?: string;
  recipient_phone: string;
  message_body: string;
}

export interface WhatsAppMessageLogItem {
  id: string;
  salon_id: string;
  customer_id?: string | null;
  customer_name?: string | null;
  phone_number: string;
  direction?: 'OUTBOUND' | 'INBOUND' | (string & {});
  connection_mode?: 'OWN_NUMBER' | 'MYCHAIR_NUMBER' | (string & {});
  sender_type?: 'SALON' | 'PLATFORM' | (string & {});
  sender_number?: string | null;
  message_type: string;
  message_purpose?: string | null;
  message_body?: string | null;
  status: string;
  delivery_status?: string | null;
  template_name?: string | null;
  template_category?: string | null;
  provider_message_id?: string | null;
  wamid?: string | null;
  reference_type?: string | null;
  reference_id?: string | null;
  estimated_cost?: number;
  actual_cost?: number | null;
  currency?: string;
  routing_status?: string | null;
  error_message?: string | null;
  sent_at?: string | null;
  delivered_at?: string | null;
  read_at?: string | null;
  failed_at?: string | null;
  created_at?: string | null;
}

export interface WhatsAppMessageLogsResponse {
  items: WhatsAppMessageLogItem[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface WhatsAppConversationThreadItem {
  id: string;
  salon_id: string;
  customer_id?: string | null;
  customer_name?: string | null;
  customer_phone: string;
  connection_mode: string;
  sender_number?: string | null;
  last_message_purpose?: string | null;
  last_outbound_at?: string | null;
  last_inbound_at?: string | null;
  session_window_expires_at?: string | null;
}

export interface WhatsAppConversationMessagesResponse {
  thread: WhatsAppConversationThreadItem;
  items: WhatsAppMessageLogItem[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface WhatsAppConversationsResponse {
  items: WhatsAppConversationThreadItem[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface WhatsAppUsageCategoryBucket {
  count: number;
  billable: number;
  failed: number;
  estimated_cost: number;
  actual_cost: number;
}

export interface WhatsAppUsageModeBucket {
  count: number;
  sent: number;
  delivered: number;
  failed: number;
  estimated_cost: number;
  actual_cost: number;
}

export interface WhatsAppUsageSummary {
  salon_id?: string;
  connection_mode?: string;
  sender_number?: string | null;
  timezone?: string;
  total_messages: number;
  sent_messages: number;
  sent_today?: number;
  pending_messages?: number;
  delivered_messages: number;
  read_messages: number;
  failed_messages: number;
  billable_messages: number;
  estimated_cost: number;
  actual_cost: number;
  currency: string;
  by_category: Record<string, WhatsAppUsageCategoryBucket>;
  by_connection_mode: Record<string, WhatsAppUsageModeBucket>;
  by_purpose: Record<string, number>;
}

export interface WhatsAppUsageLedgerItem {
  id: string;
  salon_id: string;
  message_id: string;
  provider_message_id?: string | null;
  connection_mode: string;
  sender_type: string;
  sender_number?: string | null;
  recipient_number: string;
  template_name?: string | null;
  template_category?: string | null;
  message_purpose?: string | null;
  provider_status: string;
  billable: boolean;
  estimated_cost: number;
  actual_cost?: number | null;
  currency: string;
  billing_period?: string | null;
  sent_at?: string | null;
  delivered_at?: string | null;
  failed_at?: string | null;
}

export interface WhatsAppUsageLedgerResponse {
  items: WhatsAppUsageLedgerItem[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface WhatsAppTemplateItem {
  id: string;
  owner_scope: 'CENTRAL_PLATFORM' | 'SALON' | (string & {});
  provider: string;
  provider_template_id?: string | null;
  meta_template_id?: string | null;
  template_name: string;
  language: string;
  category: 'UTILITY' | 'MARKETING' | 'AUTHENTICATION' | (string & {});
  approval_status: 'APPROVED' | 'PENDING' | 'REJECTED' | 'PAUSED' | 'DISABLED' | (string & {});
  var_count: number;
  variable_names: string[];
  header_type: string;
  body_text?: string | null;
  allow_salon_customization: boolean;
}

export interface SalonTemplateConfigItem {
  id: string;
  purpose: string;
  template_name: string;
  provider_template_id?: string | null;
  language: string;
  custom_variables: Record<string, string>;
  is_enabled: boolean;
}

export interface WhatsAppTemplatesResponse {
  connection_mode: string;
  templates: WhatsAppTemplateItem[];
  salon_configs: SalonTemplateConfigItem[];
}

export interface SalonTemplateConfigPayload {
  salon_id?: string;
  purpose: string;
  template_name: string;
  language?: string;
  custom_variables?: Record<string, string>;
  is_enabled?: boolean;
}

export interface AdminSalonWhatsAppItem {
  salon_id: string;
  salon_name: string;
  connection_mode?: string;
  connection_type?: string;
  provider?: string;
  status: string;
  connection_status: string;
  verification_status?: string;
  phone_number?: string | null;
  display_name?: string | null;
  last_message_at?: string | null;
  connected_at?: string | null;
}

export interface AdminProviderConfig {
  id?: string | null;
  provider: string;
  is_active: boolean;
  central_waba_id?: string | null;
  central_phone_number_id?: string | null;
  central_phone_number?: string | null;
  fast2sms_sender_id?: string | null;
  display_name: string;
  has_api_key: boolean;
  has_webhook_secret: boolean;
  category_rates: Record<string, number>;
  currency: string;
  coexistence_supported: boolean;
  last_wallet_balance?: number | null;
  last_wallet_checked_at?: string | null;
}

export interface AdminProviderConfigPayload {
  provider: 'fast2sms' | 'meta';
  is_active: boolean;
  central_waba_id?: string | null;
  central_phone_number_id?: string | null;
  central_phone_number?: string | null;
  fast2sms_sender_id?: string | null;
  display_name: string;
  api_key?: string | null;
  webhook_secret?: string | null;
  category_rates?: Record<string, number>;
  currency: string;
  coexistence_supported: boolean;
}

export interface AdminTemplateUpsertPayload {
  provider: string;
  owner_scope: 'CENTRAL_PLATFORM' | 'SALON';
  salon_id?: string | null;
  waba_id?: string | null;
  phone_number_id?: string | null;
  provider_template_id?: string | null;
  meta_template_id?: string | null;
  template_name: string;
  language: string;
  category: 'UTILITY' | 'MARKETING' | 'AUTHENTICATION';
  approval_status: 'APPROVED' | 'PENDING' | 'REJECTED' | 'PAUSED' | 'DISABLED';
  var_count: number;
  variable_names: string[];
  header_type: string;
  body_text?: string | null;
  allow_salon_customization: boolean;
}

export interface AdminUsageOverviewResponse {
  overall: WhatsAppUsageSummary;
  salons: WhatsAppUsageSummary[];
}

export interface AdminUnassignedMessageItem {
  id: string;
  from_phone: string;
  sender_phone_number_id?: string | null;
  wamid?: string | null;
  routing_reason?: string | null;
  message_payload?: {
    body?: string;
    message_type?: string;
    raw?: Record<string, unknown>;
  } | null;
  created_at?: string | null;
}

export interface AdminUnassignedMessagesResponse {
  items: AdminUnassignedMessageItem[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export const whatsappApi = baseApi.injectEndpoints({
  endpoints: (builder) => ({
    getWhatsAppConfig: builder.query<{ success: boolean; data: WhatsAppConfigResponse }, void>({
      query: () => ({
        url: API_PATHS.WHATSAPP.CONFIG,
        method: 'GET',
      }),
    }),

    getWhatsAppStatus: builder.query<{ success: boolean; data: WhatsAppAccount }, { salonId?: string }>({
      query: ({ salonId }) => {
        const params = new URLSearchParams();
        if (salonId) params.set('salon_id', salonId);
        const qs = params.toString();
        return {
          url: qs ? `${API_PATHS.WHATSAPP.STATUS}?${qs}` : API_PATHS.WHATSAPP.STATUS,
          method: 'GET',
        };
      },
      providesTags: ['WhatsAppStatus'],
    }),

    configureWhatsAppConnection: builder.mutation<{ success: boolean; data: WhatsAppAccount }, WhatsAppConnectionModePayload>({
      query: (body) => ({
        url: API_PATHS.WHATSAPP.CONNECTION,
        method: 'PUT',
        body,
      }),
      invalidatesTags: ['WhatsAppStatus', 'WhatsAppTemplates', 'WhatsAppAdmin'],
    }),

    verifyOwnWhatsAppNumber: builder.mutation<{ success: boolean; data: WhatsAppAccount }, { salonId?: string }>({
      query: ({ salonId }) => {
        const params = new URLSearchParams();
        if (salonId) params.set('salon_id', salonId);
        const qs = params.toString();
        return {
          url: qs ? `${API_PATHS.WHATSAPP.OWN_NUMBER_VERIFY}?${qs}` : API_PATHS.WHATSAPP.OWN_NUMBER_VERIFY,
          method: 'POST',
        };
      },
      invalidatesTags: ['WhatsAppStatus', 'WhatsAppAdmin'],
    }),

    exchangeEmbeddedSignup: builder.mutation<{ success: boolean; data: WhatsAppAccount }, WhatsAppEmbeddedSignupPayload>({
      query: (body) => ({
        url: API_PATHS.WHATSAPP.EMBEDDED_EXCHANGE,
        method: 'POST',
        body,
      }),
      invalidatesTags: ['WhatsAppStatus', 'WhatsAppTemplates', 'WhatsAppAdmin'],
    }),

    connectWhatsApp: builder.mutation<{ success: boolean; data: WhatsAppAccount }, WhatsAppConnectPayload>({
      query: (body) => ({
        url: API_PATHS.WHATSAPP.CONNECT,
        method: 'POST',
        body,
      }),
      invalidatesTags: ['WhatsAppStatus', 'WhatsAppTemplates', 'WhatsAppAdmin'],
    }),

    disconnectWhatsApp: builder.mutation<{ success: boolean; data: WhatsAppAccount }, { salonId?: string }>({
      query: ({ salonId }) => {
        const params = new URLSearchParams();
        if (salonId) params.set('salon_id', salonId);
        const qs = params.toString();
        return {
          url: qs ? `${API_PATHS.WHATSAPP.DISCONNECT}?${qs}` : API_PATHS.WHATSAPP.DISCONNECT,
          method: 'POST',
        };
      },
      invalidatesTags: ['WhatsAppStatus', 'WhatsAppAdmin'],
    }),

    updateWhatsAppSettings: builder.mutation<{ success: boolean; data: WhatsAppAccount }, WhatsAppSettingsUpdatePayload>({
      query: (body) => ({
        url: API_PATHS.WHATSAPP.SETTINGS,
        method: 'PATCH',
        body,
      }),
      invalidatesTags: ['WhatsAppStatus'],
    }),

    sendTestWhatsAppMessage: builder.mutation<{ success: boolean; data: WhatsAppMessageLogItem }, WhatsAppTestMessagePayload>({
      query: (body) => ({
        url: API_PATHS.WHATSAPP.TEST,
        method: 'POST',
        body,
      }),
      invalidatesTags: ['WhatsAppLogs', 'WhatsAppUsage'],
    }),

    sendSessionWhatsAppMessage: builder.mutation<
      { success: boolean; data: { id: string; status: string; provider_message_id?: string; error_message?: string } },
      WhatsAppSendSessionMessagePayload
    >({
      query: (body) => ({
        url: API_PATHS.WHATSAPP.SESSION_MESSAGE,
        method: 'POST',
        body,
      }),
      invalidatesTags: ['WhatsAppLogs', 'WhatsAppConversations', 'WhatsAppUsage'],
    }),

    getWhatsAppTemplates: builder.query<{ success: boolean; data: WhatsAppTemplatesResponse }, { salonId?: string }>({
      query: ({ salonId }) => {
        const params = new URLSearchParams();
        if (salonId) params.set('salon_id', salonId);
        const qs = params.toString();
        return {
          url: qs ? `${API_PATHS.WHATSAPP.TEMPLATES}?${qs}` : API_PATHS.WHATSAPP.TEMPLATES,
          method: 'GET',
        };
      },
      providesTags: ['WhatsAppTemplates'],
    }),

    updateSalonTemplateConfig: builder.mutation<{ success: boolean; data: SalonTemplateConfigItem }, SalonTemplateConfigPayload>({
      query: (body) => ({
        url: API_PATHS.WHATSAPP.TEMPLATES_SALON_CONFIG,
        method: 'PUT',
        body,
      }),
      invalidatesTags: ['WhatsAppTemplates'],
    }),

    syncSalonTemplates: builder.mutation<{ success: boolean; data: { synced_count: number } }, { salonId?: string }>({
      query: ({ salonId }) => {
        const params = new URLSearchParams();
        if (salonId) params.set('salon_id', salonId);
        const qs = params.toString();
        return {
          url: qs ? `${API_PATHS.WHATSAPP.TEMPLATES_SYNC}?${qs}` : API_PATHS.WHATSAPP.TEMPLATES_SYNC,
          method: 'POST',
        };
      },
      invalidatesTags: ['WhatsAppTemplates'],
    }),

    getWhatsAppMessageLogs: builder.query<
      { success: boolean; data: WhatsAppMessageLogsResponse },
      {
        salonId?: string;
        page?: number;
        limit?: number;
        status?: string;
        message_type?: string;
        direction?: string;
        start_date?: string;
        end_date?: string;
        template_name?: string;
        connection_mode?: string;
        customer_phone?: string;
      }
    >({
      query: ({
        salonId,
        page = 1,
        limit = 20,
        status,
        message_type,
        direction,
        start_date,
        end_date,
        template_name,
        connection_mode,
        customer_phone,
      }) => {
        const params = new URLSearchParams({ page: String(page), limit: String(limit) });
        if (salonId) params.set('salon_id', salonId);
        if (status) params.set('status', status);
        if (message_type) params.set('message_type', message_type);
        if (direction) params.set('direction', direction);
        if (start_date) params.set('start_date', start_date);
        if (end_date) params.set('end_date', end_date);
        if (template_name) params.set('template_name', template_name);
        if (connection_mode) params.set('connection_mode', connection_mode);
        if (customer_phone) params.set('customer_phone', customer_phone);
        return {
          url: `${API_PATHS.WHATSAPP.MESSAGES}?${params.toString()}`,
          method: 'GET',
        };
      },
      providesTags: ['WhatsAppLogs'],
    }),

    getWhatsAppConversations: builder.query<
      { success: boolean; data: WhatsAppConversationsResponse },
      { salonId?: string; page?: number; limit?: number }
    >({
      query: ({ salonId, page = 1, limit = 20 }) => {
        const params = new URLSearchParams({ page: String(page), limit: String(limit) });
        if (salonId) params.set('salon_id', salonId);
        return {
          url: `${API_PATHS.WHATSAPP.CONVERSATIONS}?${params.toString()}`,
          method: 'GET',
        };
      },
      providesTags: ['WhatsAppConversations'],
    }),

    getWhatsAppConversationMessages: builder.query<
      { success: boolean; data: WhatsAppConversationMessagesResponse },
      { conversationId: string; salonId?: string; page?: number; limit?: number }
    >({
      query: ({ conversationId, salonId, page = 1, limit = 50 }) => {
        const params = new URLSearchParams({ page: String(page), limit: String(limit) });
        if (salonId) params.set('salon_id', salonId);
        return {
          url: `${API_PATHS.WHATSAPP.CONVERSATION_MESSAGES(conversationId)}?${params.toString()}`,
          method: 'GET',
        };
      },
      providesTags: ['WhatsAppConversations'],
    }),

    getWhatsAppUsageSummary: builder.query<
      { success: boolean; data: WhatsAppUsageSummary },
      { salonId?: string; billingPeriod?: string; startDate?: string; endDate?: string }
    >({
      query: ({ salonId, billingPeriod, startDate, endDate }) => {
        const params = new URLSearchParams();
        if (salonId) params.set('salon_id', salonId);
        if (billingPeriod) params.set('billing_period', billingPeriod);
        if (startDate) params.set('start_date', startDate);
        if (endDate) params.set('end_date', endDate);
        const qs = params.toString();
        return {
          url: qs ? `${API_PATHS.WHATSAPP.USAGE_SUMMARY}?${qs}` : API_PATHS.WHATSAPP.USAGE_SUMMARY,
          method: 'GET',
        };
      },
      providesTags: ['WhatsAppUsage'],
    }),

    getWhatsAppUsageLedger: builder.query<
      { success: boolean; data: WhatsAppUsageLedgerResponse },
      { salonId?: string; billingPeriod?: string; page?: number; limit?: number }
    >({
      query: ({ salonId, billingPeriod, page = 1, limit = 20 }) => {
        const params = new URLSearchParams({ page: String(page), limit: String(limit) });
        if (salonId) params.set('salon_id', salonId);
        if (billingPeriod) params.set('billing_period', billingPeriod);
        return {
          url: `${API_PATHS.WHATSAPP.USAGE_LEDGER}?${params.toString()}`,
          method: 'GET',
        };
      },
      providesTags: ['WhatsAppUsage'],
    }),

    // Super Admin Endpoints
    getAdminSalonWhatsAppStatuses: builder.query<{ success: boolean; data: AdminSalonWhatsAppItem[] }, void>({
      query: () => ({
        url: API_PATHS.WHATSAPP.ADMIN_SALONS,
        method: 'GET',
      }),
      providesTags: ['WhatsAppAdmin'],
    }),

    getAdminProviderConfig: builder.query<{ success: boolean; data: AdminProviderConfig }, void>({
      query: () => ({
        url: API_PATHS.WHATSAPP.ADMIN_PROVIDER_CONFIG,
        method: 'GET',
      }),
      providesTags: ['WhatsAppAdmin'],
    }),

    updateAdminProviderConfig: builder.mutation<{ success: boolean; data: AdminProviderConfig }, AdminProviderConfigPayload>({
      query: (body) => ({
        url: API_PATHS.WHATSAPP.ADMIN_PROVIDER_CONFIG,
        method: 'PUT',
        body,
      }),
      invalidatesTags: ['WhatsAppAdmin', 'WhatsAppStatus'],
    }),

    syncAdminProviderConfig: builder.mutation<
      { success: boolean; data: { wallet_balance?: number | null; numbers_found: number; templates_synced: number } },
      void
    >({
      query: () => ({
        url: API_PATHS.WHATSAPP.ADMIN_PROVIDER_CONFIG_SYNC,
        method: 'POST',
      }),
      invalidatesTags: ['WhatsAppAdmin', 'WhatsAppTemplates'],
    }),

    upsertAdminWhatsAppTemplate: builder.mutation<{ success: boolean; data: WhatsAppTemplateItem }, AdminTemplateUpsertPayload>({
      query: (body) => ({
        url: API_PATHS.WHATSAPP.ADMIN_TEMPLATES,
        method: 'POST',
        body,
      }),
      invalidatesTags: ['WhatsAppTemplates', 'WhatsAppAdmin'],
    }),

    getAdminUsageOverview: builder.query<{ success: boolean; data: AdminUsageOverviewResponse }, { billingPeriod?: string }>({
      query: ({ billingPeriod }) => {
        const params = new URLSearchParams();
        if (billingPeriod) params.set('billing_period', billingPeriod);
        const qs = params.toString();
        return {
          url: qs ? `${API_PATHS.WHATSAPP.ADMIN_USAGE_OVERVIEW}?${qs}` : API_PATHS.WHATSAPP.ADMIN_USAGE_OVERVIEW,
          method: 'GET',
        };
      },
      providesTags: ['WhatsAppAdmin', 'WhatsAppUsage'],
    }),

    getAdminUnassignedMessages: builder.query<{ success: boolean; data: AdminUnassignedMessagesResponse }, { page?: number; limit?: number }>({
      query: ({ page = 1, limit = 20 }) => {
        const params = new URLSearchParams({ page: String(page), limit: String(limit) });
        return {
          url: `${API_PATHS.WHATSAPP.ADMIN_UNASSIGNED_MESSAGES}?${params.toString()}`,
          method: 'GET',
        };
      },
      providesTags: ['WhatsAppAdmin'],
    }),

    assignAdminUnassignedMessage: builder.mutation<
      { success: boolean; data: { id: string; salon_id: string; customer_id?: string | null; routing_status: string } },
      { messageId: string; salon_id: string; customer_id?: string }
    >({
      query: ({ messageId, salon_id, customer_id }) => ({
        url: API_PATHS.WHATSAPP.ADMIN_ASSIGN_UNASSIGNED(messageId),
        method: 'POST',
        body: { salon_id, customer_id },
      }),
      invalidatesTags: ['WhatsAppAdmin', 'WhatsAppConversations', 'WhatsAppLogs'],
    }),
  }),
});

export const {
  useGetWhatsAppConfigQuery,
  useGetWhatsAppStatusQuery,
  useConfigureWhatsAppConnectionMutation,
  useVerifyOwnWhatsAppNumberMutation,
  useExchangeEmbeddedSignupMutation,
  useConnectWhatsAppMutation,
  useDisconnectWhatsAppMutation,
  useUpdateWhatsAppSettingsMutation,
  useSendTestWhatsAppMessageMutation,
  useSendSessionWhatsAppMessageMutation,
  useGetWhatsAppTemplatesQuery,
  useUpdateSalonTemplateConfigMutation,
  useSyncSalonTemplatesMutation,
  useGetWhatsAppMessageLogsQuery,
  useGetWhatsAppConversationsQuery,
  useGetWhatsAppConversationMessagesQuery,
  useGetWhatsAppUsageSummaryQuery,
  useGetWhatsAppUsageLedgerQuery,
  useGetAdminSalonWhatsAppStatusesQuery,
  useGetAdminProviderConfigQuery,
  useUpdateAdminProviderConfigMutation,
  useSyncAdminProviderConfigMutation,
  useUpsertAdminWhatsAppTemplateMutation,
  useGetAdminUsageOverviewQuery,
  useGetAdminUnassignedMessagesQuery,
  useAssignAdminUnassignedMessageMutation,
} = whatsappApi;
