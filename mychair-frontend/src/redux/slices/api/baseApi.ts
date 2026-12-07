import { createApi, fetchBaseQuery } from '@reduxjs/toolkit/query/react';
import type { BaseQueryFn, FetchArgs, FetchBaseQueryError } from '@reduxjs/toolkit/query';
import type { RootState } from '../../store';
import { API_BASE_URL } from '../../../config/api';
import { resolveFeatureKeysForApiUrl } from '../../../config/featureLock';
import { logout, setRefreshedTokens, setSubscriptionExpired } from '../auth/authSlice';
import { revokeFeatureGrant } from '../featureLock/featureLockSlice';
import { API_PATHS } from './apiPaths';

function findGrantTokenForUrl(state: RootState, url: string | undefined): string | null {
  if (!url || !state.featureLock?.isEnabled) return null;
  const featureKeys = resolveFeatureKeysForApiUrl(url);
  if (featureKeys.length === 0) return null;

  const now = Date.now();
  const grants = Object.values(state.featureLock.activeGrants ?? {});
  for (const featureKey of featureKeys) {
    const match = grants.find(
      (grant) => grant.expiresAt > now && grant.allowedFeatures.includes(featureKey)
    );
    if (match?.token) {
      return match.token;
    }
  }
  return null;
}

const rawBaseQuery = fetchBaseQuery({
  baseUrl: API_BASE_URL,
  prepareHeaders: (headers, { getState, endpoint }, ...rest) => {
    void endpoint;
    void rest;
    const rootState = getState() as RootState;
    const state = rootState.auth;
    const token = state.token;
    if (token) {
      headers.set('authorization', `Bearer ${token}`);
    }
    if (state.selectedSalonId) {
      headers.set('X-Tenant-ID', state.selectedSalonId);
    }
    return headers;
  },
});

function attachFeatureLockHeader(
  args: string | FetchArgs,
  state: RootState
): string | FetchArgs {
  const url = typeof args === 'string' ? args : args.url;
  const lockToken = findGrantTokenForUrl(state, url);
  if (!lockToken) return args;

  if (typeof args === 'string') {
    return {
      url: args,
      headers: { 'X-Feature-Lock-Token': lockToken },
    };
  }

  const existingHeaders = args.headers;
  if (existingHeaders instanceof Headers) {
    if (!existingHeaders.has('X-Feature-Lock-Token')) {
      const cloned = new Headers(existingHeaders);
      cloned.set('X-Feature-Lock-Token', lockToken);
      return { ...args, headers: cloned };
    }
    return args;
  }

  const headerObj = (existingHeaders as Record<string, string> | undefined) ?? {};
  if (headerObj['X-Feature-Lock-Token']) {
    return args;
  }
  return {
    ...args,
    headers: {
      ...headerObj,
      'X-Feature-Lock-Token': lockToken,
    },
  };
}

const baseQueryWithAuthHandling: BaseQueryFn<string | FetchArgs, unknown, FetchBaseQueryError> = async (
  args,
  api,
  extraOptions
) => {
  const preparedArgs = attachFeatureLockHeader(args, api.getState() as RootState);
  let result = await rawBaseQuery(preparedArgs, api, extraOptions);

  if (result.error?.status === 401) {
    const state = api.getState() as RootState;
    const refreshToken = state.auth.refreshToken;
    if (refreshToken) {
      const refreshResult = await rawBaseQuery(
        {
          url: API_PATHS.AUTH_REFRESH,
          method: 'POST',
          body: { refresh_token: refreshToken },
        },
        api,
        extraOptions
      );

      const refreshData = refreshResult.data as
        | { success?: boolean; message?: string; data?: { access_token: string; refresh_token: string } }
        | undefined;

      if (refreshData?.success && refreshData.data?.access_token) {
        api.dispatch(
          setRefreshedTokens({
            token: refreshData.data.access_token,
            refreshToken: refreshData.data.refresh_token,
          })
        );
        const retryArgs = attachFeatureLockHeader(args, api.getState() as RootState);
        result = await rawBaseQuery(retryArgs, api, extraOptions);
      } else if (refreshData?.message === 'SUBSCRIPTION_EXPIRED') {
        api.dispatch(setSubscriptionExpired(true));
      } else {
        api.dispatch(logout());
      }
    } else {
      api.dispatch(logout());
    }
  }

  if (result.error?.status === 403) {
    const errPayload = result.error.data as
      | { data?: { error_code?: string; feature_key?: string } }
      | undefined;
    if (
      errPayload?.data?.error_code === 'FEATURE_LOCKED' &&
      errPayload.data.feature_key
    ) {
      api.dispatch(revokeFeatureGrant(errPayload.data.feature_key));
    }
  }

  return result;
};

export const baseApi = createApi({
  reducerPath: 'api',
  tagTypes: [
    'Invites',
    'Employees',
    'Appointments',
    'AppointmentClients',
    'MasterServices',
    'SalonServices',
    'MasterProducts',
    'SalonProducts',
    'Brands',
    'Inventory',
    'Bills',
    'SalaryStructure',
    'Payroll',
    'PayrollHistory',
    'MyEarnings',
    'CustomerAnalytics',
    'Customers',
    'MembershipSettings',
    'RewardSettings',
    'Profile',
    'Expenses',
    'Attendance',
    'Leave',
    'BranchLocation',
    'Permissions',
    'Subscriptions',
    'SubscriptionSettings',
    'SubscriptionStatus',
    'AdminPlans',
    'Dashboard',
    'Notifications',
    'NotificationPreferences',
    'NotificationTemplates',
    'CommunicationCampaigns',
    'CommunicationLogs',
    'BusinessAlerts',
    'WhatsAppStatus',
    'WhatsAppLogs',
    'WhatsAppUsage',
    'WhatsAppTemplates',
    'WhatsAppConversations',
    'WhatsAppAdmin',
    'FeatureLock',
    'Tips',
    'TipPayouts',
  ],
  baseQuery: baseQueryWithAuthHandling,
  endpoints: (builder) => ({
    getExample: builder.query<any, void>({
      query: () => '/example',
    }),
  }),
});

export const { useGetExampleQuery } = baseApi;
