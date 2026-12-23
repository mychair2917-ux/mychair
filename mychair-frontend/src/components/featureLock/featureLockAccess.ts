import type { FeatureUnlockGrant } from '../../redux/slices/featureLock/featureLockSlice';

export function hasValidFeatureGrant(
  activeGrants: Record<string, FeatureUnlockGrant>,
  featureKey: string | null | undefined,
  now = Date.now()
): boolean {
  if (!featureKey) return false;
  return Object.values(activeGrants).some(
    (grant) =>
      Boolean(grant?.token) &&
      grant.expiresAt > now &&
      (grant.featureKey === featureKey || grant.allowedFeatures.includes(featureKey))
  );
}

export interface DeriveFeatureLockAccessInput {
  isEligible: boolean;
  featureKey: string | null | undefined;
  loaded: boolean;
  isLockedFeature: boolean;
  activeGrants: Record<string, FeatureUnlockGrant>;
  isError: boolean;
  isFetching: boolean;
  hasPreviousError?: boolean;
  now?: number;
}

export interface DerivedFeatureLockAccess {
  isEligible: boolean;
  loaded: boolean;
  isLockedFeature: boolean;
  hasGrant: boolean;
  isCheckingStatus: boolean;
  isBlockedByError: boolean;
  isRetrying: boolean;
  needsPin: boolean;
  canRender: boolean;
}

/**
 * Pure fail-closed access state derivation for Feature Lock guards.
 * Never allows protected content to render while status is unverified or errored.
 */
export function deriveFeatureLockAccessState({
  isEligible,
  featureKey,
  loaded,
  isLockedFeature,
  activeGrants,
  isError,
  isFetching,
  hasPreviousError = false,
  now = Date.now(),
}: DeriveFeatureLockAccessInput): DerivedFeatureLockAccess {
  const hasFeature = Boolean(featureKey);
  const effectiveLocked = isEligible && isLockedFeature;
  const hasGrant = Boolean(
    featureKey && hasValidFeatureGrant(activeGrants, featureKey, now)
  );

  // During initial fetch or automatic transient retries, neither isError nor hasPreviousError is true.
  // Once an error has been surfaced, manual retry (isFetching) keeps the error UI mounted with a Retry spinner.
  const isManualRetryInFlight = hasPreviousError && isFetching;
  const isBlockedByError =
    isEligible && hasFeature && !loaded && (isError || isManualRetryInFlight);
  const isCheckingStatus = isEligible && hasFeature && !loaded && !isBlockedByError;
  const isRetrying = isBlockedByError && isFetching;
  const needsPin = isEligible && loaded && effectiveLocked && !hasGrant;
  const canRender =
    !isEligible || !hasFeature ? true : loaded && (!effectiveLocked || hasGrant);

  return {
    isEligible,
    loaded,
    isLockedFeature: effectiveLocked,
    hasGrant,
    isCheckingStatus,
    isBlockedByError,
    isRetrying,
    needsPin,
    canRender,
  };
}
