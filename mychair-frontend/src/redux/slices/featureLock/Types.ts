import { FeatureLockCatalogItem } from '../../../config/featureLock';
import { ApiResponse } from '../api/Types';

export interface FeatureLockStatusData {
  is_eligible: boolean;
  has_pin: boolean;
  is_enabled: boolean;
  locked_features: string[];
  effective_locked_features: string[];
  pin_updated_at?: string | null;
  lockout_remaining_seconds: number;
  token_ttl_seconds: number;
  catalog: FeatureLockCatalogItem[];
}

export interface SetFeatureLockPinRequest {
  pin: string;
  confirm_pin: string;
}

export interface ChangeFeatureLockPinRequest {
  current_pin: string;
  new_pin: string;
  confirm_pin: string;
}

export interface UpdateFeatureLockSettingsRequest {
  is_enabled?: boolean;
  locked_features?: string[];
}

export interface VerifyFeatureLockPinRequest {
  pin: string;
  feature_key: string;
}

export interface VerifyFeatureLockPinData {
  verified: boolean;
  feature_key: string;
  allowed_features: string[];
  expires_in: number;
  expires_at: string;
}

export type FeatureLockStatusResponse = ApiResponse<FeatureLockStatusData>;
export type VerifyFeatureLockPinResponse = ApiResponse<VerifyFeatureLockPinData> & {
  token?: string | null;
};
