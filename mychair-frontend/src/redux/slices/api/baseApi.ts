import { createApi, fetchBaseQuery } from '@reduxjs/toolkit/query/react';
import type { FetchArgs } from '@reduxjs/toolkit/query';
import type { RootState } from '../../store';
import { API_BASE_URL } from '../../../config/api';
import { resolveFeatureKeysForApiUrl } from '../../../config/featureLock';
import { logout, setRefreshedTokens, setSubscriptionExpired } from '../auth/authSlice';
import { revokeFeatureGrant } from '../featureLock/featureLockSlice';
import { API_PATHS } from './apiPaths';
import { createBaseQueryWithAuthHandling } from './authBaseQuery';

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

const baseQueryWithAuthHandling = createBaseQueryWithAuthHandling(rawBaseQuery, {
  refreshUrl: API_PATHS.AUTH_REFRESH,
  skipRefreshUrls: [
    API_PATHS.AUTH_REFRESH,
    API_PATHS.AUTH.LOGIN,
    API_PATHS.AUTH.SALON_OWNER_LOGIN,
    API_PATHS.AUTH.GOOGLE_OAUTH,
    '/auth/team/login',
  ],
  getAuthState: (state) => {
    const auth = (state as RootState).auth;
    return {
      token: auth.token,
      refreshToken: auth.refreshToken,
      subscriptionExpired: auth.subscriptionExpired,
    };
  },
  attachFeatureLockHeader: (args, state) => attachFeatureLockHeader(args, state as RootState),
  onRefreshedTokens: (api, tokens) => {
    api.dispatch(setRefreshedTokens(tokens));
  },
  onSubscriptionExpired: (api) => {
    api.dispatch(setSubscriptionExpired(true));
  },
  onLogout: (api) => {
    api.dispatch(logout());
    api.dispatch(baseApi.util.resetApiState());
  },
  onFeatureLockedError: (api, featureKey) => {
    api.dispatch(revokeFeatureGrant(featureKey));
  },
  onDiagnosticLog: (event) => {
    if (import.meta.env.DEV) {
      console.info('[auth]', event);
    }
  },
});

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
