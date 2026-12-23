import { createSlice, PayloadAction } from '@reduxjs/toolkit';

import {
  DEFAULT_FEATURE_LOCK_CATALOG,
  FeatureLockCatalogItem,
} from '../../../config/featureLock';
import { logout, setCredentials } from '../auth/authSlice';
import type { FeatureLockStatusData } from './Types';

export interface FeatureUnlockGrant {
  featureKey: string;
  token: string;
  allowedFeatures: string[];
  expiresAt: number;
}

export interface FeatureLockState {
  loaded: boolean;
  isEligible: boolean;
  hasPin: boolean;
  isEnabled: boolean;
  lockedFeatures: string[];
  effectiveLockedFeatures: string[];
  pinUpdatedAt: string | null;
  lockoutRemainingSeconds: number;
  tokenTtlSeconds: number;
  catalog: FeatureLockCatalogItem[];
  /**
   * Short-lived verification tokens held strictly in volatile Redux memory.
   * Never persisted to localStorage, sessionStorage, or cookies.
   */
  activeGrants: Record<string, FeatureUnlockGrant>;
}

const initialState: FeatureLockState = {
  loaded: false,
  isEligible: false,
  hasPin: false,
  isEnabled: false,
  lockedFeatures: [],
  effectiveLockedFeatures: [],
  pinUpdatedAt: null,
  lockoutRemainingSeconds: 0,
  tokenTtlSeconds: 300,
  catalog: DEFAULT_FEATURE_LOCK_CATALOG,
  activeGrants: {},
};

const featureLockSlice = createSlice({
  name: 'featureLock',
  initialState,
  reducers: {
    setFeatureLockStatus: (state, action: PayloadAction<FeatureLockStatusData>) => {
      const data = action.payload;
      state.loaded = true;
      state.isEligible = data.is_eligible;
      state.hasPin = data.has_pin;
      state.isEnabled = data.is_enabled;
      state.lockedFeatures = data.locked_features;
      state.effectiveLockedFeatures = data.effective_locked_features;
      state.pinUpdatedAt = data.pin_updated_at ?? null;
      state.lockoutRemainingSeconds = data.lockout_remaining_seconds ?? 0;
      state.tokenTtlSeconds = data.token_ttl_seconds ?? 300;
      state.catalog = data.catalog?.length ? data.catalog : DEFAULT_FEATURE_LOCK_CATALOG;
      if (!data.is_enabled || !data.has_pin) {
        state.activeGrants = {};
      }
    },
    grantFeatureUnlock: (
      state,
      action: PayloadAction<{
        featureKey: string;
        token: string;
        allowedFeatures: string[];
        expiresInSeconds: number;
      }>
    ) => {
      const { featureKey, token, allowedFeatures, expiresInSeconds } = action.payload;
      if (!token) return;
      state.activeGrants[featureKey] = {
        featureKey,
        token,
        allowedFeatures,
        expiresAt: Date.now() + expiresInSeconds * 1000,
      };
    },
    revokeFeatureGrant: (state, action: PayloadAction<string>) => {
      const targetKey = action.payload;
      delete state.activeGrants[targetKey];
      for (const [grantKey, grant] of Object.entries(state.activeGrants)) {
        if (grant.allowedFeatures.includes(targetKey)) {
          delete state.activeGrants[grantKey];
        }
      }
    },
    clearExpiredFeatureGrants: (state) => {
      const now = Date.now();
      for (const [grantKey, grant] of Object.entries(state.activeGrants)) {
        if (grant.expiresAt <= now) {
          delete state.activeGrants[grantKey];
        }
      }
    },
    clearAllFeatureGrants: (state) => {
      state.activeGrants = {};
    },
  },
  extraReducers: (builder) => {
    builder
      .addCase(logout, () => initialState)
      .addCase(setCredentials, () => initialState)
      .addMatcher(
        (action) => action.type === 'api/resetApiState',
        () => initialState
      );
  },
});

export const {
  setFeatureLockStatus,
  grantFeatureUnlock,
  revokeFeatureGrant,
  clearExpiredFeatureGrants,
  clearAllFeatureGrants,
} = featureLockSlice.actions;

export default featureLockSlice.reducer;
