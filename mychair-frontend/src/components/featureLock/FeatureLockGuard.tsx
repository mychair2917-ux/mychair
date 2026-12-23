import React, { useEffect, useId, useRef, useState } from 'react';
import { Lock, RefreshCw, ShieldAlert } from 'lucide-react';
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
import { cn } from '../../utils/cn';
import { Button, Modal, ModalBody, ModalFooter, PageLoader } from '../common';
import { deriveFeatureLockAccessState, hasValidFeatureGrant } from './featureLockAccess';
import PinVerificationModal from './PinVerificationModal';

export { hasValidFeatureGrant };

export function useFeatureLockAccess(featureKey: string | null | undefined) {
  const { token, user } = useAppSelector((state) => state.auth);
  const { loaded, isEnabled, lockedFeatures, activeGrants } = useAppSelector(
    (state) => state.featureLock
  );

  const isEligible = Boolean(token) && isFeatureLockEligibleRole(user?.role);

  const { isError, isFetching, refetch } = useGetFeatureLockStatusQuery(undefined, {
    skip: !isEligible,
    refetchOnReconnect: true,
  });

  const [hasPreviousError, setHasPreviousError] = useState(false);

  useEffect(() => {
    if (!isEligible || !featureKey || loaded) {
      setHasPreviousError(false);
    } else if (isError) {
      setHasPreviousError(true);
    }
  }, [isEligible, featureKey, loaded, isError]);

  const isLockedFeature =
    isEligible && isFeatureEffectivelyLocked(featureKey, isEnabled, lockedFeatures);

  const access = deriveFeatureLockAccessState({
    isEligible,
    featureKey,
    loaded,
    isLockedFeature,
    activeGrants,
    isError,
    isFetching,
    hasPreviousError,
  });

  return {
    ...access,
    refetchStatus: refetch,
  };
}

interface SecurityStatusErrorContentProps {
  titleId?: string;
  featureLabel?: string;
  compact?: boolean;
}

const SecurityStatusErrorContent: React.FC<SecurityStatusErrorContentProps> = ({
  titleId,
  featureLabel,
  compact = false,
}) => (
  <div
    className={cn(
      'min-w-0',
      compact ? 'flex items-start gap-3 sm:items-center' : 'flex flex-col items-center text-center'
    )}
  >
    <div
      className={cn(
        'flex shrink-0 items-center justify-center rounded-2xl border border-amber-500/25 bg-amber-50 text-amber-600 shadow-sm [[data-theme=dark]_&]:border-amber-400/30 [[data-theme=dark]_&]:bg-amber-950/50 [[data-theme=dark]_&]:text-amber-300',
        compact ? 'h-11 w-11' : 'mb-4 h-14 w-14'
      )}
    >
      <ShieldAlert className={compact ? 'h-5 w-5' : 'h-6 w-6'} aria-hidden="true" />
    </div>
    <div className={cn('min-w-0', compact ? 'text-left' : 'text-center')}>
      <h2
        id={titleId}
        className={cn(
          'font-bold text-[var(--color-text-primary)] break-words [[data-theme=dark]_&]:text-[#f8f7f3]',
          compact ? 'text-base' : 'text-lg sm:text-xl'
        )}
      >
        Unable to Verify Security Status
      </h2>
      <p className="mt-2 text-sm leading-relaxed text-[var(--color-text-secondary)] break-words [[data-theme=dark]_&]:text-[#cbc6bb]">
        We could not verify whether this feature requires PIN protection. Please retry before
        continuing.
      </p>
      {featureLabel && !compact && (
        <span className="mt-3 inline-flex max-w-full items-center gap-1.5 rounded-full border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] px-3 py-1 text-xs font-semibold text-[var(--color-text-primary)] [[data-theme=dark]_&]:border-white/10 [[data-theme=dark]_&]:bg-[#252522] [[data-theme=dark]_&]:text-[#f8f7f3]">
          <Lock
            className="h-3 w-3 shrink-0 text-[var(--color-brand-gold-dark)] [[data-theme=dark]_&]:text-[var(--color-brand-gold-light)]"
            aria-hidden="true"
          />
          <span className="truncate">{featureLabel}</span>
        </span>
      )}
    </div>
  </div>
);

interface SecurityStatusErrorCardProps {
  featureLabel?: string;
  compact?: boolean;
  isRetrying: boolean;
  onRetry: () => void;
  onOpenPopup?: () => void;
}

const SecurityStatusErrorCard: React.FC<SecurityStatusErrorCardProps> = ({
  featureLabel,
  compact = false,
  isRetrying,
  onRetry,
  onOpenPopup,
}) => (
  <div
    role="alert"
    aria-live="polite"
    className={cn(
      'w-full min-w-0',
      compact
        ? 'flex flex-col gap-4 rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-card)] p-4 shadow-card sm:flex-row sm:items-center sm:justify-between sm:p-5 [[data-theme=dark]_&]:border-white/10 [[data-theme=dark]_&]:bg-[#1c1c1a]'
        : 'mx-auto flex w-full max-w-md flex-col items-center rounded-3xl border border-[var(--color-border-soft)] bg-[var(--color-surface-card)] p-5 text-center shadow-card sm:p-8 [[data-theme=dark]_&]:border-white/10 [[data-theme=dark]_&]:bg-[#1c1c1a]'
    )}
  >
    <SecurityStatusErrorContent featureLabel={featureLabel} compact={compact} />

    <div
      className={cn(
        'flex w-full shrink-0 flex-col-reverse gap-2.5 sm:w-auto sm:flex-row sm:items-center',
        !compact && 'mt-5 sm:justify-center'
      )}
    >
      {onOpenPopup && !compact && (
        <Button
          type="button"
          variant="secondary"
          onClick={onOpenPopup}
          disabled={isRetrying}
          className="w-full sm:w-auto [[data-theme=dark]_&]:border-white/15 [[data-theme=dark]_&]:bg-[#272724] [[data-theme=dark]_&]:text-[#f8f7f3] [[data-theme=dark]_&]:hover:bg-[#32322e]"
        >
          View Details
        </Button>
      )}
      <Button
        type="button"
        variant="primary"
        size={compact ? 'sm' : 'md'}
        isLoading={isRetrying}
        loadingText="Retrying..."
        disabled={isRetrying}
        onClick={onRetry}
        leftIcon={<RefreshCw className="h-4 w-4" />}
        className="w-full sm:w-auto"
      >
        Retry
      </Button>
    </div>
  </div>
);

interface SecurityStatusErrorModalProps {
  open: boolean;
  featureLabel: string;
  isRetrying: boolean;
  onRetry: () => void;
  onClose: () => void;
}

const SecurityStatusErrorModal: React.FC<SecurityStatusErrorModalProps> = ({
  open,
  featureLabel,
  isRetrying,
  onRetry,
  onClose,
}) => {
  const titleId = useId();

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="sm"
      isShowIcon={false}
      outsidePress={false}
      escapeKey={!isRetrying}
      aria-labelledby={titleId}
      className={cn(
        'w-full max-w-[min(28rem,calc(100vw-1.5rem))] sm:max-w-md',
        'rounded-3xl border border-[var(--color-border-soft)] bg-[var(--color-surface-card)] shadow-card',
        'max-h-[calc(100dvh-1.5rem)] sm:max-h-[90dvh]',
        '[[data-theme=dark]_&]:border-white/10 [[data-theme=dark]_&]:bg-[#1c1c1a]'
      )}
    >
      <ModalBody className="px-5 pt-6 pb-4 sm:px-6 sm:pt-7">
        <SecurityStatusErrorContent titleId={titleId} featureLabel={featureLabel} />
      </ModalBody>

      <ModalFooter className="flex-col-reverse gap-2.5 border-t border-[var(--color-border-soft)]/70 px-5 pt-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:flex-row sm:justify-end sm:px-6 [[data-theme=dark]_&]:border-white/10">
        <Button
          type="button"
          variant="secondary"
          onClick={onClose}
          disabled={isRetrying}
          className="w-full sm:w-auto [[data-theme=dark]_&]:border-white/15 [[data-theme=dark]_&]:bg-[#272724] [[data-theme=dark]_&]:text-[#f8f7f3] [[data-theme=dark]_&]:hover:bg-[#32322e]"
        >
          Dismiss
        </Button>
        <Button
          type="button"
          variant="primary"
          isLoading={isRetrying}
          loadingText="Retrying..."
          disabled={isRetrying}
          onClick={onRetry}
          leftIcon={<RefreshCw className="h-4 w-4" />}
          className="w-full sm:w-auto"
        >
          Retry
        </Button>
      </ModalFooter>
    </Modal>
  );
};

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
    isRetrying,
    needsPin,
    canRender,
    refetchStatus,
  } = useFeatureLockAccess(featureKey);

  const [promptOpen, setPromptOpen] = useState(true);
  const [errorModalOpen, setErrorModalOpen] = useState(true);

  useEffect(() => {
    if (needsPin) {
      setPromptOpen(true);
    }
  }, [needsPin, featureKey, location.pathname]);

  useEffect(() => {
    if (isBlockedByError) {
      setErrorModalOpen(true);
    }
  }, [isBlockedByError, featureKey, location.pathname]);

  if (!isEligible || !featureKey) {
    return children;
  }

  if (isCheckingStatus) {
    return <PageLoader />;
  }

  if (isBlockedByError) {
    const resolvedLabel = getFeatureLabel(featureKey);
    const handleRetry = () => {
      if (isRetrying) return;
      void refetchStatus();
    };

    return (
      <>
        <div className="flex min-h-[50vh] w-full items-center justify-center px-[max(0.75rem,env(safe-area-inset-left))] py-6 pr-[max(0.75rem,env(safe-area-inset-right))] sm:px-6">
          <SecurityStatusErrorCard
            featureLabel={resolvedLabel}
            isRetrying={isRetrying}
            onRetry={handleRetry}
            onOpenPopup={!errorModalOpen ? () => setErrorModalOpen(true) : undefined}
          />
        </div>

        <SecurityStatusErrorModal
          open={errorModalOpen}
          featureLabel={resolvedLabel}
          isRetrying={isRetrying}
          onRetry={handleRetry}
          onClose={() => {
            if (!isRetrying) {
              setErrorModalOpen(false);
            }
          }}
        />
      </>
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
        <div className="flex min-h-[55vh] w-full items-center justify-center p-4 sm:p-6">
          <div className="w-full max-w-md rounded-3xl border border-[var(--color-border-soft)] bg-[var(--color-surface-card)] p-6 text-center shadow-card sm:p-8 [[data-theme=dark]_&]:border-white/10 [[data-theme=dark]_&]:bg-[#1c1c1a]">
            <div className="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-2xl border border-[var(--color-brand-gold)]/25 bg-[var(--color-brand-gold)]/12 text-[var(--color-brand-gold-dark)] [[data-theme=dark]_&]:border-[var(--color-brand-gold)]/30 [[data-theme=dark]_&]:bg-[var(--color-brand-gold)]/18 [[data-theme=dark]_&]:text-[var(--color-brand-gold-light)]">
              <Lock className="h-6 w-6" aria-hidden="true" />
            </div>
            <h2 className="text-lg font-bold text-[var(--color-text-primary)] sm:text-xl [[data-theme=dark]_&]:text-[#f8f7f3]">
              Protected Feature
            </h2>
            <p className="mt-2 text-sm text-[var(--color-text-secondary)] break-words [[data-theme=dark]_&]:text-[#cbc6bb]">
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

  const { isCheckingStatus, isBlockedByError, isRetrying, needsPin, canRender, refetchStatus } =
    useFeatureLockAccess(featureKey);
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

  if (isBlockedByError) {
    return (
      <SecurityStatusErrorCard
        featureLabel={featureLabel || getFeatureLabel(featureKey)}
        compact={compact}
        isRetrying={isRetrying}
        onRetry={() => {
          if (!isRetrying) {
            void refetchStatus();
          }
        }}
      />
    );
  }

  if (needsPin) {
    const resolvedLabel = featureLabel || getFeatureLabel(featureKey);
    return (
      <>
        <div
          className={
            compact
              ? 'flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-card)] p-4 shadow-card sm:p-5 [[data-theme=dark]_&]:border-white/10 [[data-theme=dark]_&]:bg-[#1c1c1a]'
              : 'flex min-h-[280px] flex-col items-center justify-center rounded-3xl border border-[var(--color-border-soft)] bg-[var(--color-surface-card)] p-6 text-center shadow-card sm:p-8 [[data-theme=dark]_&]:border-white/10 [[data-theme=dark]_&]:bg-[#1c1c1a]'
          }
        >
          <div className={compact ? 'flex items-center gap-3' : 'flex flex-col items-center'}>
            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl border border-[var(--color-brand-gold)]/25 bg-[var(--color-brand-gold)]/12 text-[var(--color-brand-gold-dark)] [[data-theme=dark]_&]:border-[var(--color-brand-gold)]/30 [[data-theme=dark]_&]:bg-[var(--color-brand-gold)]/18 [[data-theme=dark]_&]:text-[var(--color-brand-gold-light)]">
              <Lock className="h-5 w-5" aria-hidden="true" />
            </div>
            <div className={compact ? 'text-left' : 'mt-3 text-center'}>
              <h3 className="text-base font-bold text-[var(--color-text-primary)] [[data-theme=dark]_&]:text-[#f8f7f3]">
                {resolvedLabel} is Protected
              </h3>
              <p className="mt-0.5 text-sm text-[var(--color-text-secondary)] [[data-theme=dark]_&]:text-[#cbc6bb]">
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
