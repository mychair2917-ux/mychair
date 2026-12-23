import { Mutex } from 'async-mutex';
import type { BaseQueryApi, BaseQueryFn, FetchArgs, FetchBaseQueryError } from '@reduxjs/toolkit/query';

export interface AuthSliceSnapshot {
  token: string | null;
  refreshToken: string | null;
  subscriptionExpired: boolean;
}

export interface AuthBaseQueryDeps {
  refreshUrl: string;
  skipRefreshUrls?: readonly string[];
  getAuthState: (state: unknown) => AuthSliceSnapshot;
  attachFeatureLockHeader: (args: string | FetchArgs, state: unknown) => string | FetchArgs;
  onRefreshedTokens: (
    api: BaseQueryApi,
    tokens: { token: string; refreshToken: string }
  ) => void;
  onSubscriptionExpired: (api: BaseQueryApi) => void;
  onLogout: (api: BaseQueryApi) => void;
  onFeatureLockedError?: (api: BaseQueryApi, featureKey: string) => void;
  onDiagnosticLog?: (event: Record<string, unknown>) => void;
}

function isTransientRefreshError(error: FetchBaseQueryError | undefined): boolean {
  if (!error) return false;
  if (error.status === 'FETCH_ERROR' || error.status === 'TIMEOUT_ERROR') {
    return true;
  }
  return error.status === 502 || error.status === 503 || error.status === 504;
}

function extractUrlPath(args: string | FetchArgs): string {
  const rawUrl = typeof args === 'string' ? args : args.url;
  return rawUrl.split('?')[0];
}

/**
 * Wraps an RTK Query baseQuery with single-flight 401 token refresh,
 * subscription-expiry handling, and feature-lock 403 revocation.
 */
export function createBaseQueryWithAuthHandling(
  rawBaseQuery: BaseQueryFn<string | FetchArgs, unknown, FetchBaseQueryError>,
  deps: AuthBaseQueryDeps
): BaseQueryFn<string | FetchArgs, unknown, FetchBaseQueryError> {
  const refreshMutex = new Mutex();
  const skipUrls = deps.skipRefreshUrls ?? [deps.refreshUrl];

  return async (args, api, extraOptions) => {
    const requestPath = extractUrlPath(args);
    const shouldSkipRefresh = skipUrls.some(
      (skipPath) => requestPath === skipPath || requestPath.endsWith(skipPath)
    );

    const initialAuth = deps.getAuthState(api.getState());
    const preparedArgs = deps.attachFeatureLockHeader(args, api.getState());
    let result = await rawBaseQuery(preparedArgs, api, extraOptions);

    if (result.error?.status === 401 && !shouldSkipRefresh) {
      if (refreshMutex.isLocked()) {
        deps.onDiagnosticLog?.({
          event: 'auth_refresh_wait',
          path: requestPath,
        });
        await refreshMutex.waitForUnlock();

        const latestAuth = deps.getAuthState(api.getState());
        if (latestAuth.token && latestAuth.token !== initialAuth.token) {
          const retryArgs = deps.attachFeatureLockHeader(args, api.getState());
          result = await rawBaseQuery(retryArgs, api, extraOptions);
        }
      } else {
        const release = await refreshMutex.acquire();
        const refreshStart = Date.now();
        try {
          const currentAuth = deps.getAuthState(api.getState());
          if (currentAuth.token && currentAuth.token !== initialAuth.token) {
            const retryArgs = deps.attachFeatureLockHeader(args, api.getState());
            result = await rawBaseQuery(retryArgs, api, extraOptions);
          } else if (!currentAuth.refreshToken) {
            deps.onDiagnosticLog?.({
              event: 'auth_refresh_skipped_no_token',
              path: requestPath,
            });
            deps.onLogout(api);
          } else {
            const refreshResult = await rawBaseQuery(
              {
                url: deps.refreshUrl,
                method: 'POST',
                body: { refresh_token: currentAuth.refreshToken },
              },
              api,
              extraOptions
            );

            const refreshData = refreshResult.data as
              | {
                  success?: boolean;
                  message?: string;
                  data?: { access_token?: string; refresh_token?: string };
                }
              | undefined;

            const refreshErrorData = refreshResult.error?.data as
              | { message?: string; detail?: string }
              | undefined;

            const isSubscriptionExpired =
              refreshData?.message === 'SUBSCRIPTION_EXPIRED' ||
              refreshErrorData?.message === 'SUBSCRIPTION_EXPIRED' ||
              refreshErrorData?.detail === 'SUBSCRIPTION_EXPIRED';

            if (refreshData?.success && refreshData.data?.access_token) {
              deps.onRefreshedTokens(api, {
                token: refreshData.data.access_token,
                refreshToken: refreshData.data.refresh_token ?? currentAuth.refreshToken,
              });
              deps.onDiagnosticLog?.({
                event: 'auth_refresh_success',
                path: requestPath,
                durationMs: Date.now() - refreshStart,
              });
              const retryArgs = deps.attachFeatureLockHeader(args, api.getState());
              result = await rawBaseQuery(retryArgs, api, extraOptions);
            } else if (isSubscriptionExpired) {
              deps.onDiagnosticLog?.({
                event: 'auth_refresh_subscription_expired',
                path: requestPath,
                httpStatus: refreshResult.error?.status ?? 403,
                durationMs: Date.now() - refreshStart,
              });
              deps.onSubscriptionExpired(api);
            } else if (isTransientRefreshError(refreshResult.error)) {
              deps.onDiagnosticLog?.({
                event: 'auth_refresh_transient_error',
                path: requestPath,
                httpStatus: refreshResult.error?.status,
                durationMs: Date.now() - refreshStart,
              });
              result = { error: refreshResult.error! };
            } else {
              deps.onDiagnosticLog?.({
                event: 'auth_refresh_failed_logout',
                path: requestPath,
                httpStatus: refreshResult.error?.status,
                durationMs: Date.now() - refreshStart,
              });
              deps.onLogout(api);
            }
          }
        } finally {
          release();
        }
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
        deps.onFeatureLockedError?.(api, errPayload.data.feature_key);
      }
    }

    return result;
  };
}
