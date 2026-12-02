import React, { useState } from 'react';
import { KeyRound, Lock, ShieldCheck, SlidersHorizontal } from 'lucide-react';

import { getFeatureLabel, isFeatureLockEligibleRole } from '../../config/featureLock';
import { useAppSelector } from '../../redux/hooks';
import {
  useChangeFeatureLockPinMutation,
  useGetFeatureLockStatusQuery,
  useSetFeatureLockPinMutation,
  useUpdateFeatureLockSettingsMutation,
} from '../../redux/slices/featureLock/featureLockApi';
import { getApiErrorMessage } from '../../utils/apiErrors';
import { cn } from '../../utils/cn';
import { Button, CommonCard, FormField, PasswordInput, showToast } from '../common';
import ManageLockedFeaturesModal from './ManageLockedFeaturesModal';

const PIN_PATTERN = /^\d{4}$/;

const FeatureSecuritySection: React.FC = () => {
  const { user, token } = useAppSelector((state) => state.auth);
  const { hasPin, isEnabled, effectiveLockedFeatures, loaded } = useAppSelector(
    (state) => state.featureLock
  );

  const isEligible = Boolean(token) && isFeatureLockEligibleRole(user?.role);

  useGetFeatureLockStatusQuery(undefined, { skip: !isEligible });

  const [setPinMutation, { isLoading: isSettingPin }] = useSetFeatureLockPinMutation();
  const [changePinMutation, { isLoading: isChangingPin }] = useChangeFeatureLockPinMutation();
  const [updateSettingsMutation, { isLoading: isUpdatingSettings }] =
    useUpdateFeatureLockSettingsMutation();

  // Create PIN state
  const [createPin, setCreatePin] = useState('');
  const [createConfirmPin, setCreateConfirmPin] = useState('');
  const [createErrors, setCreateErrors] = useState<{ pin?: string; confirm?: string }>({});

  // Change PIN state
  const [currentPin, setCurrentPin] = useState('');
  const [newPin, setNewPin] = useState('');
  const [changeConfirmPin, setChangeConfirmPin] = useState('');
  const [changeErrors, setChangeErrors] = useState<{
    current?: string;
    newPin?: string;
    confirm?: string;
  }>({});

  // Manage features modal state
  const [isManageModalOpen, setIsManageModalOpen] = useState(false);
  const [enableOnModalSave, setEnableOnModalSave] = useState(false);

  if (!isEligible) {
    return null;
  }

  const sanitizePinInput = (value: string) => value.replace(/\D/g, '').slice(0, 4);

  const handleToggleLockSystem = async () => {
    if (!hasPin) {
      showToast('warning', 'Please set a 4-digit PIN before enabling Feature Lock.');
      return;
    }

    if (!isEnabled) {
      setEnableOnModalSave(true);
      setIsManageModalOpen(true);
      return;
    }

    try {
      await updateSettingsMutation({ is_enabled: false }).unwrap();
      showToast('success', 'Feature Lock System disabled.');
    } catch (err) {
      showToast('error', getApiErrorMessage(err, 'Unable to update Feature Lock status.'));
    }
  };

  const handleOpenManageModal = () => {
    if (!hasPin) {
      showToast('warning', 'Create your 4-digit PIN first to choose protected features.');
      return;
    }
    setEnableOnModalSave(false);
    setIsManageModalOpen(true);
  };

  const handleCreatePinSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    const errors: { pin?: string; confirm?: string } = {};

    if (!PIN_PATTERN.test(createPin)) {
      errors.pin = 'PIN must contain exactly 4 numeric digits.';
    }
    if (!PIN_PATTERN.test(createConfirmPin)) {
      errors.confirm = 'Confirm PIN must contain exactly 4 numeric digits.';
    } else if (createPin !== createConfirmPin) {
      errors.confirm = 'PIN and Confirm PIN do not match.';
    }

    setCreateErrors(errors);
    if (Object.keys(errors).length > 0) return;

    try {
      await setPinMutation({
        pin: createPin,
        confirm_pin: createConfirmPin,
      }).unwrap();
      setCreatePin('');
      setCreateConfirmPin('');
      setCreateErrors({});
      showToast('success', 'Your 4-digit Feature Lock PIN has been saved.');
    } catch (err) {
      showToast('error', getApiErrorMessage(err, 'Failed to save PIN. Please try again.'));
    }
  };

  const handleChangePinSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    const errors: { current?: string; newPin?: string; confirm?: string } = {};

    if (!PIN_PATTERN.test(currentPin)) {
      errors.current = 'Enter your current 4-digit PIN.';
    }
    if (!PIN_PATTERN.test(newPin)) {
      errors.newPin = 'New PIN must contain exactly 4 numeric digits.';
    }
    if (!PIN_PATTERN.test(changeConfirmPin)) {
      errors.confirm = 'Confirm PIN must contain exactly 4 numeric digits.';
    } else if (newPin !== changeConfirmPin) {
      errors.confirm = 'New PIN and Confirm PIN do not match.';
    }

    setChangeErrors(errors);
    if (Object.keys(errors).length > 0) return;

    try {
      await changePinMutation({
        current_pin: currentPin,
        new_pin: newPin,
        confirm_pin: changeConfirmPin,
      }).unwrap();
      setCurrentPin('');
      setNewPin('');
      setChangeConfirmPin('');
      setChangeErrors({});
      showToast('success', 'Feature Lock PIN updated successfully.');
    } catch (err) {
      const message = getApiErrorMessage(err, 'Failed to change PIN.');
      if (message.toLowerCase().includes('current pin') || message.toLowerCase().includes('incorrect')) {
        setChangeErrors({ current: message });
      }
      showToast('error', message);
    }
  };

  return (
    <>
      <CommonCard
        title="Feature Security / Privacy Lock"
        subtitle="Protect specific salon modules with your personal 4-digit PIN."
        loading={!loaded}
      >
        <div className="space-y-5">
          {/* Master Enable/Disable & Manage Locked Features */}
          <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60 p-4">
            <div className="flex items-center justify-between gap-3">
              <div className="flex min-w-0 items-start gap-2.5">
                <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-white text-[var(--color-brand-gold-dark)] shadow-sm">
                  <ShieldCheck className="h-4 w-4" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <p className="text-sm font-semibold text-[var(--color-text-primary)]">
                    Feature Lock System
                  </p>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {!hasPin
                      ? 'Configure a 4-digit PIN below to enable module locking.'
                      : isEnabled
                        ? `${effectiveLockedFeatures.length} ${
                            effectiveLockedFeatures.length === 1 ? 'feature' : 'features'
                          } currently PIN-protected.`
                        : 'Disabled — enable to choose features requiring PIN verification.'}
                  </p>
                </div>
              </div>

              <button
                type="button"
                role="switch"
                aria-checked={isEnabled}
                aria-label="Enable Feature Lock System"
                disabled={!hasPin || isUpdatingSettings}
                onClick={handleToggleLockSystem}
                className={cn(
                  'relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-brand-gold)] disabled:cursor-not-allowed disabled:opacity-50',
                  isEnabled ? 'bg-[var(--color-brand-gold)]' : 'bg-gray-300'
                )}
              >
                <span
                  className={cn(
                    'inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform',
                    isEnabled ? 'translate-x-6' : 'translate-x-1'
                  )}
                />
              </button>
            </div>

            {hasPin && (
              <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--color-border-soft)]/70 pt-3">
                <span
                  className={cn(
                    'inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold',
                    isEnabled
                      ? 'bg-emerald-50 text-emerald-700'
                      : 'bg-gray-100 text-gray-600'
                  )}
                >
                  <Lock className="h-3 w-3" aria-hidden="true" />
                  {isEnabled ? 'Active' : 'Inactive'}
                </span>

                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={handleOpenManageModal}
                  leftIcon={<SlidersHorizontal className="h-3.5 w-3.5" />}
                >
                  Manage Locked Features
                </Button>
              </div>
            )}

            {isEnabled && effectiveLockedFeatures.length > 0 && (
              <div className="mt-3 flex flex-wrap gap-1.5 border-t border-[var(--color-border-soft)]/70 pt-3">
                {effectiveLockedFeatures.slice(0, 8).map((key) => (
                  <span
                    key={key}
                    className="inline-flex items-center gap-1 rounded-lg border border-[var(--color-border-soft)] bg-white px-2 py-0.5 text-[11px] font-medium text-[var(--color-text-primary)]"
                  >
                    <Lock className="h-2.5 w-2.5 text-[var(--color-brand-gold-dark)]" />
                    {getFeatureLabel(key)}
                  </span>
                ))}
                {effectiveLockedFeatures.length > 8 && (
                  <span className="inline-flex items-center rounded-lg bg-white px-2 py-0.5 text-[11px] font-medium text-[var(--color-text-secondary)]">
                    +{effectiveLockedFeatures.length - 8} more
                  </span>
                )}
              </div>
            )}
          </div>

          {/* Set or Change 4-Digit PIN */}
          {!hasPin ? (
            <form onSubmit={handleCreatePinSubmit} className="space-y-4">
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-[var(--color-text-secondary)]">
                <KeyRound className="h-3.5 w-3.5 text-[var(--color-brand-gold-dark)]" />
                Create 4-Digit PIN
              </div>

              <FormField label="PIN" name="create_pin" error={createErrors.pin} touched required>
                <PasswordInput
                  id="create_pin"
                  inputMode="numeric"
                  pattern="[0-9]*"
                  maxLength={4}
                  autoComplete="new-password"
                  placeholder="Enter 4-digit PIN"
                  value={createPin}
                  onChange={(e) => {
                    setCreatePin(sanitizePinInput(e.target.value));
                    if (createErrors.pin) setCreateErrors((p) => ({ ...p, pin: undefined }));
                  }}
                />
              </FormField>

              <FormField
                label="Confirm PIN"
                name="create_confirm_pin"
                error={createErrors.confirm}
                touched
                required
              >
                <PasswordInput
                  id="create_confirm_pin"
                  inputMode="numeric"
                  pattern="[0-9]*"
                  maxLength={4}
                  autoComplete="new-password"
                  placeholder="Re-enter 4-digit PIN"
                  value={createConfirmPin}
                  onChange={(e) => {
                    setCreateConfirmPin(sanitizePinInput(e.target.value));
                    if (createErrors.confirm) {
                      setCreateErrors((p) => ({ ...p, confirm: undefined }));
                    }
                  }}
                />
              </FormField>

              <div className="flex justify-end pt-1">
                <Button type="submit" variant="primary" isLoading={isSettingPin}>
                  Save PIN
                </Button>
              </div>
            </form>
          ) : (
            <form onSubmit={handleChangePinSubmit} className="space-y-4">
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-[var(--color-text-secondary)]">
                <KeyRound className="h-3.5 w-3.5 text-[var(--color-brand-gold-dark)]" />
                Change 4-Digit PIN
              </div>

              <FormField
                label="Current PIN"
                name="current_pin"
                error={changeErrors.current}
                touched
                required
              >
                <PasswordInput
                  id="current_pin"
                  inputMode="numeric"
                  pattern="[0-9]*"
                  maxLength={4}
                  autoComplete="current-password"
                  placeholder="Enter current 4-digit PIN"
                  value={currentPin}
                  onChange={(e) => {
                    setCurrentPin(sanitizePinInput(e.target.value));
                    if (changeErrors.current) {
                      setChangeErrors((p) => ({ ...p, current: undefined }));
                    }
                  }}
                />
              </FormField>

              <FormField
                label="New PIN"
                name="new_pin"
                error={changeErrors.newPin}
                touched
                required
              >
                <PasswordInput
                  id="new_pin"
                  inputMode="numeric"
                  pattern="[0-9]*"
                  maxLength={4}
                  autoComplete="new-password"
                  placeholder="Enter new 4-digit PIN"
                  value={newPin}
                  onChange={(e) => {
                    setNewPin(sanitizePinInput(e.target.value));
                    if (changeErrors.newPin) {
                      setChangeErrors((p) => ({ ...p, newPin: undefined }));
                    }
                  }}
                />
              </FormField>

              <FormField
                label="Confirm New PIN"
                name="change_confirm_pin"
                error={changeErrors.confirm}
                touched
                required
              >
                <PasswordInput
                  id="change_confirm_pin"
                  inputMode="numeric"
                  pattern="[0-9]*"
                  maxLength={4}
                  autoComplete="new-password"
                  placeholder="Re-enter new 4-digit PIN"
                  value={changeConfirmPin}
                  onChange={(e) => {
                    setChangeConfirmPin(sanitizePinInput(e.target.value));
                    if (changeErrors.confirm) {
                      setChangeErrors((p) => ({ ...p, confirm: undefined }));
                    }
                  }}
                />
              </FormField>

              <div className="flex justify-end pt-1">
                <Button type="submit" variant="primary" isLoading={isChangingPin}>
                  Change PIN
                </Button>
              </div>
            </form>
          )}
        </div>
      </CommonCard>

      <ManageLockedFeaturesModal
        open={isManageModalOpen}
        onClose={() => {
          setIsManageModalOpen(false);
          setEnableOnModalSave(false);
        }}
        enableOnSave={enableOnModalSave}
      />
    </>
  );
};

export default FeatureSecuritySection;
