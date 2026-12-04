import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Building2,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  FileText,
  HelpCircle,
  MessageSquare,
  Phone,
  PowerOff,
  RefreshCw,
  Send,
  ShieldCheck,
  Sliders,
  Smartphone,
  Terminal,
  XCircle,
  Zap,
} from 'lucide-react';

import {
  useConfigureWhatsAppConnectionMutation,
  useConnectWhatsAppMutation,
  useDisconnectWhatsAppMutation,
  useExchangeEmbeddedSignupMutation,
  useGetWhatsAppConfigQuery,
  useGetWhatsAppStatusQuery,
  useSendTestWhatsAppMessageMutation,
  useUpdateWhatsAppSettingsMutation,
  useVerifyOwnWhatsAppNumberMutation,
} from '../../redux/slices/whatsapp/whatsappApi';
import {
  deriveWhatsAppConnectionDisplay,
  isRealWhatsAppIdentifier,
} from '../../utils/whatsappHelpers';
import { Button, CommonCard, CommonModal, Input } from '../common';
import { showToast } from '../common/Toast/toastService';

interface WhatsAppConnectionPanelProps {
  salonId: string;
  canManage: boolean;
  isSuperAdmin: boolean;
}

const FEATURE_ITEMS = [
  {
    key: 'billing_enabled',
    title: 'Billing Receipts & Invoices',
    description: 'Automatically send WhatsApp digital receipt whenever a bill is marked PAID.',
    icon: FileText,
  },
  {
    key: 'appointment_confirmations_enabled',
    title: 'Appointment Confirmations',
    description: 'Send instant WhatsApp confirmation when a new appointment is booked.',
    icon: CheckCircle2,
  },
  {
    key: 'appointment_reminders_enabled',
    title: 'Appointment Reminders',
    description: 'Dispatch scheduled reminder messages prior to customer appointments.',
    icon: Clock,
  },
  {
    key: 'birthday_messages_enabled',
    title: 'Birthday Automation',
    description: 'Automatically wish clients on their birthday using your approved template.',
    icon: Zap,
  },
  {
    key: 'marketing_enabled',
    title: 'Marketing & Promotional Campaigns',
    description: 'Allow sending segment marketing broadcasts using your configured WhatsApp sender.',
    icon: Send,
  },
] as const;

export const WhatsAppConnectionPanel: React.FC<WhatsAppConnectionPanelProps> = ({
  salonId,
  canManage,
  isSuperAdmin,
}) => {
  const { data: configRes, isLoading: isConfigLoading } = useGetWhatsAppConfigQuery();
  const {
    data: statusRes,
    isLoading: isStatusLoading,
    isError: isStatusError,
    refetch: refetchStatus,
  } = useGetWhatsAppStatusQuery({ salonId });

  const [configureConnection, { isLoading: isConfiguringMode }] =
    useConfigureWhatsAppConnectionMutation();
  const [verifyOwnNumber, { isLoading: isVerifyingOwn }] =
    useVerifyOwnWhatsAppNumberMutation();
  const [exchangeEmbeddedSignup, { isLoading: isExchanging }] =
    useExchangeEmbeddedSignupMutation();
  const [connectManualWhatsApp, { isLoading: isConnectingManual }] =
    useConnectWhatsAppMutation();
  const [disconnectWhatsApp, { isLoading: isDisconnecting }] =
    useDisconnectWhatsAppMutation();
  const [updateSettings, { isLoading: isUpdatingFeatures }] =
    useUpdateWhatsAppSettingsMutation();
  const [sendTestMessage, { isLoading: isSendingTest }] =
    useSendTestWhatsAppMessageMutation();

  const config = configRes?.data;
  const account = statusRes?.data;

  const [isLaunchingSignup, setIsLaunchingSignup] = useState(false);
  const [selectedMode, setSelectedMode] = useState<'OWN_NUMBER' | 'MYCHAIR_NUMBER'>('MYCHAIR_NUMBER');
  const [ownConnectionType, setOwnConnectionType] = useState<'API_ONLY' | 'COEXISTENCE'>('API_ONLY');

  // Own-number Fast2SMS linking form state
  const [ownPhoneNumber, setOwnPhoneNumber] = useState('');
  const [ownPhoneNumberId, setOwnPhoneNumberId] = useState('');
  const [ownWabaId, setOwnWabaId] = useState('');
  const [ownSenderId, setOwnSenderId] = useState('');
  const [ownDisplayName, setOwnDisplayName] = useState('');

  // Status feedback
  const [feedbackError, setFeedbackError] = useState('');
  const [feedbackSuccess, setFeedbackSuccess] = useState('');

  // Modals
  const [showDisconnectModal, setShowDisconnectModal] = useState(false);
  const [showTestModal, setShowTestModal] = useState(false);
  const [showHelpModal, setShowHelpModal] = useState(false);
  const [showNoConfigModal, setShowNoConfigModal] = useState(false);
  const [showDevAccordion, setShowDevAccordion] = useState(false);

  // Test send state
  const [testPhone, setTestPhone] = useState('');
  const [testResult, setTestResult] = useState<{ success?: boolean; message?: string } | null>(null);

  // Super Admin manual token connect
  const [devWabaId, setDevWabaId] = useState('');
  const [devPhoneNumberId, setDevPhoneNumberId] = useState('');
  const [devPhoneNumber, setDevPhoneNumber] = useState('');
  const [devDisplayName, setDevDisplayName] = useState('');
  const [devAccessToken, setDevAccessToken] = useState('');

  const capturedWabaIdRef = useRef('');
  const capturedPhoneIdRef = useRef('');
  const lastExchangedCodeRef = useRef('');

  useEffect(() => {
    if (!account) return;
    if (account.connection_mode === 'OWN_NUMBER') {
      setSelectedMode('OWN_NUMBER');
      if (account.connection_type === 'COEXISTENCE' || account.connection_type === 'API_ONLY') {
        setOwnConnectionType(account.connection_type);
      }
      if (isRealWhatsAppIdentifier(account.business_phone_number)) {
        setOwnPhoneNumber(account.business_phone_number || '');
      }
      if (isRealWhatsAppIdentifier(account.phone_number_id)) {
        setOwnPhoneNumberId(account.phone_number_id || '');
      }
      if (isRealWhatsAppIdentifier(account.waba_id)) {
        setOwnWabaId(account.waba_id || '');
      }
      if (account.fast2sms_sender_id) {
        setOwnSenderId(account.fast2sms_sender_id);
      }
      if (account.display_name) {
        setOwnDisplayName(account.display_name);
      }
    } else if (account.connection_mode === 'MYCHAIR_NUMBER') {
      setSelectedMode('MYCHAIR_NUMBER');
    }
  }, [account]);

  useEffect(() => {
    const handleMetaMessage = (event: MessageEvent) => {
      if (
        event.origin !== 'https://www.facebook.com' &&
        event.origin !== 'https://web.facebook.com'
      ) {
        return;
      }
      try {
        const data = typeof event.data === 'string' ? JSON.parse(event.data) : event.data;
        if (data?.type === 'WA_EMBEDDED_SIGNUP') {
          if (data.event === 'FINISH') {
            const { waba_id, phone_number_id } = data.data || {};
            if (waba_id) capturedWabaIdRef.current = waba_id;
            if (phone_number_id) capturedPhoneIdRef.current = phone_number_id;
          } else if (data.event === 'ERROR') {
            setFeedbackError(data.error_message || data.error || 'Meta Embedded Signup failed.');
            setIsLaunchingSignup(false);
          }
        }
      } catch {
        // Ignore unrelated window messages
      }
    };

    window.addEventListener('message', handleMetaMessage);
    return () => window.removeEventListener('message', handleMetaMessage);
  }, []);

  useEffect(() => {
    const win = window as unknown as {
      FB?: {
        init: (opts: Record<string, unknown>) => void;
        login: (cb: (res: Record<string, unknown>) => void, opts: Record<string, unknown>) => void;
      };
      fbAsyncInit?: () => void;
    };
    if (!config?.app_id || win.FB) return;

    win.fbAsyncInit = () => {
      win.FB?.init({
        appId: config.app_id,
        autoLogAppEvents: true,
        xfbml: true,
        version: 'v20.0',
      });
    };

    const scriptId = 'facebook-jssdk';
    if (!document.getElementById(scriptId)) {
      const js = document.createElement('script');
      js.id = scriptId;
      js.src = 'https://connect.facebook.net/en_US/sdk.js';
      js.async = true;
      js.defer = true;
      document.body.appendChild(js);
    }
  }, [config?.app_id]);

  const handleExchangeCode = async (code: string, wabaId?: string, phoneId?: string) => {
    if (!code || lastExchangedCodeRef.current === code) return;
    lastExchangedCodeRef.current = code;
    setFeedbackError('');
    setFeedbackSuccess('');

    try {
      const res = await exchangeEmbeddedSignup({
        salon_id: salonId,
        code,
        waba_id: wabaId || undefined,
        phone_number_id: phoneId || undefined,
      }).unwrap();
      if (res.success) {
        setFeedbackSuccess(
          'Onboarding exchange submitted. Check the connection status badge above for live verification state.'
        );
        showToast('success', 'WhatsApp Embedded Signup completed');
      }
    } catch (err: unknown) {
      const msg =
        (err as { data?: { detail?: string } })?.data?.detail ||
        'Failed to complete Embedded Signup exchange.';
      setFeedbackError(msg);
      showToast('error', msg);
    }
  };

  const handleLaunchEmbeddedSignup = () => {
    if (!canManage) return;
    setFeedbackError('');
    setFeedbackSuccess('');

    if (!config?.configured || !config?.config_id) {
      setShowNoConfigModal(true);
      return;
    }

    const win = window as unknown as {
      FB?: {
        login: (cb: (res: { status?: string; authResponse?: { code?: string } }) => void, opts: Record<string, unknown>) => void;
      };
    };

    if (!win.FB) {
      setFeedbackError('Meta Facebook SDK is not loaded yet. Refresh or check network availability.');
      return;
    }

    setIsLaunchingSignup(true);
    try {
      win.FB.login(
        (response) => {
          setIsLaunchingSignup(false);
          if (response?.authResponse?.code) {
            handleExchangeCode(
              response.authResponse.code,
              capturedWabaIdRef.current,
              capturedPhoneIdRef.current
            );
          } else if (response?.status === 'not_authorized') {
            setFeedbackError('Meta authorization was not completed.');
          } else {
            setFeedbackError('Onboarding window was closed before authorization finished.');
          }
        },
        {
          config_id: config.config_id,
          response_type: 'code',
          override_default_response_type: true,
          extras: { setup: {}, sessionInfoVersion: 3 },
        }
      );
    } catch (err: unknown) {
      setIsLaunchingSignup(false);
      setFeedbackError(
        err instanceof Error ? err.message : 'Failed to start Meta Embedded Signup flow.'
      );
    }
  };

  const handleEnableSharedMode = async () => {
    if (!canManage) return;
    setFeedbackError('');
    setFeedbackSuccess('');
    try {
      const res = await configureConnection({
        salon_id: salonId,
        connection_mode: 'MYCHAIR_NUMBER',
        connection_type: 'SHARED_CENTRAL',
      }).unwrap();
      const statusMsg =
        res.data?.status === 'CONNECTED'
          ? 'Enabled MyChair Shared WhatsApp Number for this salon.'
          : res.data?.last_error || 'Shared number mode saved (pending central number configuration).';
      setFeedbackSuccess(statusMsg);
      showToast('success', 'Switched to MyChair Shared WhatsApp Number');
    } catch (err: unknown) {
      const msg =
        (err as { data?: { detail?: string } })?.data?.detail ||
        'Failed to enable MyChair Shared WhatsApp Number.';
      setFeedbackError(msg);
      showToast('error', msg);
    }
  };

  const handleSaveOwnNumberConnection = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage) return;
    setFeedbackError('');
    setFeedbackSuccess('');

    if (!ownPhoneNumber.trim() || !ownPhoneNumberId.trim()) {
      setFeedbackError('Both Business WhatsApp Phone Number and Phone Number ID are required.');
      return;
    }

    try {
      const res = await configureConnection({
        salon_id: salonId,
        connection_mode: 'OWN_NUMBER',
        connection_type: ownConnectionType,
        phone_number: ownPhoneNumber.trim(),
        phone_number_id: ownPhoneNumberId.trim(),
        waba_id: ownWabaId.trim() || undefined,
        fast2sms_sender_id: ownSenderId.trim() || undefined,
        display_name: ownDisplayName.trim() || undefined,
        verify_with_provider: true,
      }).unwrap();

      if (res.data?.status === 'CONNECTED') {
        setFeedbackSuccess('Own WhatsApp number verified and connected cleanly.');
        showToast('success', 'Own WhatsApp number connected');
      } else {
        setFeedbackSuccess(
          res.data?.last_error ||
            `Own-number configuration saved with status: ${res.data?.status || 'PENDING'}. Complete provider verification before sending.`
        );
        showToast('info', 'Own number saved; verification pending');
      }
    } catch (err: unknown) {
      const msg =
        (err as { data?: { detail?: string } })?.data?.detail ||
        'Failed to configure own WhatsApp number.';
      setFeedbackError(msg);
      showToast('error', msg);
    }
  };

  const handleVerifyOwnNumber = async () => {
    if (!canManage) return;
    setFeedbackError('');
    setFeedbackSuccess('');
    try {
      const res = await verifyOwnNumber({ salonId }).unwrap();
      if (res.data?.status === 'CONNECTED') {
        setFeedbackSuccess('Number verified cleanly with Fast2SMS.');
        showToast('success', 'Own WhatsApp number verified');
      } else {
        setFeedbackError(
          res.data?.last_error ||
            `Verification returned status: ${res.data?.status || 'VERIFICATION_REQUIRED'}`
        );
      }
    } catch (err: unknown) {
      const msg =
        (err as { data?: { detail?: string } })?.data?.detail ||
        'Own-number verification failed.';
      setFeedbackError(msg);
    }
  };

  const handleConfirmDisconnect = async () => {
    if (!canManage) return;
    setFeedbackError('');
    setFeedbackSuccess('');
    try {
      await disconnectWhatsApp({ salonId }).unwrap();
      setShowDisconnectModal(false);
      setFeedbackSuccess('Salon WhatsApp connection has been disconnected.');
      showToast('success', 'WhatsApp disconnected');
    } catch (err: unknown) {
      const msg =
        (err as { data?: { detail?: string } })?.data?.detail ||
        'Failed to disconnect WhatsApp.';
      setFeedbackError(msg);
      showToast('error', msg);
    }
  };

  const handleToggleFeature = async (featureKey: string, currentValue: boolean) => {
    if (!canManage || !account) return;
    try {
      await updateSettings({
        salon_id: salonId,
        features: { [featureKey]: !currentValue },
      }).unwrap();
      showToast('success', 'Automation preference updated');
    } catch (err: unknown) {
      const msg =
        (err as { data?: { detail?: string } })?.data?.detail ||
        'Failed to update automation setting.';
      showToast('error', msg);
    }
  };

  const handleSendTest = async (e: React.FormEvent) => {
    e.preventDefault();
    setTestResult(null);
    if (!testPhone.trim()) return;
    try {
      const res = await sendTestMessage({
        salon_id: salonId,
        recipient_phone: testPhone.trim(),
      }).unwrap();
      if (res.data?.status === 'SENT' || res.data?.status === 'QUEUED') {
        setTestResult({
          success: true,
          message: `Test message ${res.data.status.toLowerCase()} to ${res.data.phone_number}. Provider ID: ${res.data.provider_message_id || res.data.wamid || 'queued'}`,
        });
      } else {
        setTestResult({
          success: false,
          message: res.data?.error_message || 'Failed to send test message.',
        });
      }
    } catch (err: unknown) {
      setTestResult({
        success: false,
        message:
          (err as { data?: { detail?: string } })?.data?.detail ||
          'Test dispatch request failed.',
      });
    }
  };

  const handleDevConnect = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!isSuperAdmin) return;
    setFeedbackError('');
    setFeedbackSuccess('');
    try {
      await connectManualWhatsApp({
        salon_id: salonId,
        waba_id: devWabaId.trim(),
        phone_number_id: devPhoneNumberId.trim(),
        business_phone_number: devPhoneNumber.trim(),
        display_name: devDisplayName.trim() || 'Salon WhatsApp',
        access_token: devAccessToken.trim(),
        connection_type: ownConnectionType,
      }).unwrap();
      setFeedbackSuccess('Manual developer connection saved.');
      setDevAccessToken('');
    } catch (err: unknown) {
      setFeedbackError(
        (err as { data?: { detail?: string } })?.data?.detail ||
          'Manual developer connect failed.'
      );
    }
  };

  if (isStatusLoading || isConfigLoading) {
    return (
      <CommonCard>
        <div className="flex items-center justify-center py-10 text-sm text-[var(--color-text-secondary)]">
          <RefreshCw className="mr-2 h-5 w-5 animate-spin text-[var(--color-brand-gold-dark)]" />
          Loading WhatsApp integration status...
        </div>
      </CommonCard>
    );
  }

  if (isStatusError) {
    return (
      <CommonCard>
        <div className="flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-center">
          <div className="flex items-start gap-3 text-red-700">
            <XCircle className="mt-0.5 h-5 w-5 shrink-0" />
            <div>
              <h4 className="font-semibold">Unable to load WhatsApp configuration</h4>
              <p className="text-xs text-red-600">
                Ensure you have permission to view this salon&apos;s WhatsApp settings and try again.
              </p>
            </div>
          </div>
          <Button variant="secondary" size="sm" onClick={() => refetchStatus()}>
            Retry
          </Button>
        </div>
      </CommonCard>
    );
  }

  const displayState = deriveWhatsAppConnectionDisplay(account, {
    isConnecting: isLaunchingSignup || isExchanging || isConfiguringMode || isVerifyingOwn,
  });

  const badgeToneClasses: Record<typeof displayState.tone, string> = {
    success: 'border-emerald-200 bg-emerald-50 text-emerald-700',
    warning: 'border-amber-200 bg-amber-50 text-amber-800',
    danger: 'border-red-200 bg-red-50 text-red-700',
    info: 'border-blue-200 bg-blue-50 text-blue-700',
    neutral: 'border-[var(--color-border-strong)] bg-[var(--color-surface-muted)] text-[var(--color-text-secondary)]',
  };

  const isOwnMode = account?.connection_mode === 'OWN_NUMBER';
  const canSendMessages = displayState.isConnected;
  const sharedCentralNumber =
    account?.central_phone_number ||
    config?.central_phone_number ||
    (!isOwnMode ? account?.sender_number : null) ||
    null;
  const senderDisplay = isOwnMode
    ? account?.sender_number || account?.business_phone_number || 'Not linked yet'
    : sharedCentralNumber
      ? `${sharedCentralNumber} (MyChair Shared Number)`
      : config?.central_number_available
        ? 'MyChair Shared Central Number'
        : 'Central number pending setup';

  return (
    <div className="space-y-6">
      {/* Status Overview Banner */}
      <CommonCard
        title={
          <div className="flex flex-wrap items-center gap-3">
            <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-50 text-emerald-700">
              <MessageSquare className="h-5 w-5" />
            </span>
            <div>
              <div className="flex flex-wrap items-center gap-2.5">
                <span className="text-lg font-semibold text-[var(--color-text-primary)]">
                  WhatsApp Multi-Salon Connection
                </span>
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-0.5 text-xs font-semibold ${badgeToneClasses[displayState.tone]}`}
                >
                  {displayState.label === 'Connected' && <CheckCircle2 className="h-3.5 w-3.5" />}
                  {displayState.label === 'Pending Verification' && <AlertTriangle className="h-3.5 w-3.5" />}
                  {displayState.label === 'Failed' && <XCircle className="h-3.5 w-3.5" />}
                  {displayState.label === 'Connecting' && <RefreshCw className="h-3.5 w-3.5 animate-spin" />}
                  {displayState.label}
                </span>
              </div>
              <p className="mt-0.5 text-xs font-normal text-[var(--color-text-secondary)]">
                Provider: <strong className="uppercase">{account?.provider || config?.provider || 'fast2sms'}</strong>
                {' · '}
                Mode:{' '}
                <strong>
                  {isOwnMode
                    ? `Own Number (${account?.connection_type === 'COEXISTENCE' ? 'Coexistence' : 'API-Only'})`
                    : 'MyChair Shared Number'}
                </strong>
              </p>
            </div>
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" size="sm" onClick={() => setShowHelpModal(true)}>
              <HelpCircle className="h-4 w-4" />
              Setup Guide
            </Button>
            {canSendMessages && canManage && (
              <Button variant="outline" size="sm" onClick={() => setShowTestModal(true)}>
                <Send className="h-4 w-4" />
                Send Test Message
              </Button>
            )}
            {isOwnMode && !displayState.isConnected && canManage && (
              <Button
                variant="secondary"
                size="sm"
                onClick={handleVerifyOwnNumber}
                isLoading={isVerifyingOwn}
              >
                <RefreshCw className="h-4 w-4" />
                Verify Number
              </Button>
            )}
            {canManage && (account?.status === 'CONNECTED' || isOwnMode) && (
              <Button
                variant="danger"
                size="sm"
                onClick={() => setShowDisconnectModal(true)}
                disabled={isDisconnecting}
              >
                <PowerOff className="h-4 w-4" />
                Disconnect
              </Button>
            )}
          </div>
        }
      >
        {!canManage && (
          <div className="mb-4 rounded-2xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-800">
            You have read-only access to WhatsApp settings. Only Salon Owner or Salon Admin can change connection modes or disconnect numbers.
          </div>
        )}

        {feedbackError && (
          <div className="mb-4 flex items-start gap-2.5 rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            <XCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{feedbackError}</span>
          </div>
        )}

        {feedbackSuccess && (
          <div className="mb-4 flex items-start gap-2.5 rounded-2xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-700">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{feedbackSuccess}</span>
          </div>
        )}

        {account?.last_error && !displayState.isConnected && (
          <div className="mb-4 flex items-start gap-2.5 rounded-2xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
            <div>
              <div className="font-semibold">Provider / Verification Notice</div>
              <div>{account.last_error}</div>
            </div>
          </div>
        )}

        {/* Active Connection Details Grid */}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-3.5">
            <div className="text-xs font-medium text-[var(--color-text-secondary)]">Sender Number</div>
            <div className="mt-1 flex items-center gap-2 text-sm font-semibold text-[var(--color-text-primary)]">
              <Phone className="h-4 w-4 text-[var(--color-brand-gold-dark)]" />
              <span>{senderDisplay}</span>
            </div>
          </div>

          <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-3.5">
            <div className="text-xs font-medium text-[var(--color-text-secondary)]">Connection Type</div>
            <div className="mt-1 flex items-center gap-2 text-sm font-semibold text-[var(--color-text-primary)]">
              <Building2 className="h-4 w-4 text-[var(--color-brand-gold-dark)]" />
              <span>
                {isOwnMode
                  ? account?.connection_type === 'COEXISTENCE'
                    ? 'Own Number · Coexistence'
                    : 'Own Number · API-Only'
                  : 'Shared MyChair Central'}
              </span>
            </div>
            {isOwnMode && account?.connection_type === 'COEXISTENCE' && (
              <div className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
                Coexistence:{' '}
                <strong className={displayState.isCoexistenceActive ? 'text-emerald-700' : 'text-amber-700'}>
                  {displayState.isCoexistenceActive
                    ? 'Verified & Eligible'
                    : account?.coexistence_status || 'Unverified / Pending'}
                </strong>
              </div>
            )}
          </div>

          <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-3.5">
            <div className="text-xs font-medium text-[var(--color-text-secondary)]">Verification & Quality</div>
            <div className="mt-1 flex items-center gap-2 text-sm font-semibold text-[var(--color-text-primary)]">
              <ShieldCheck className="h-4 w-4 text-emerald-600" />
              <span>{account?.verification_status || 'UNVERIFIED'}</span>
            </div>
            {account?.quality_rating && (
              <div className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
                Quality: {account.quality_rating} · {account.messaging_limit || 'Standard'}
              </div>
            )}
          </div>

          <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-3.5">
            <div className="text-xs font-medium text-[var(--color-text-secondary)]">Provider Identifiers</div>
            <div className="mt-1 space-y-0.5 text-xs text-[var(--color-text-primary)]">
              <div className="truncate font-mono">
                Phone ID: {isOwnMode ? account?.phone_number_id || '-' : 'Platform Managed'}
              </div>
              <div className="truncate font-mono text-[var(--color-text-secondary)]">
                {account?.fast2sms_sender_id
                  ? `Sender ID: ${account.fast2sms_sender_id}`
                  : account?.waba_id
                    ? `WABA: ${account.waba_id}`
                    : 'Credentials stored securely on backend'}
              </div>
            </div>
          </div>
        </div>
      </CommonCard>

      {/* Two-Mode Selection */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        {/* Option A: Salon Own Number */}
        <CommonCard
          className={
            selectedMode === 'OWN_NUMBER'
              ? 'ring-2 ring-[var(--color-brand-gold)]'
              : ''
          }
          title={
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-2">
                <Smartphone className="h-5 w-5 text-[var(--color-brand-gold-dark)]" />
                Option A: Connect My Own WhatsApp Number
              </span>
              {account?.connection_mode === 'OWN_NUMBER' && (
                <span className="rounded-full bg-[var(--color-surface-muted)] px-2.5 py-0.5 text-xs font-semibold text-[var(--color-brand-gold-dark)]">
                  Active Selection
                </span>
              )}
            </div>
          }
          subtitle="Send automated receipts and reminders from your salon's dedicated WhatsApp Business number via MyChair's Fast2SMS account."
        >
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <button
                type="button"
                disabled={!canManage}
                onClick={() => {
                  setSelectedMode('OWN_NUMBER');
                  setOwnConnectionType('API_ONLY');
                }}
                className={`rounded-2xl border p-3 text-left transition ${
                  selectedMode === 'OWN_NUMBER' && ownConnectionType === 'API_ONLY'
                    ? 'border-[var(--color-brand-gold)] bg-[var(--color-surface-bg)]'
                    : 'border-[var(--color-border-soft)] bg-white hover:bg-[var(--color-surface-bg)]'
                }`}
              >
                <div className="text-sm font-semibold text-[var(--color-text-primary)]">API-Only Connection</div>
                <div className="mt-1 text-xs text-[var(--color-text-secondary)]">
                  Dedicated Cloud API WhatsApp number managed exclusively via MyChair & Fast2SMS.
                </div>
              </button>

              <button
                type="button"
                disabled={!canManage || config?.coexistence_supported === false}
                onClick={() => {
                  setSelectedMode('OWN_NUMBER');
                  setOwnConnectionType('COEXISTENCE');
                }}
                className={`rounded-2xl border p-3 text-left transition ${
                  selectedMode === 'OWN_NUMBER' && ownConnectionType === 'COEXISTENCE'
                    ? 'border-[var(--color-brand-gold)] bg-[var(--color-surface-bg)]'
                    : 'border-[var(--color-border-soft)] bg-white hover:bg-[var(--color-surface-bg)]'
                } disabled:cursor-not-allowed disabled:opacity-55`}
              >
                <div className="flex items-center justify-between gap-1 text-sm font-semibold text-[var(--color-text-primary)]">
                  <span>Coexistence</span>
                  {config?.coexistence_supported === false && (
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px]">Unavailable</span>
                  )}
                </div>
                <div className="mt-1 text-xs text-[var(--color-text-secondary)]">
                  Keep using the WhatsApp Business mobile app where Meta & Fast2SMS confirm Coexistence eligibility.
                </div>
              </button>
            </div>

            {ownConnectionType === 'COEXISTENCE' && (
              <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                Coexistence requires live Meta Embedded Signup + WhatsApp Business App QR pairing. MyChair will display <strong>Pending Verification</strong> until Fast2SMS confirms Coexistence eligibility.
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2 pt-1">
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={!canManage}
                isLoading={isLaunchingSignup || isExchanging}
                onClick={handleLaunchEmbeddedSignup}
              >
                <Zap className="h-4 w-4" />
                Start Meta Embedded Signup
              </Button>
              <span className="text-xs text-[var(--color-text-secondary)]">
                or link your verified Fast2SMS WhatsApp Phone Number ID below:
              </span>
            </div>

            <form onSubmit={handleSaveOwnNumberConnection} className="space-y-3 border-t border-[var(--color-border-soft)] pt-3">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    Business WhatsApp Number *
                  </label>
                  <Input
                    type="text"
                    autoTitleCase={false}
                    disabled={!canManage}
                    placeholder="+919876543210"
                    value={ownPhoneNumber}
                    onChange={(e) => setOwnPhoneNumber(e.target.value)}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    WhatsApp Phone Number ID *
                  </label>
                  <Input
                    type="text"
                    autoTitleCase={false}
                    disabled={!canManage}
                    placeholder="e.g. 102938475610293"
                    value={ownPhoneNumberId}
                    onChange={(e) => setOwnPhoneNumberId(e.target.value)}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    WABA ID (optional)
                  </label>
                  <Input
                    type="text"
                    autoTitleCase={false}
                    disabled={!canManage}
                    placeholder="WhatsApp Business Account ID"
                    value={ownWabaId}
                    onChange={(e) => setOwnWabaId(e.target.value)}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    Salon Display Name (optional)
                  </label>
                  <Input
                    type="text"
                    autoTitleCase={false}
                    disabled={!canManage}
                    placeholder="e.g. Luxe Studio"
                    value={ownDisplayName}
                    onChange={(e) => setOwnDisplayName(e.target.value)}
                  />
                </div>
              </div>

              <div className="flex justify-end">
                <Button
                  type="submit"
                  size="sm"
                  disabled={!canManage}
                  isLoading={isConfiguringMode}
                >
                  Save & Verify Own Number
                </Button>
              </div>
            </form>
          </div>
        </CommonCard>

        {/* Option B: MyChair Shared Number */}
        <CommonCard
          className={
            selectedMode === 'MYCHAIR_NUMBER'
              ? 'ring-2 ring-[var(--color-brand-gold)]'
              : ''
          }
          title={
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-2">
                <Building2 className="h-5 w-5 text-[var(--color-brand-gold-dark)]" />
                Option B: Use MyChair WhatsApp Number
              </span>
              {account?.connection_mode === 'MYCHAIR_NUMBER' && (
                <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-semibold text-emerald-700">
                  Active Selection
                </span>
              )}
            </div>
          }
          subtitle="Start sending automated billing receipts and appointment notifications immediately without registering your own WABA."
        >
          <div className="space-y-4">
            <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-4 text-xs leading-relaxed text-[var(--color-text-secondary)]">
              <ul className="list-disc space-y-1.5 pl-4">
                <li>
                  Messages to your clients will be sent from{' '}
                  <strong className="text-[var(--color-text-primary)]">
                    MyChair&apos;s shared central WhatsApp number
                  </strong>
                  .
                </li>
                <li>
                  {sharedCentralNumber ? (
                    <span>
                      Shared Sender Number:{' '}
                      <strong className="font-mono text-emerald-700">{sharedCentralNumber}</strong>
                    </span>
                  ) : config?.central_number_available ? (
                    <span>
                      Central sender status:{' '}
                      <strong className="text-emerald-700">Available on Platform</strong>
                    </span>
                  ) : (
                    <span className="text-amber-700">
                      Central sender number is not yet configured by platform administration.
                    </span>
                  )}
                </li>
                <li>
                  Your salon&apos;s sent count, delivery metrics, cost ledger, and conversations remain{' '}
                  <strong className="text-[var(--color-text-primary)]">strictly isolated</strong> from every other salon using the shared number.
                </li>
                <li>
                  If an incoming reply cannot be safely matched to a single salon conversation, it is quarantined for Super Admin review rather than leaking across salons.
                </li>
              </ul>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
              <div className="text-xs text-[var(--color-text-secondary)]">
                Mode: <strong className="text-[var(--color-text-primary)]">MYCHAIR_NUMBER (SHARED_CENTRAL)</strong>
              </div>
              <Button
                type="button"
                variant={account?.connection_mode === 'MYCHAIR_NUMBER' ? 'secondary' : 'primary'}
                size="sm"
                disabled={!canManage}
                isLoading={isConfiguringMode}
                onClick={() => {
                  setSelectedMode('MYCHAIR_NUMBER');
                  void handleEnableSharedMode();
                }}
              >
                {account?.connection_mode === 'MYCHAIR_NUMBER'
                  ? 'Refresh Shared Mode'
                  : 'Enable MyChair WhatsApp Number'}
              </Button>
            </div>
          </div>
        </CommonCard>
      </div>

      {/* Automated Messaging Capabilities */}
      <CommonCard
        title={
          <span className="flex items-center gap-2">
            <Sliders className="h-5 w-5 text-[var(--color-brand-gold-dark)]" />
            Automated Messaging Capabilities
          </span>
        }
        subtitle="Enable or pause automated WhatsApp notifications sent from your active sender mode."
      >
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {FEATURE_ITEMS.map((item) => {
            const isEnabled = Boolean(account?.features?.[item.key] ?? true);
            const IconComp = item.icon;
            const disabledToggle = !canManage || !canSendMessages || isUpdatingFeatures;

            return (
              <div
                key={item.key}
                className={`flex items-start justify-between gap-4 rounded-2xl border p-4 transition ${
                  isEnabled
                    ? 'border-[var(--color-border-soft)] bg-white'
                    : 'border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] opacity-75'
                }`}
              >
                <div className="flex items-start gap-3">
                  <div
                    className={`rounded-xl p-2.5 ${
                      isEnabled
                        ? 'bg-[var(--color-surface-muted)] text-[var(--color-brand-gold-dark)]'
                        : 'bg-slate-100 text-slate-400'
                    }`}
                  >
                    <IconComp className="h-5 w-5" />
                  </div>
                  <div>
                    <h4 className="text-sm font-semibold text-[var(--color-text-primary)]">
                      {item.title}
                    </h4>
                    <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                      {item.description}
                    </p>
                  </div>
                </div>

                <button
                  type="button"
                  role="switch"
                  aria-checked={isEnabled}
                  aria-label={`Toggle ${item.title}`}
                  onClick={() => handleToggleFeature(item.key, isEnabled)}
                  disabled={disabledToggle}
                  className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors focus:outline-none ${
                    isEnabled ? 'bg-emerald-600' : 'bg-slate-300'
                  } disabled:cursor-not-allowed disabled:opacity-50`}
                >
                  <span
                    className={`pointer-events-none inline-block h-5 w-5 transform rounded-full bg-white shadow transition ${
                      isEnabled ? 'translate-x-5' : 'translate-x-0'
                    }`}
                  />
                </button>
              </div>
            );
          })}
        </div>
      </CommonCard>

      {/* Super Admin Legacy Manual Token Accordion */}
      {isSuperAdmin && (
        <CommonCard bodyClassName="p-0">
          <button
            type="button"
            onClick={() => setShowDevAccordion(!showDevAccordion)}
            className="flex w-full items-center justify-between px-5 py-4 text-left hover:bg-[var(--color-surface-bg)]"
          >
            <div className="flex items-center gap-3">
              <Terminal className="h-5 w-5 text-amber-600" />
              <div>
                <div className="text-sm font-semibold text-[var(--color-text-primary)]">
                  Super Admin · Manual WABA / Token Connect
                </div>
                <div className="text-xs text-[var(--color-text-secondary)]">
                  For direct Cloud API testing with an explicit access token (restricted to Super Admin).
                </div>
              </div>
            </div>
            {showDevAccordion ? (
              <ChevronUp className="h-5 w-5 text-[var(--color-text-secondary)]" />
            ) : (
              <ChevronDown className="h-5 w-5 text-[var(--color-text-secondary)]" />
            )}
          </button>

          {showDevAccordion && (
            <form
              onSubmit={handleDevConnect}
              className="space-y-3 border-t border-[var(--color-border-soft)] p-5"
            >
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    WABA ID *
                  </label>
                  <Input
                    type="text"
                    required
                    autoTitleCase={false}
                    value={devWabaId}
                    onChange={(e) => setDevWabaId(e.target.value)}
                    placeholder="109823471092837"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    Phone Number ID *
                  </label>
                  <Input
                    type="text"
                    required
                    autoTitleCase={false}
                    value={devPhoneNumberId}
                    onChange={(e) => setDevPhoneNumberId(e.target.value)}
                    placeholder="102938475610293"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    Business Phone Number *
                  </label>
                  <Input
                    type="text"
                    required
                    autoTitleCase={false}
                    value={devPhoneNumber}
                    onChange={(e) => setDevPhoneNumber(e.target.value)}
                    placeholder="+919876543210"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    Display Name
                  </label>
                  <Input
                    type="text"
                    autoTitleCase={false}
                    value={devDisplayName}
                    onChange={(e) => setDevDisplayName(e.target.value)}
                    placeholder="Salon WhatsApp"
                  />
                </div>
              </div>
              <div>
                <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                  Access Token *
                </label>
                <Input
                  type="password"
                  required
                  autoTitleCase={false}
                  value={devAccessToken}
                  onChange={(e) => setDevAccessToken(e.target.value)}
                  placeholder="Write-only token"
                />
              </div>
              <div className="flex justify-end">
                <Button type="submit" size="sm" isLoading={isConnectingManual}>
                  Save Manual Connection
                </Button>
              </div>
            </form>
          )}
        </CommonCard>
      )}

      {/* Confirmation Modal for Disconnect */}
      <CommonModal
        open={showDisconnectModal}
        onClose={() => setShowDisconnectModal(false)}
        mode="confirmation"
        title="Disconnect WhatsApp?"
        subtitle="Automated WhatsApp receipts, appointment confirmations, and reminders will stop for this salon until reconnected."
        confirmLabel="Yes, Disconnect"
        cancelLabel="Keep Connected"
        onConfirm={handleConfirmDisconnect}
        isLoading={isDisconnecting}
      >
        <p className="text-sm text-[var(--color-text-secondary)]">
          Disconnecting releases the active own-number registration cleanly while preserving historical message logs and usage records.
        </p>
      </CommonModal>

      {/* Send Test Message Modal */}
      <CommonModal
        open={showTestModal}
        onClose={() => {
          setShowTestModal(false);
          setTestResult(null);
        }}
        title="Send Test WhatsApp Message"
        subtitle="Dispatches a single test template message using this salon's active sender mode."
        footer={<></>}
      >
        <form onSubmit={handleSendTest} className="space-y-4">
          {testResult && (
            <div
              className={`rounded-xl border p-3 text-xs ${
                testResult.success
                  ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                  : 'border-red-200 bg-red-50 text-red-700'
              }`}
            >
              {testResult.message}
            </div>
          )}
          <div>
            <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
              Recipient Phone Number
            </label>
            <Input
              type="text"
              required
              autoTitleCase={false}
              placeholder="+919876543210"
              value={testPhone}
              onChange={(e) => setTestPhone(e.target.value)}
            />
          </div>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" size="sm" onClick={() => setShowTestModal(false)}>
              Close
            </Button>
            <Button type="submit" size="sm" isLoading={isSendingTest}>
              Dispatch Test Message
            </Button>
          </div>
        </form>
      </CommonModal>

      {/* Setup Not Configured Modal */}
      <CommonModal
        open={showNoConfigModal}
        onClose={() => setShowNoConfigModal(false)}
        title="Meta Embedded Signup Not Configured"
        subtitle="Meta App ID or Embedded Signup Config ID is not currently configured on the backend."
        cancelLabel="Close"
      >
        <div className="space-y-3 text-sm text-[var(--color-text-secondary)]">
          <p>
            You can still link a number registered in MyChair&apos;s Fast2SMS WhatsApp dashboard by entering your Business Phone Number and Phone Number ID in Option A, or choose <strong>Use MyChair WhatsApp Number</strong> (Option B) for immediate setup.
          </p>
        </div>
      </CommonModal>

      {/* Setup Guide Modal */}
      <CommonModal
        open={showHelpModal}
        onClose={() => setShowHelpModal(false)}
        title="WhatsApp Connection Setup Guide"
        cancelLabel="Got It"
      >
        <div className="space-y-4 text-xs leading-relaxed text-[var(--color-text-secondary)]">
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-emerald-800">
            MyChair supports both salon-owned WhatsApp Business numbers (API-only or verified Coexistence) and MyChair&apos;s shared central WhatsApp number with isolated per-salon billing and logs.
          </div>
          <div>
            <h4 className="font-semibold text-[var(--color-text-primary)]">
              Mode A: Salon&apos;s Own WhatsApp Number
            </h4>
            <p className="mt-1">
              Use Meta Embedded Signup or link your Fast2SMS Phone Number ID. Coexistence allows keeping the WhatsApp Business mobile app active only once Meta &amp; Fast2SMS verify Coexistence pairing.
            </p>
          </div>
          <div>
            <h4 className="font-semibold text-[var(--color-text-primary)]">
              Mode B: MyChair Shared Number
            </h4>
            <p className="mt-1">
              Recommended when your salon does not have its own WABA. Outgoing messages use MyChair&apos;s central number while usage, costs, and attributable replies stay scoped to your salon.
            </p>
          </div>
        </div>
      </CommonModal>
    </div>
  );
};

export default WhatsAppConnectionPanel;
