import React, { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, Lock, ShieldCheck, Unlock } from 'lucide-react';

import {
  FeatureLockCatalogItem,
  filterCatalogForUser,
  getFeatureAncestors,
  getFeatureLabel,
} from '../../config/featureLock';
import { isSuperAdmin } from '../../config/rbac';
import { useAppSelector } from '../../redux/hooks';
import { useUpdateFeatureLockSettingsMutation } from '../../redux/slices/featureLock/featureLockApi';
import { useGetSubscriptionStatusQuery } from '../../redux/slices/subscriptions/subscriptionsApi';
import { getApiErrorMessage } from '../../utils/apiErrors';
import { cn } from '../../utils/cn';
import {
  Button,
  CommonModal,
  Modal,
  ModalBody,
  ModalFooter,
  ModalHeader,
  showToast,
} from '../common';

interface ManageLockedFeaturesModalProps {
  open: boolean;
  onClose: () => void;
  enableOnSave?: boolean;
  onSaved?: () => void;
}

function collectNodeKeys(items: FeatureLockCatalogItem[]): string[] {
  const keys: string[] = [];
  for (const item of items) {
    keys.push(item.key);
    if (item.children?.length) {
      keys.push(...collectNodeKeys(item.children));
    }
  }
  return keys;
}

function collectExpandableKeys(items: FeatureLockCatalogItem[]): string[] {
  const keys: string[] = [];
  for (const item of items) {
    if (item.children?.length) {
      keys.push(item.key);
      keys.push(...collectExpandableKeys(item.children));
    }
  }
  return keys;
}

const ManageLockedFeaturesModal: React.FC<ManageLockedFeaturesModalProps> = ({
  open,
  onClose,
  enableOnSave = false,
  onSaved,
}) => {
  const { user, permissions } = useAppSelector((state) => state.auth);
  const { catalog, lockedFeatures, isEnabled } = useAppSelector((state) => state.featureLock);

  const { data: subStatus } = useGetSubscriptionStatusQuery(undefined, {
    skip: !open || isSuperAdmin(user?.role),
  });

  const [updateSettings, { isLoading: isSaving }] = useUpdateFeatureLockSettingsMutation();

  const visibleCatalog = useMemo(
    () =>
      filterCatalogForUser(
        catalog,
        user?.role,
        permissions,
        subStatus?.enabled_features ?? null
      ),
    [catalog, user?.role, permissions, subStatus?.enabled_features]
  );

  const allVisibleKeys = useMemo(() => collectNodeKeys(visibleCatalog), [visibleCatalog]);

  const [selectedKeys, setSelectedKeys] = useState<Set<string>>(() => new Set(lockedFeatures));
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(
    () => new Set(collectExpandableKeys(visibleCatalog))
  );
  const [confirmOpen, setConfirmOpen] = useState(false);

  useEffect(() => {
    if (!open) {
      setConfirmOpen(false);
      return;
    }
    setSelectedKeys(new Set(lockedFeatures));
    setExpandedGroups(new Set(collectExpandableKeys(visibleCatalog)));
  }, [open, lockedFeatures, visibleCatalog]);

  const getLockedAncestor = (featureKey: string): string | null => {
    const ancestors = getFeatureAncestors(featureKey);
    const parentLocked = ancestors.find((ancestorKey) => selectedKeys.has(ancestorKey));
    return parentLocked ?? null;
  };

  const effectiveLockedCount = useMemo(() => {
    let count = 0;
    for (const key of allVisibleKeys) {
      const hasLockedAncestor = getFeatureAncestors(key).some((anc) => selectedKeys.has(anc));
      if (selectedKeys.has(key) || hasLockedAncestor) {
        count += 1;
      }
    }
    return count;
  }, [allVisibleKeys, selectedKeys]);

  const handleToggleFeature = (featureKey: string) => {
    if (getLockedAncestor(featureKey)) return;
    setSelectedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(featureKey)) {
        next.delete(featureKey);
      } else {
        next.add(featureKey);
      }
      return next;
    });
  };

  const toggleGroupExpand = (key: string) => {
    setExpandedGroups((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
      } else {
        next.add(key);
      }
      return next;
    });
  };

  const handleSelectAll = () => {
    const topLevelKeys = visibleCatalog.map((item) => item.key);
    setSelectedKeys(new Set(topLevelKeys));
  };

  const handleClearAll = () => {
    setSelectedKeys(new Set());
  };

  const handleRequestSave = () => {
    setConfirmOpen(true);
  };

  const handleConfirmSave = async () => {
    const nextEnabled = enableOnSave ? true : isEnabled;
    try {
      await updateSettings({
        is_enabled: nextEnabled,
        locked_features: Array.from(selectedKeys),
      }).unwrap();
      showToast(
        'success',
        enableOnSave
          ? 'Feature Lock System enabled and protected features saved.'
          : 'Protected features updated successfully.'
      );
      setConfirmOpen(false);
      onSaved?.();
      onClose();
    } catch (err) {
      showToast('error', getApiErrorMessage(err, 'Failed to save protected features.'));
    }
  };

  const renderItem = (item: FeatureLockCatalogItem, depth = 0): React.ReactNode => {
    const hasChildren = Boolean(item.children?.length);
    const isExpanded = expandedGroups.has(item.key);
    const lockedByAncestor = getLockedAncestor(item.key);
    const isDirectlySelected = selectedKeys.has(item.key);
    const isEffectivelyOn = isDirectlySelected || Boolean(lockedByAncestor);

    return (
      <div
        key={item.key}
        className={cn(
          'rounded-2xl border transition-colors',
          depth === 0
            ? 'border-[var(--color-border-soft)] bg-white'
            : 'border-[var(--color-border-soft)]/80 bg-[var(--color-surface-bg)]/50'
        )}
      >
        <div className="flex items-center justify-between gap-3 px-4 py-3">
          <div className="flex min-w-0 flex-1 items-start gap-3">
            {hasChildren ? (
              <button
                type="button"
                onClick={() => toggleGroupExpand(item.key)}
                className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-lg text-[var(--color-text-secondary)] hover:bg-gray-100 hover:text-[var(--color-text-primary)]"
                aria-label={isExpanded ? `Collapse ${item.label}` : `Expand ${item.label}`}
              >
                {isExpanded ? (
                  <ChevronDown className="h-4 w-4" />
                ) : (
                  <ChevronRight className="h-4 w-4" />
                )}
              </button>
            ) : (
              <div
                className={cn(
                  'mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-lg',
                  isEffectivelyOn
                    ? 'bg-[var(--color-brand-gold-soft)]/70 text-[var(--color-brand-gold-dark)]'
                    : 'bg-gray-100 text-gray-400'
                )}
              >
                {isEffectivelyOn ? <Lock className="h-3.5 w-3.5" /> : <Unlock className="h-3.5 w-3.5" />}
              </div>
            )}

            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-sm font-semibold text-[var(--color-text-primary)]">
                  {item.label}
                </p>
                {isEffectivelyOn && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-brand-gold-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-brand-gold-dark)]">
                    <Lock className="h-3 w-3" aria-hidden="true" />
                    {lockedByAncestor
                      ? `Protected via ${getFeatureLabel(lockedByAncestor)}`
                      : 'PIN Protected'}
                  </span>
                )}
              </div>
              {item.description && (
                <p className="mt-0.5 text-xs text-[var(--color-text-secondary)]">
                  {item.description}
                </p>
              )}
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <span className="hidden text-[11px] font-semibold uppercase tracking-wide text-[var(--color-text-secondary)] sm:inline">
              {isEffectivelyOn ? 'ON' : 'OFF'}
            </span>
            <button
              type="button"
              role="switch"
              aria-checked={isEffectivelyOn}
              aria-label={`Lock ${item.label}`}
              disabled={Boolean(lockedByAncestor) || isSaving}
              onClick={() => handleToggleFeature(item.key)}
              className={cn(
                'relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-brand-gold)] disabled:cursor-not-allowed disabled:opacity-65',
                isEffectivelyOn ? 'bg-[var(--color-brand-gold)]' : 'bg-gray-300'
              )}
            >
              <span
                className={cn(
                  'inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform',
                  isEffectivelyOn ? 'translate-x-6' : 'translate-x-1'
                )}
              />
            </button>
          </div>
        </div>

        {hasChildren && isExpanded && (
          <div className="space-y-2 border-t border-[var(--color-border-soft)]/70 px-4 py-3 pl-6 sm:pl-10">
            {item.children!.map((child) => renderItem(child, depth + 1))}
          </div>
        )}
      </div>
    );
  };

  return (
    <>
      <Modal
        open={open}
        onClose={onClose}
        size="2xl"
        isShowIcon
        outsidePress={false}
        className="rounded-3xl border border-[var(--color-border-soft)] bg-white shadow-card"
      >
        <ModalHeader className="flex-col gap-1 pr-14">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[var(--color-brand-gold-soft)]/60 text-[var(--color-brand-gold-dark)]">
              <ShieldCheck className="h-5 w-5" aria-hidden="true" />
            </div>
            <div>
              <h2 className="text-lg font-bold text-[var(--color-text-primary)] sm:text-xl">
                Manage Locked Features
              </h2>
              <p className="text-xs text-[var(--color-text-secondary)] sm:text-sm">
                Toggle ON to require your 4-digit PIN whenever accessing a module or subpage.
              </p>
            </div>
          </div>
        </ModalHeader>

        <ModalBody className="space-y-4 pt-2">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] px-4 py-2.5">
            <p className="text-xs font-medium text-[var(--color-text-secondary)]">
              <span className="font-bold text-[var(--color-text-primary)]">
                {effectiveLockedCount}
              </span>{' '}
              {effectiveLockedCount === 1 ? 'feature' : 'features'} currently marked for PIN
              protection
            </p>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleSelectAll}
                className="text-xs font-semibold text-[var(--color-brand-gold-dark)] hover:underline"
              >
                Lock All
              </button>
              <span className="text-gray-300">|</span>
              <button
                type="button"
                onClick={handleClearAll}
                className="text-xs font-semibold text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] hover:underline"
              >
                Clear All
              </button>
            </div>
          </div>

          <div className="max-h-[52dvh] space-y-3 overflow-y-auto pr-1 custom-scrollbar">
            {visibleCatalog.length === 0 ? (
              <div className="rounded-2xl border border-[var(--color-border-soft)] p-6 text-center text-sm text-[var(--color-text-secondary)]">
                No configurable modules found for your account permissions.
              </div>
            ) : (
              visibleCatalog.map((item) => renderItem(item, 0))
            )}
          </div>
        </ModalBody>

        <ModalFooter className="flex-col-reverse gap-2.5 border-t border-[var(--color-border-soft)]/70 pt-4 sm:flex-row sm:justify-end">
          <Button
            type="button"
            variant="secondary"
            onClick={onClose}
            disabled={isSaving}
            className="w-full sm:w-auto"
          >
            Cancel
          </Button>
          <Button
            type="button"
            variant="primary"
            onClick={handleRequestSave}
            disabled={isSaving}
            className="w-full sm:w-auto"
          >
            Save Changes
          </Button>
        </ModalFooter>
      </Modal>

      <CommonModal
        open={confirmOpen}
        onClose={() => !isSaving && setConfirmOpen(false)}
        mode="confirmation"
        confirmVariant="primary"
        title="Apply Feature Lock Changes?"
        subtitle={
          enableOnSave
            ? 'Your Feature Lock System will be enabled immediately with these settings.'
            : 'Updated protection rules will take effect immediately.'
        }
        confirmLabel="Confirm & Save"
        cancelLabel="Back"
        onConfirm={handleConfirmSave}
        isLoading={isSaving}
      >
        <div className="rounded-xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-4 text-sm text-[var(--color-text-secondary)]">
          {effectiveLockedCount === 0 ? (
            <p>
              No features are toggled ON. Saving will leave all modules accessible without a PIN prompt
              {enableOnSave ? ' while keeping Feature Lock enabled.' : '.'}
            </p>
          ) : (
            <p>
              You have selected{' '}
              <span className="font-semibold text-[var(--color-text-primary)]">
                {effectiveLockedCount}
              </span>{' '}
              {effectiveLockedCount === 1 ? 'feature' : 'features'} for PIN protection. Locking a
              parent module automatically protects all of its subpages.
            </p>
          )}
        </div>
      </CommonModal>
    </>
  );
};

export default ManageLockedFeaturesModal;
