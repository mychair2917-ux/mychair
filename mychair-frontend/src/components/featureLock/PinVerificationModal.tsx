import React, { useEffect, useRef, useState } from 'react';
import { AlertCircle, Eye, EyeOff, Lock, Timer } from 'lucide-react';

import { getFeatureLabel } from '../../config/featureLock';
import { useAppSelector } from '../../redux/hooks';
import { useVerifyFeatureLockPinMutation } from '../../redux/slices/featureLock/featureLockApi';
import { getApiErrorMessage } from '../../utils/apiErrors';
import { cn } from '../../utils/cn';
import { Button, Modal, ModalBody, ModalFooter } from '../common';

interface PinVerificationModalProps {
  open: boolean;
  featureKey: string;
  featureLabel?: string;
  onVerified?: () => void;
  onCancel: () => void;
}

interface FeatureLockApiError {
  status?: number;
  data?: {
    message?: string;
    data?: {
      retry_after_seconds?: number;
    };
  };
}

function formatCountdown(seconds: number): string {
  const safe = Math.max(0, seconds);
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  if (mins <= 0) return `${secs}s`;
  return `${mins}m ${String(secs).padStart(2, '0')}s`;
}

function parseRetrySeconds(err: FeatureLockApiError): number {
  const fromPayload = err.data?.data?.retry_after_seconds;
  if (typeof fromPayload === 'number' && fromPayload > 0) {
    return Math.ceil(fromPayload);
  }
  const msg = err.data?.message ?? '';
  const minuteMatch = msg.match(/(\d+)\s*(?:minute|min)/i);
  if (minuteMatch) {
    return Number(minuteMatch[1]) * 60;
  }
  const secMatch = msg.match(/(\d+)\s*(?:second|sec)/i);
  if (secMatch) {
    return Number(secMatch[1]);
  }
  return 300;
}

const PinVerificationModal: React.FC<PinVerificationModalProps> = ({
  open,
  featureKey,
  featureLabel,
  onVerified,
  onCancel,
}) => {
  const globalLockoutSeconds = useAppSelector(
    (state) => state.featureLock.lockoutRemainingSeconds
  );
  const [verifyPin, { isLoading }] = useVerifyFeatureLockPinMutation();

  const [pin, setPin] = useState('');
  const [showPin, setShowPin] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [lockoutSeconds, setLockoutSeconds] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const resolvedLabel = featureLabel || getFeatureLabel(featureKey);

  useEffect(() => {
    if (!open) return;
    setPin('');
    setShowPin(false);
    setErrorMessage(null);
    setLockoutSeconds(globalLockoutSeconds > 0 ? globalLockoutSeconds : 0);

    const timer = window.setTimeout(() => {
      inputRef.current?.focus();
    }, 60);

    return () => window.clearTimeout(timer);
  }, [open, featureKey, globalLockoutSeconds]);

  useEffect(() => {
    if (lockoutSeconds <= 0) return;
    const interval = window.setInterval(() => {
      setLockoutSeconds((prev) => {
        if (prev <= 1) {
          setErrorMessage(null);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => window.clearInterval(interval);
  }, [lockoutSeconds]);

  const handlePinChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    const digitsOnly = event.target.value.replace(/\D/g, '').slice(0, 4);
    setPin(digitsOnly);
    if (errorMessage && lockoutSeconds <= 0) {
      setErrorMessage(null);
    }
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (lockoutSeconds > 0 || isLoading) return;

    if (!/^\d{4}$/.test(pin)) {
      setErrorMessage('Please enter your 4-digit PIN.');
      inputRef.current?.focus();
      return;
    }

    try {
      const response = await verifyPin({
        pin,
        feature_key: featureKey,
      }).unwrap();

      if (response?.success && response?.data?.verified && response?.token) {
        setPin('');
        setErrorMessage(null);
        onVerified?.();
      } else {
        setPin('');
        setErrorMessage('Incorrect PIN. Please try again.');
        inputRef.current?.focus();
      }
    } catch (err) {
      const apiErr = err as FeatureLockApiError;
      setPin('');
      if (apiErr?.status === 429) {
        const waitSeconds = parseRetrySeconds(apiErr);
        setLockoutSeconds(waitSeconds);
        setErrorMessage(
          getApiErrorMessage(
            err,
            'Too many incorrect PIN attempts. Please wait before trying again.'
          )
        );
      } else {
        setErrorMessage(
          apiErr?.status === 403
            ? 'Incorrect PIN. Please try again.'
            : getApiErrorMessage(err, 'Incorrect PIN. Please try again.')
        );
      }
      window.setTimeout(() => {
        inputRef.current?.focus();
      }, 30);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onCancel}
      size="sm"
      isShowIcon={false}
      outsidePress={false}
      escapeKey
      className="rounded-3xl border border-[var(--color-border-soft)] bg-white shadow-card"
    >
      <form onSubmit={handleSubmit} noValidate>
        <ModalBody className="px-6 pt-7 pb-4">
          <div className="flex flex-col items-center text-center">
            <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl border border-[var(--color-brand-gold)]/25 bg-[var(--color-brand-gold-soft)]/50 text-[var(--color-brand-gold-dark)] shadow-sm">
              <Lock className="h-6 w-6" aria-hidden="true" />
            </div>

            <h2 className="text-xl font-bold text-[var(--color-text-primary)]">
              Protected Feature
            </h2>

            <p className="mt-1.5 text-sm text-[var(--color-text-secondary)]">
              This feature is protected. Enter your 4-digit PIN to continue.
            </p>

            <span className="mt-3 inline-flex items-center gap-1.5 rounded-full border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] px-3 py-1 text-xs font-semibold text-[var(--color-text-primary)]">
              <Lock className="h-3 w-3 text-[var(--color-brand-gold-dark)]" aria-hidden="true" />
              {resolvedLabel}
            </span>
          </div>

          <div className="mt-6">
            <label
              htmlFor="feature-lock-pin-input"
              className="mb-2 block text-center text-xs font-semibold uppercase tracking-wider text-[var(--color-text-secondary)]"
            >
              4-Digit PIN
            </label>

            <div className="relative mx-auto max-w-[230px]">
              <input
                ref={inputRef}
                id="feature-lock-pin-input"
                type={showPin ? 'text' : 'password'}
                inputMode="numeric"
                pattern="[0-9]*"
                maxLength={4}
                autoComplete="one-time-code"
                value={pin}
                onChange={handlePinChange}
                disabled={isLoading || lockoutSeconds > 0}
                placeholder="••••"
                aria-label="4-digit PIN"
                className={cn(
                  'h-12 w-full rounded-xl border bg-white pl-6 pr-10 text-center font-mono text-2xl font-bold tracking-[0.55em] text-[var(--color-text-primary)] placeholder:tracking-[0.45em] placeholder:text-gray-300 transition focus:outline-none focus:ring-2',
                  errorMessage
                    ? 'border-red-400 focus:border-red-500 focus:ring-red-200'
                    : 'border-[var(--color-border-soft)] focus:border-[var(--color-brand-gold)] focus:ring-[var(--color-brand-gold)]/20',
                  lockoutSeconds > 0 && 'cursor-not-allowed bg-gray-50 opacity-60'
                )}
              />

              <button
                type="button"
                onClick={() => setShowPin((prev) => !prev)}
                tabIndex={-1}
                aria-label={showPin ? 'Hide PIN' : 'Show PIN'}
                className="absolute right-2.5 top-1/2 flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-lg text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700"
              >
                {showPin ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>

            <div className="mt-3 flex justify-center gap-2.5" aria-hidden="true">
              {[0, 1, 2, 3].map((slot) => (
                <span
                  key={slot}
                  className={cn(
                    'h-2 w-2 rounded-full transition-all',
                    pin.length > slot
                      ? 'scale-110 bg-[var(--color-brand-gold)]'
                      : 'bg-gray-200'
                  )}
                />
              ))}
            </div>
          </div>

          {lockoutSeconds > 0 ? (
            <div
              role="alert"
              className="mt-4 flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-left text-xs text-amber-800"
            >
              <Timer className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" aria-hidden="true" />
              <div>
                <p className="font-semibold">
                  PIN entry temporarily locked ({formatCountdown(lockoutSeconds)})
                </p>
                {errorMessage && <p className="mt-0.5 text-amber-700">{errorMessage}</p>}
              </div>
            </div>
          ) : (
            errorMessage && (
              <div
                role="alert"
                className="mt-4 flex items-center justify-center gap-2 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs font-medium text-red-700"
              >
                <AlertCircle className="h-4 w-4 shrink-0 text-red-600" aria-hidden="true" />
                <span>{errorMessage}</span>
              </div>
            )
          )}
        </ModalBody>

        <ModalFooter className="flex-col-reverse gap-2.5 border-t border-[var(--color-border-soft)]/70 px-6 py-4 sm:flex-row sm:justify-end">
          <Button
            type="button"
            variant="secondary"
            onClick={onCancel}
            disabled={isLoading}
            className="w-full sm:w-auto"
          >
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            isLoading={isLoading}
            disabled={pin.length !== 4 || lockoutSeconds > 0 || isLoading}
            className="w-full sm:w-auto"
          >
            Verify
          </Button>
        </ModalFooter>
      </form>
    </Modal>
  );
};

export default PinVerificationModal;
