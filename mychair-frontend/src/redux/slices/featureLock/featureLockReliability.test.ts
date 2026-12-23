import assert from 'node:assert/strict';
import test from 'node:test';

import { deriveFeatureLockAccessState } from '../../../components/featureLock/featureLockAccess.ts';
import { createBaseQueryWithAuthHandling } from '../api/authBaseQuery.ts';
import { executeFeatureLockStatusQuery } from './featureLockQuery.ts';

// Provide minimal Web Storage stubs for Node test execution before importing auth/featureLock slices
const memoryStorage = new Map<string, string>();
if (typeof globalThis.localStorage === 'undefined') {
  Object.defineProperty(globalThis, 'localStorage', {
    value: {
      getItem: (key: string) => memoryStorage.get(key) ?? null,
      setItem: (key: string, val: string) => {
        memoryStorage.set(key, String(val));
      },
      removeItem: (key: string) => {
        memoryStorage.delete(key);
      },
      clear: () => {
        memoryStorage.clear();
      },
    },
    configurable: true,
  });
}
if (typeof globalThis.sessionStorage === 'undefined') {
  Object.defineProperty(globalThis, 'sessionStorage', {
    value: {
      clear: () => undefined,
    },
    configurable: true,
  });
}

test('concurrent 401 responses trigger exactly one /auth/refresh and retry all callers', async () => {
  let token = 'expired-token';
  let refreshToken = 'valid-refresh';
  let subscriptionExpired = false;
  let refreshCalls = 0;
  let protectedCalls = 0;

  const rawBaseQuery = async (args: string | { url: string; method?: string; body?: unknown }) => {
    const url = typeof args === 'string' ? args : args.url;
    if (url === '/auth/refresh') {
      refreshCalls += 1;
      await new Promise((r) => setTimeout(r, 25));
      return {
        data: {
          success: true,
          data: {
            access_token: 'fresh-token',
            refresh_token: 'fresh-refresh',
          },
        },
      };
    }

    protectedCalls += 1;
    if (token === 'expired-token') {
      return { error: { status: 401, data: { message: 'Token expired' } } };
    }
    return { data: { success: true, path: url } };
  };

  const baseQuery = createBaseQueryWithAuthHandling(rawBaseQuery as never, {
    refreshUrl: '/auth/refresh',
    getAuthState: () => ({ token, refreshToken, subscriptionExpired }),
    attachFeatureLockHeader: (args) => args,
    onRefreshedTokens: (_api, next) => {
      token = next.token;
      refreshToken = next.refreshToken;
    },
    onSubscriptionExpired: () => {
      subscriptionExpired = true;
    },
    onLogout: () => {
      token = '';
    },
  });

  const fakeApi = {
    getState: () => ({}),
    dispatch: () => undefined,
    signal: new AbortController().signal,
    abort: () => undefined,
    extra: undefined,
    endpoint: 'test',
    type: 'query' as const,
  };

  const results = await Promise.all([
    baseQuery('/profile/feature-lock', fakeApi, {}),
    baseQuery('/profile', fakeApi, {}),
    baseQuery('/subscriptions/me/status', fakeApi, {}),
    baseQuery('/dashboard', fakeApi, {}),
  ]);

  assert.equal(refreshCalls, 1, 'Expected single-flight refresh to run once');
  assert.equal(protectedCalls, 8, 'Expected all 4 initial 401s + 4 retries');
  assert.equal(token, 'fresh-token');
  assert.equal(refreshToken, 'fresh-refresh');
  for (const res of results) {
    assert.ok(!res.error, 'All retried requests should succeed');
  }
});

test('refresh returning 403 SUBSCRIPTION_EXPIRED sets subscriptionExpired without logging out', async () => {
  let token: string | null = 'expired-token';
  let refreshToken: string | null = 'valid-refresh';
  let subscriptionExpired = false;
  let loggedOut = false;

  const rawBaseQuery = async (args: string | { url: string }) => {
    const url = typeof args === 'string' ? args : args.url;
    if (url === '/auth/refresh') {
      return {
        error: {
          status: 403,
          data: { success: false, message: 'SUBSCRIPTION_EXPIRED', data: null },
        },
      };
    }
    return { error: { status: 401, data: { message: 'Expired' } } };
  };

  const baseQuery = createBaseQueryWithAuthHandling(rawBaseQuery as never, {
    refreshUrl: '/auth/refresh',
    getAuthState: () => ({ token, refreshToken, subscriptionExpired }),
    attachFeatureLockHeader: (args) => args,
    onRefreshedTokens: () => undefined,
    onSubscriptionExpired: () => {
      subscriptionExpired = true;
    },
    onLogout: () => {
      loggedOut = true;
      token = null;
      refreshToken = null;
    },
  });

  const fakeApi = {
    getState: () => ({}),
    dispatch: () => undefined,
    signal: new AbortController().signal,
    abort: () => undefined,
    extra: undefined,
    endpoint: 'test',
    type: 'query' as const,
  };

  await baseQuery('/profile/feature-lock', fakeApi, {});
  assert.equal(subscriptionExpired, true);
  assert.equal(loggedOut, false);
});

test('refresh returning 401 triggers logout and never creates infinite retry loops', async () => {
  let token: string | null = 'expired-token';
  let refreshToken: string | null = 'revoked-refresh';
  let logoutCalls = 0;
  let refreshCalls = 0;

  const rawBaseQuery = async (args: string | { url: string }) => {
    const url = typeof args === 'string' ? args : args.url;
    if (url === '/auth/refresh') {
      refreshCalls += 1;
      return { error: { status: 401, data: { message: 'Refresh token revoked' } } };
    }
    return { error: { status: 401, data: { message: 'Expired' } } };
  };

  const baseQuery = createBaseQueryWithAuthHandling(rawBaseQuery as never, {
    refreshUrl: '/auth/refresh',
    getAuthState: () => ({ token, refreshToken, subscriptionExpired: false }),
    attachFeatureLockHeader: (args) => args,
    onRefreshedTokens: () => undefined,
    onSubscriptionExpired: () => undefined,
    onLogout: () => {
      logoutCalls += 1;
      token = null;
      refreshToken = null;
    },
  });

  const fakeApi = {
    getState: () => ({}),
    dispatch: () => undefined,
    signal: new AbortController().signal,
    abort: () => undefined,
    extra: undefined,
    endpoint: 'test',
    type: 'query' as const,
  };

  await Promise.all([
    baseQuery('/profile/feature-lock', fakeApi, {}),
    baseQuery('/dashboard', fakeApi, {}),
  ]);

  assert.equal(refreshCalls, 1);
  assert.equal(logoutCalls, 1);
  assert.equal(token, null);
});

test('executeFeatureLockStatusQuery retries transient 503/network errors and succeeds', async () => {
  let attempts = 0;
  let loadedStatus: unknown = null;

  const result = await executeFeatureLockStatusQuery({
    url: '/profile/feature-lock',
    hasToken: true,
    baseDelayMs: 5,
    maxRetries: 2,
    baseQuery: async () => {
      attempts += 1;
      if (attempts === 1) {
        return { error: { status: 'FETCH_ERROR', error: 'Network down' } };
      }
      if (attempts === 2) {
        return { error: { status: 503, data: { message: 'Cold start' } } };
      }
      return {
        data: {
          success: true,
          message: 'ok',
          data: {
            is_eligible: true,
            has_pin: true,
            is_enabled: true,
            locked_features: ['dashboard'],
            effective_locked_features: ['dashboard'],
            lockout_remaining_seconds: 0,
            token_ttl_seconds: 300,
            catalog: [],
          },
        },
      };
    },
    onStatusSuccess: (data) => {
      loadedStatus = data;
    },
  });

  assert.equal(attempts, 3);
  assert.ok('data' in result);
  assert.ok(loadedStatus);
});

test('executeFeatureLockStatusQuery does NOT retry 401/403/500 and keeps failure state', async () => {
  for (const status of [401, 403, 500] as const) {
    let attempts = 0;
    let loadedCalled = false;

    const result = await executeFeatureLockStatusQuery({
      url: '/profile/feature-lock',
      hasToken: true,
      baseDelayMs: 5,
      maxRetries: 2,
      baseQuery: async () => {
        attempts += 1;
        return { error: { status, data: { message: 'Error' } } };
      },
      onStatusSuccess: () => {
        loadedCalled = true;
      },
    });

    assert.equal(attempts, 1, `HTTP ${status} must not be retried`);
    assert.equal(loadedCalled, false);
    assert.ok('error' in result);
  }
});

test('deriveFeatureLockAccessState enforces fail-closed security and retry loading states', () => {
  // 1. Initial load / auto-retry in flight: checking status, never renders protected content
  const checking = deriveFeatureLockAccessState({
    isEligible: true,
    featureKey: 'dashboard',
    loaded: false,
    isLockedFeature: false,
    activeGrants: {},
    isError: false,
    isFetching: true,
  });
  assert.equal(checking.isCheckingStatus, true);
  assert.equal(checking.isBlockedByError, false);
  assert.equal(checking.canRender, false);

  // 2. Persistent error (e.g. 500): blocked by error, never renders protected content
  const errored = deriveFeatureLockAccessState({
    isEligible: true,
    featureKey: 'billing_bills',
    loaded: false,
    isLockedFeature: false,
    activeGrants: {},
    isError: true,
    isFetching: false,
  });
  assert.equal(errored.isBlockedByError, true);
  assert.equal(errored.isRetrying, false);
  assert.equal(errored.canRender, false);

  // 3. Manual retry while fetching after previous error: stays in error modal with isRetrying=true
  const retrying = deriveFeatureLockAccessState({
    isEligible: true,
    featureKey: 'dashboard',
    loaded: false,
    isLockedFeature: false,
    activeGrants: {},
    isError: false,
    isFetching: true,
    hasPreviousError: true,
  });
  assert.equal(retrying.isBlockedByError, true);
  assert.equal(retrying.isRetrying, true);
  assert.equal(retrying.canRender, false);

  // 4. Locked feature without grant: requires PIN, cannot render
  const needsPin = deriveFeatureLockAccessState({
    isEligible: true,
    featureKey: 'dashboard',
    loaded: true,
    isLockedFeature: true,
    activeGrants: {},
    isError: false,
    isFetching: false,
  });
  assert.equal(needsPin.needsPin, true);
  assert.equal(needsPin.canRender, false);

  // 5. Non-eligible role (employee): bypasses feature lock even if error
  const employee = deriveFeatureLockAccessState({
    isEligible: false,
    featureKey: 'dashboard',
    loaded: false,
    isLockedFeature: false,
    activeGrants: {},
    isError: true,
    isFetching: false,
  });
  assert.equal(employee.isEligible, false);
  assert.equal(employee.isBlockedByError, false);
  assert.equal(employee.canRender, true);
});

test('featureLockSlice resets on logout, setCredentials, and api/resetApiState (tenant/session switch)', async () => {
  const { default: featureLockReducer, setFeatureLockStatus } = await import(
    './featureLockSlice.ts'
  );
  const { logout, setCredentials } = await import('../auth/authSlice.ts');

  const populated = featureLockReducer(
    undefined,
    setFeatureLockStatus({
      is_eligible: true,
      has_pin: true,
      is_enabled: true,
      locked_features: ['dashboard'],
      effective_locked_features: ['dashboard'],
      lockout_remaining_seconds: 0,
      token_ttl_seconds: 300,
      catalog: [],
    })
  );
  assert.equal(populated.loaded, true);
  assert.equal(populated.isEnabled, true);

  const afterResetApi = featureLockReducer(populated, { type: 'api/resetApiState' });
  assert.equal(afterResetApi.loaded, false);
  assert.equal(afterResetApi.isEnabled, false);
  assert.deepEqual(afterResetApi.lockedFeatures, []);

  const afterLogout = featureLockReducer(populated, logout());
  assert.equal(afterLogout.loaded, false);

  const afterRelogin = featureLockReducer(
    populated,
    setCredentials({
      user: { email: 'owner2@salon.test', role: 'salon_owner' },
      token: 'new-token',
      refreshToken: 'new-refresh',
      orgId: 'tenant-2',
    })
  );
  assert.equal(afterRelogin.loaded, false);
  assert.equal(afterRelogin.isEnabled, false);
});

test('RTK Query store integration: stale rejected cache on failed session does not poison re-login within 60s', async () => {
  const { configureStore } = await import('@reduxjs/toolkit');
  const { createApi } = await import('@reduxjs/toolkit/query');
  const { default: authReducer, logout, setCredentials } = await import('../auth/authSlice.ts');
  const { default: featureLockReducer, setFeatureLockStatus } = await import(
    './featureLockSlice.ts'
  );

  let mode: 'fail_500' | 'succeed_locked' | 'succeed_unlocked' = 'fail_500';
  let statusCalls = 0;

  const rawBaseQuery = async (args: string | { url: string }) => {
    const url = typeof args === 'string' ? args : args.url;
    if (url === '/profile/feature-lock') {
      statusCalls += 1;
      if (mode === 'fail_500') {
        return { error: { status: 500, data: { message: 'Server error' } } };
      }
      if (mode === 'succeed_locked') {
        return {
          data: {
            success: true,
            message: 'ok',
            data: {
              is_eligible: true,
              has_pin: true,
              is_enabled: true,
              locked_features: ['dashboard'],
              effective_locked_features: ['dashboard'],
              lockout_remaining_seconds: 0,
              token_ttl_seconds: 300,
              catalog: [],
            },
          },
        };
      }
      return {
        data: {
          success: true,
          message: 'ok',
          data: {
            is_eligible: true,
            has_pin: false,
            is_enabled: false,
            locked_features: [],
            effective_locked_features: [],
            lockout_remaining_seconds: 0,
            token_ttl_seconds: 300,
            catalog: [],
          },
        },
      };
    }
    return { error: { status: 404, data: {} } };
  };

  let storeRef: ReturnType<typeof createTestStore> | null = null;

  const testApi = createApi({
    reducerPath: 'api',
    baseQuery: createBaseQueryWithAuthHandling(rawBaseQuery as never, {
      refreshUrl: '/auth/refresh',
      getAuthState: (state) => {
        const auth = (state as { auth: ReturnType<typeof authReducer> }).auth;
        return {
          token: auth.token,
          refreshToken: auth.refreshToken,
          subscriptionExpired: auth.subscriptionExpired,
        };
      },
      attachFeatureLockHeader: (args) => args,
      onRefreshedTokens: () => undefined,
      onSubscriptionExpired: () => undefined,
      onLogout: (api) => {
        api.dispatch(logout());
        api.dispatch(testApi.util.resetApiState());
      },
    }),
    endpoints: (builder) => ({
      getFeatureLockStatus: builder.query<unknown, void>({
        keepUnusedDataFor: 0,
        async queryFn(_arg, api, _extra, baseQuery) {
          const auth = (api.getState() as { auth: ReturnType<typeof authReducer> }).auth;
          return executeFeatureLockStatusQuery({
            url: '/profile/feature-lock',
            hasToken: Boolean(auth.token),
            signal: api.signal,
            baseDelayMs: 1,
            baseQuery: (args) => baseQuery(args),
            onStatusSuccess: (data) => {
              api.dispatch(setFeatureLockStatus(data));
            },
          });
        },
      }),
    }),
  });

  function createTestStore() {
    return configureStore({
      reducer: {
        [testApi.reducerPath]: testApi.reducer,
        auth: authReducer,
        featureLock: featureLockReducer,
      },
      middleware: (gdm) => gdm().concat(testApi.middleware),
    });
  }

  const store = createTestStore();
  storeRef = store;
  void storeRef;

  // Session 1: login -> feature lock fails with 500
  store.dispatch(
    setCredentials({
      user: { email: 'owner1@salon.test', role: 'salon_owner' },
      token: 'tok-1',
      refreshToken: 'ref-1',
      orgId: 'tenant-1',
    })
  );

  const sub1 = store.dispatch(testApi.endpoints.getFeatureLockStatus.initiate());
  const res1 = await sub1;
  assert.equal(res1.isError, true);
  assert.equal(store.getState().featureLock.loaded, false);
  sub1.unsubscribe();

  // Logout + immediate re-login (within 60s) into tenant-2 where status succeeds
  store.dispatch(logout());
  store.dispatch(testApi.util.resetApiState());
  mode = 'succeed_unlocked';

  store.dispatch(testApi.util.resetApiState());
  store.dispatch(
    setCredentials({
      user: { email: 'owner2@salon.test', role: 'salon_owner' },
      token: 'tok-2',
      refreshToken: 'ref-2',
      orgId: 'tenant-2',
    })
  );

  const sub2 = store.dispatch(testApi.endpoints.getFeatureLockStatus.initiate());
  const res2 = await sub2;
  assert.equal(res2.isError, false);
  assert.equal(res2.isSuccess, true);
  assert.equal(store.getState().featureLock.loaded, true);
  assert.equal(store.getState().featureLock.isEnabled, false);
  assert.equal(statusCalls, 2);
  sub2.unsubscribe();

  // Tenant/session switch to tenant-3 with PIN lock enabled must reset and load fresh locked state
  mode = 'succeed_locked';
  store.dispatch(testApi.util.resetApiState());
  store.dispatch(
    setCredentials({
      user: { email: 'mgr@salon3.test', role: 'salon_manager' },
      token: 'tok-3',
      refreshToken: 'ref-3',
      orgId: 'tenant-3',
    })
  );
  assert.equal(store.getState().featureLock.loaded, false);

  const sub3 = store.dispatch(testApi.endpoints.getFeatureLockStatus.initiate());
  await sub3;
  assert.equal(store.getState().featureLock.loaded, true);
  assert.equal(store.getState().featureLock.isEnabled, true);
  assert.deepEqual(store.getState().featureLock.lockedFeatures, ['dashboard']);
  assert.equal(statusCalls, 3);
  sub3.unsubscribe();
});
