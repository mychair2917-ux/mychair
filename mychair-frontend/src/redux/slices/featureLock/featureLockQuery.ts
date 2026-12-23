import type { FetchArgs, FetchBaseQueryError } from '@reduxjs/toolkit/query';

import type { FeatureLockStatusData, FeatureLockStatusResponse } from './Types';

export const DEFAULT_FEATURE_LOCK_MAX_RETRIES = 2;
export const DEFAULT_FEATURE_LOCK_BASE_DELAY_MS = 400;
export const DEFAULT_FEATURE_LOCK_TIMEOUT_MS = 15000;

export function isTransientFeatureLockError(error: FetchBaseQueryError | undefined): boolean {
  if (!error) return false;
  if (error.status === 'FETCH_ERROR' || error.status === 'TIMEOUT_ERROR') {
    return true;
  }
  return error.status === 502 || error.status === 503 || error.status === 504;
}

export function classifyFeatureLockError(error: FetchBaseQueryError | undefined): string {
  if (!error) return 'unknown';
  if (error.status === 'FETCH_ERROR') return 'network';
  if (error.status === 'TIMEOUT_ERROR') return 'timeout';
  if (error.status === 'PARSING_ERROR') return 'parsing';
  if (error.status === 'CUSTOM_ERROR') return 'custom';
  if (error.status === 401 || error.status === 403) return 'auth';
  if (typeof error.status === 'number' && error.status >= 500) return 'server_5xx';
  return 'http_other';
}

function waitAbortable(ms: number, signal?: AbortSignal): Promise<boolean> {
  if (ms <= 0) return Promise.resolve(!signal?.aborted);
  if (signal?.aborted) return Promise.resolve(false);
  return new Promise((resolve) => {
    const onAbort = () => {
      clearTimeout(timer);
      resolve(false);
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve(true);
    }, ms);
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

export interface ExecuteFeatureLockQueryParams {
  url: string;
  hasToken: boolean;
  signal?: AbortSignal;
  baseQuery: (
    args: string | FetchArgs
  ) => PromiseLike<{ data?: unknown; error?: FetchBaseQueryError }> | {
    data?: unknown;
    error?: FetchBaseQueryError;
  };
  onStatusSuccess: (data: FeatureLockStatusData) => void;
  onDiagnosticLog?: (event: Record<string, unknown>) => void;
  maxRetries?: number;
  baseDelayMs?: number;
  timeoutMs?: number;
}

export async function executeFeatureLockStatusQuery({
  url,
  hasToken,
  signal,
  baseQuery,
  onStatusSuccess,
  onDiagnosticLog,
  maxRetries = DEFAULT_FEATURE_LOCK_MAX_RETRIES,
  baseDelayMs = DEFAULT_FEATURE_LOCK_BASE_DELAY_MS,
  timeoutMs = DEFAULT_FEATURE_LOCK_TIMEOUT_MS,
}: ExecuteFeatureLockQueryParams): Promise<
  { data: FeatureLockStatusResponse } | { error: FetchBaseQueryError }
> {
  const startedAt = Date.now();
  onDiagnosticLog?.({
    event: 'feature_lock_status_start',
    hasToken,
  });

  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    if (signal?.aborted) {
      return {
        error: {
          status: 'CUSTOM_ERROR',
          error: 'Feature lock status request aborted',
        },
      };
    }

    const result = await baseQuery({
      url,
      method: 'GET',
      timeout: timeoutMs,
    });

    if (!result.error) {
      const payload = result.data as FeatureLockStatusResponse | undefined;
      if (
        payload?.success &&
        payload?.data &&
        typeof payload.data.is_eligible === 'boolean'
      ) {
        onStatusSuccess(payload.data);
        onDiagnosticLog?.({
          event: 'feature_lock_status_success',
          attempt: attempt + 1,
          httpStatus: 200,
          durationMs: Date.now() - startedAt,
          hasToken,
        });
        return { data: payload };
      }

      onDiagnosticLog?.({
        event: 'feature_lock_status_invalid_payload',
        attempt: attempt + 1,
        httpStatus: 200,
        durationMs: Date.now() - startedAt,
        hasToken,
      });
      return {
        error: {
          status: 'CUSTOM_ERROR',
          error: 'Invalid feature lock status response payload',
        },
      };
    }

    const errorKind = classifyFeatureLockError(result.error);
    const shouldRetry =
      attempt < maxRetries && isTransientFeatureLockError(result.error);

    if (shouldRetry) {
      const delayMs = baseDelayMs * 2 ** attempt;
      onDiagnosticLog?.({
        event: 'feature_lock_status_retry',
        attempt: attempt + 1,
        nextDelayMs: delayMs,
        httpStatus: result.error.status,
        errorKind,
        hasToken,
      });
      const continued = await waitAbortable(delayMs, signal);
      if (!continued) {
        return {
          error: {
            status: 'CUSTOM_ERROR',
            error: 'Feature lock status retry aborted',
          },
        };
      }
      continue;
    }

    onDiagnosticLog?.({
      event: 'feature_lock_status_error',
      attempt: attempt + 1,
      httpStatus: result.error.status,
      errorKind,
      durationMs: Date.now() - startedAt,
      hasToken,
    });
    return { error: result.error };
  }

  return {
    error: {
      status: 'CUSTOM_ERROR',
      error: 'Unable to verify feature lock status',
    },
  };
}
