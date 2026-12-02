import React, { useEffect, useRef, useState } from 'react';
import { Lock, RefreshCw } from 'lucide-react';
import { useLocation, useNavigate } from 'react-router';

import {
  collectTagsForFeatures,
  getFeatureLabel,
  isFeatureEffectivelyLocked,
  isFeatureLockEligibleRole,
  resolveRouteFeatureKey,
} from '../../config/featureLock';
import { MODULES, ModuleKey, canAccessModule } from '../../config/rbac';
import { ROUTE_PATHS } from '../../constants';
import { useAppDispatch, useAppSelector } from '../../redux/hooks';
import { baseApi } from '../../redux/slices/api/baseApi';
import {
  useGetFeatureLockStatusQuery,
  useRevokeFeatureLockTokenMutation,
} from '../../redux/slices/featureLock/featureLockApi';
import {
  FeatureUnlockGrant,
  revokeFeatureGrant,
} from '../../redux/slices/featureLock/featureLockSlice';
import { Button, PageLoader } from '../common';
import PinVerificationModal from './PinVerificationModal';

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

export function useFeatureLockAccess(featureKey: string | null | undefined) {
  const { token, user } = useAppSelector((state) => state.auth);
  const { loaded, isEnabled, lockedFeatures, activeGrants } = useAppSelector(
    (state) => state.featureLock
  );

  const isEligible = Boolean(token) && isFeatureLockEligibleRole(user?.role);

  const { isError, refetch } = useGetFeatureLockStatusQuery(undefined, {
    skip: !isEligible,
  });

  const isLockedFeature =
    isEligible && isFeatureEffectivelyLocked(featureKey, isEnabled, lockedFeatures);
  const hasGrant = Boolean(featureKey && hasValidFeatureGrant(activeGrants, featureKey));
  const isCheckingStatus = isEligible && Boolean(featureKey) && !loaded && !isError;
  const isBlockedByError = isEligible && Boolean(featureKey) && !loaded && isError;
  const needsPin = isEligible && loaded && isLockedFeature && !hasGrant;
  const canRender =
    !isEligible || !featureKey ? true : loaded && (!isLockedFeature || hasGrant);

  return {
    isEligible,
    loaded,
    isLockedFeature,
    hasGrant,
    isCheckingStatus,
    isBlockedByError,
    needsPin,
    canRender,
    refetchStatus: refetch,
  };
}

interface FeatureLockGuardProps {
  module?: ModuleKey;
  children: React.ReactElement;
}

export const FeatureLockGuard: React.FC<FeatureLockGuardProps> = ({ module, children }) => {
  const location = useLocation();
  const navigate = useNavigate();
  const { user, orgId, permissions } = useAppSelector((state) => state.auth);
  const { isEnabled, lockedFeatures } = useAppSelector((state) => state.featureLock);

  const featureKey = resolveRouteFeatureKey(location.pathname, module);
  const {
    isEligible,
    isCheckingStatus,
    isBlockedByError,
    needsPin,
    canRender,
    refetchStatus,
  } = useFeatureLockAccess(featureKey);

  const [promptOpen, setPromptOpen] = useState(true);

  useEffect(() => {
    if (needsPin) {
      setPromptOpen(true);
    }
  }, [needsPin, featureKey, location.pathname]);

  if (!isEligible || !featureKey) {
    return children;
  }

  if (isCheckingStatus) {
    return <PageLoader />;
  }

  if (isBlockedByError) {
    return (
      <div className="flex min-h-[50vh] items-center justify-center p-6">
        <div className="max-w-md rounded-3xl border border-[var(--color-border-soft)] bg-white p-6 text-center shadow-card">
          <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-amber-50 text-amber-600">
            <Lock className="h-5 w-5" />
          </div>
          <h2 className="text-lg font-bold text-[var(--color-text-primary)]">
            Unable to Verify Security Status
          </h2>
          <p className="mt-1.5 text-sm text-[var(--color-text-secondary)]">
            We could not verify whether this feature requires PIN protection. Please retry before
            continuing.
          </p>
          <Button
            type="button"
            variant="primary"
            onClick={() => refetchStatus()}
            leftIcon={<RefreshCw className="h-4 w-4" />}
            className="mt-4"
          >
            Retry
          </Button>
        </div>
      </div>
    );
  }

  const handleCancel = () => {
    setPromptOpen(false);
    const dashboardLocked = isFeatureEffectivelyLocked('dashboard', isEnabled, lockedFeatures);
    const canDashboard = canAccessModule(user?.role, MODULES.DASHBOARD, permissions);
    const fallbackPath = orgId
      ? canDashboard && !dashboardLocked
        ? `/orgs/${orgId}/${ROUTE_PATHS.DASHBOARD}`
        : `/orgs/${orgId}/${ROUTE_PATHS.PROFILE}`
      : `/${ROUTE_PATHS.PROFILE}`;
    navigate(fallbackPath, { replace: true });
  };

  if (needsPin) {
    return (
      <>
        <div className="flex min-h-[55vh] items-center justify-center p-6">
          <div className="w-full max-w-md rounded-3xl border border-[var(--color-border-soft)] bg-white p-8 text-center shadow-card">
            <div className="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-[var(--color-brand-gold-soft)]/60 text-[var(--color-brand-gold-dark)]">
              <Lock className="h-6 w-6" aria-hidden="true" />
            </div>
            <h2 className="text-xl font-bold text-[var(--color-text-primary)]">
              Protected Feature
            </h2>
            <p className="mt-2 text-sm text-[var(--color-text-secondary)]">
              {getFeatureLabel(featureKey)} is PIN-protected. Enter your 4-digit PIN to view this
              page.
            </p>
            <Button
              type="button"
              variant="primary"
              onClick={() => setPromptOpen(true)}
              leftIcon={<Lock className="h-4 w-4" />}
              className="mt-5"
            >
              Enter PIN
            </Button>
          </div>
        </div>

        <PinVerificationModal
          open={promptOpen}
          featureKey={featureKey}
          onVerified={() => setPromptOpen(false)}
          onCancel={handleCancel}
        />
      </>
    );
  }

  if (!canRender) {
    return <PageLoader />;
  }

  return children;
};

interface FeatureLockTabGateProps {
  featureKey: string;
  featureLabel?: string;
  children: React.ReactNode;
  compact?: boolean;
  autoPrompt?: boolean;
  revokeOnUnmount?: boolean;
  onCancel?: () => void;
}

export const FeatureLockTabGate: React.FC<FeatureLockTabGateProps> = ({
  featureKey,
  featureLabel,
  children,
  compact = false,
  autoPrompt = true,
  revokeOnUnmount = true,
  onCancel,
}) => {
  const dispatch = useAppDispatch();
  const { activeGrants } = useAppSelector((state) => state.featureLock);
  const [revokeRemoteToken] = useRevokeFeatureLockTokenMutation();

  const { isCheckingStatus, needsPin, canRender } = useFeatureLockAccess(featureKey);
  const [modalOpen, setModalOpen] = useState(autoPrompt);

  const directGrantRef = useRef<FeatureUnlockGrant | undefined>(undefined);
  directGrantRef.current = activeGrants[featureKey];

  useEffect(() => {
    setModalOpen(needsPin && autoPrompt);
  }, [needsPin, featureKey, autoPrompt]);

  useEffect(() => {
    return () => {
      if (!revokeOnUnmount) return;
      const grant = directGrantRef.current;
      if (!grant) return;
      dispatch(revokeFeatureGrant(featureKey));
      revokeRemoteToken({ token: grant.token }).catch(() => undefined);
      const tags = collectTagsForFeatures([featureKey]);
      if (tags.length > 0) {
        dispatch(baseApi.util.invalidateTags(tags as never));
      }
    };
  }, [featureKey, revokeOnUnmount, dispatch, revokeRemoteToken]);

  if (isCheckingStatus) {
    return compact ? (
      <div className="rounded-2xl border border-[var(--color-border-soft)] bg-white p-5 text-center text-sm text-[var(--color-text-secondary)]">
        Checking security permissions...
      </div>
    ) : (
      <PageLoader />
    );
  }

  if (needsPin) {
    const resolvedLabel = featureLabel || getFeatureLabel(featureKey);
    return (
      <>
        <div
          className={
            compact
              ? 'flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-[var(--color-border-soft)] bg-white p-5 shadow-card'
              : 'flex min-h-[280px] flex-col items-center justify-center rounded-3xl border border-[var(--color-border-soft)] bg-white p-8 text-center shadow-card'
          }
        >
          <div className={compact ? 'flex items-center gap-3' : 'flex flex-col items-center'}>
            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-[var(--color-brand-gold-soft)]/60 text-[var(--color-brand-gold-dark)]">
              <Lock className="h-5 w-5" aria-hidden="true" />
            </div>
            <div className={compact ? 'text-left' : 'mt-3 text-center'}>
              <h3 className="text-base font-bold text-[var(--color-text-primary)]">
                {resolvedLabel} is Protected
              </h3>
              <p className="mt-0.5 text-sm text-[var(--color-text-secondary)]">
                Enter your 4-digit PIN to access this section.
              </p>
            </div>
          </div>
          <Button
            type="button"
            variant="primary"
            size={compact ? 'sm' : 'md'}
            onClick={() => setModalOpen(true)}
            leftIcon={<Lock className="h-4 w-4" />}
            className={compact ? '' : 'mt-4'}
          >
            Unlock Section
          </Button>
        </div>

        <PinVerificationModal
          open={modalOpen}
          featureKey={featureKey}
          featureLabel={resolvedLabel}
          onVerified={() => setModalOpen(false)}
          onCancel={() => {
            setModalOpen(false);
            onCancel?.();
          }}
        />
      </>
    );
  }

  if (!canRender) {
    return null;
  }

  return <>{children}</>;
};

export default FeatureLockGuard;
