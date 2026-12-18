import React, { useEffect, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Building2,
  CheckCircle2,
  Eye,
  Inbox,
  KeyRound,
  RefreshCw,
  Server,
  ShieldAlert,
  Smartphone,
  Wallet,
  XCircle,
} from 'lucide-react';

import { isSuperAdmin } from '../../config/rbac';
import { useAppSelector } from '../../redux/hooks';
import {
  useAssignAdminUnassignedMessageMutation,
  useGetAdminProviderConfigQuery,
  useGetAdminSalonWhatsAppStatusesQuery,
  useGetAdminUnassignedMessagesQuery,
  useGetAdminUsageOverviewQuery,
  useGetWhatsAppStatusQuery,
  useGetWhatsAppUsageSummaryQuery,
  useSyncAdminProviderConfigMutation,
  useUpdateAdminProviderConfigMutation,
  useUpsertAdminWhatsAppTemplateMutation,
  type AdminSalonWhatsAppItem,
  type AdminUnassignedMessageItem,
  type WhatsAppUsageSummary,
} from '../../redux/slices/whatsapp/whatsappApi';
import {
  formatWhatsAppCurrency,
  getBillingPeriodOptions,
  getCurrentBillingPeriod,
} from '../../utils/whatsappHelpers';
import {
  Button,
  CommonCard,
  CommonModal,
  CommonTable,
  Input,
  Select,
  type CommonTableColumn,
} from '../common';
import { showToast } from '../common/Toast/toastService';
import { formatDateTimeIST } from '../../utils/utilities';

type AdminSubTab = 'salons' | 'usage' | 'unassigned' | 'provider';

const AdminSalonInspectorModal: React.FC<{
  salon: AdminSalonWhatsAppItem | null;
  billingPeriod?: string;
  onClose: () => void;
}> = ({ salon, billingPeriod, onClose }) => {
  const { data: statusRes, isLoading: isStatusLoading } = useGetWhatsAppStatusQuery(
    { salonId: salon?.salon_id },
    { skip: !salon?.salon_id }
  );
  const { data: usageRes, isLoading: isUsageLoading } = useGetWhatsAppUsageSummaryQuery(
    { salonId: salon?.salon_id, billingPeriod },
    { skip: !salon?.salon_id }
  );

  const acc = statusRes?.data;
  const usage = usageRes?.data;

  return (
    <CommonModal
      open={Boolean(salon)}
      onClose={onClose}
      title={salon ? `Inspect Salon · ${salon.salon_name}` : 'Inspect Salon'}
      subtitle={salon ? `Salon ID: ${salon.salon_id}` : undefined}
      size="lg"
      cancelLabel="Close"
    >
      {isStatusLoading || isUsageLoading ? (
        <div className="flex items-center justify-center py-8 text-sm text-[var(--color-text-secondary)]">
          <RefreshCw className="mr-2 h-4 w-4 animate-spin" />
          Loading salon WhatsApp diagnostics...
        </div>
      ) : (
        <div className="space-y-4 text-xs">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-3.5">
              <div className="font-semibold text-[var(--color-text-primary)]">Connection Details</div>
              <div className="mt-2 space-y-1 text-[var(--color-text-secondary)]">
                <div>Mode: <strong>{acc?.connection_mode || 'MYCHAIR_NUMBER'}</strong></div>
                <div>Type: <strong>{acc?.connection_type || 'SHARED_CENTRAL'}</strong></div>
                <div>Status: <strong>{acc?.status || 'DISCONNECTED'}</strong></div>
                <div>Verification: <strong>{acc?.verification_status || 'UNVERIFIED'}</strong></div>
                <div>Phone: <strong className="font-mono">{acc?.business_phone_number || 'Central Shared'}</strong></div>
                <div>Phone ID: <strong className="font-mono">{acc?.phone_number_id || '-'}</strong></div>
              </div>
            </div>

            <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-3.5">
              <div className="font-semibold text-[var(--color-text-primary)]">Usage Summary</div>
              <div className="mt-2 space-y-1 text-[var(--color-text-secondary)]">
                <div>Total Messages: <strong>{usage?.total_messages ?? 0}</strong></div>
                <div>Sent: <strong>{usage?.sent_messages ?? 0}</strong></div>
                <div>Delivered: <strong>{usage?.delivered_messages ?? 0}</strong></div>
                <div>Failed: <strong className="text-red-700">{usage?.failed_messages ?? 0}</strong></div>
                <div>
                  Estimated Cost:{' '}
                  <strong>{formatWhatsAppCurrency(usage?.estimated_cost, usage?.currency)}</strong>
                </div>
                <div>
                  Actual Cost:{' '}
                  <strong>{formatWhatsAppCurrency(usage?.actual_cost, usage?.currency)}</strong>
                </div>
              </div>
            </div>
          </div>
          {acc?.last_error && (
            <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-amber-900">
              <strong>Last Provider Notice:</strong> {acc.last_error}
            </div>
          )}
        </div>
      )}
    </CommonModal>
  );
};

export const AdminWhatsAppOverview: React.FC = () => {
  const user = useAppSelector((state) => state.auth.user);
  const authorized = isSuperAdmin(user?.role);

  const [activeTab, setActiveTab] = useState<AdminSubTab>('salons');
  const [billingPeriod, setBillingPeriod] = useState<string>(getCurrentBillingPeriod());
  const [unassignedPage, setUnassignedPage] = useState(1);
  const [inspectSalon, setInspectSalon] = useState<AdminSalonWhatsAppItem | null>(null);
  const [assignSelections, setAssignSelections] = useState<Record<string, string>>({});

  // Provider Config write-only secret inputs & metadata
  const [centralPhone, setCentralPhone] = useState('');
  const [centralPhoneId, setCentralPhoneId] = useState('');
  const [centralWabaId, setCentralWabaId] = useState('');
  const [centralSenderId, setCentralSenderId] = useState('');
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [webhookSecretInput, setWebhookSecretInput] = useState('');
  const [coexistenceSupported, setCoexistenceSupported] = useState(true);
  const [providerFormInitialized, setProviderFormInitialized] = useState(false);

  // Admin template upsert modal/form
  const [showTemplateModal, setShowTemplateModal] = useState(false);
  const [tplName, setTplName] = useState('');
  const [tplProviderId, setTplProviderId] = useState('');
  const [tplCategory, setTplCategory] = useState<'UTILITY' | 'MARKETING' | 'AUTHENTICATION'>('UTILITY');
  const [tplApproval, setTplApproval] = useState<'APPROVED' | 'PENDING' | 'REJECTED'>('APPROVED');
  const [tplLanguage, setTplLanguage] = useState('en');
  const [tplBody, setTplBody] = useState('');

  const effectivePeriod = billingPeriod === 'ALL' ? undefined : billingPeriod;
  const periodOptions = [
    { value: 'ALL', label: 'All Billing Periods' },
    ...getBillingPeriodOptions(6),
  ];

  const {
    data: salonsRes,
    isLoading: isSalonsLoading,
    refetch: refetchSalons,
  } = useGetAdminSalonWhatsAppStatusesQuery(undefined, { skip: !authorized });

  const {
    data: usageOverviewRes,
    isLoading: isUsageLoading,
    refetch: refetchUsage,
  } = useGetAdminUsageOverviewQuery({ billingPeriod: effectivePeriod }, { skip: !authorized });

  const {
    data: providerCfgRes,
    isLoading: isProviderLoading,
    refetch: refetchProvider,
  } = useGetAdminProviderConfigQuery(undefined, { skip: !authorized });

  const {
    data: unassignedRes,
    isLoading: isUnassignedLoading,
    refetch: refetchUnassigned,
  } = useGetAdminUnassignedMessagesQuery(
    { page: unassignedPage, limit: 15 },
    { skip: !authorized }
  );

  const [updateProviderConfig, { isLoading: isUpdatingProvider }] =
    useUpdateAdminProviderConfigMutation();
  const [syncProvider, { isLoading: isSyncingProvider }] =
    useSyncAdminProviderConfigMutation();
  const [assignMessage, { isLoading: isAssigning }] =
    useAssignAdminUnassignedMessageMutation();
  const [upsertTemplate, { isLoading: isUpsertingTpl }] =
    useUpsertAdminWhatsAppTemplateMutation();

  const providerCfg = providerCfgRes?.data;
  useEffect(() => {
    if (!providerCfg || providerFormInitialized) return;
    setCentralPhone(providerCfg.central_phone_number || '');
    setCentralPhoneId(providerCfg.central_phone_number_id || '');
    setCentralWabaId(providerCfg.central_waba_id || '');
    setCentralSenderId(providerCfg.fast2sms_sender_id || '');
    setCoexistenceSupported(Boolean(providerCfg.coexistence_supported));
    setProviderFormInitialized(true);
  }, [providerCfg, providerFormInitialized]);

  if (!authorized) {
    return (
      <CommonCard>
        <div className="flex items-start gap-3 text-red-700">
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0" />
          <div>
            <h3 className="font-semibold">Super Admin Authorization Required</h3>
            <p className="text-xs text-red-600">
              Platform-wide WhatsApp provider health, usage analytics, and unassigned reply queues are strictly restricted to Super Admin users.
            </p>
          </div>
        </div>
      </CommonCard>
    );
  }

  const salons = salonsRes?.data ?? [];
  const connectedCount = salons.filter((s) => s.status === 'CONNECTED').length;
  const ownModeCount = salons.filter((s) => s.connection_mode === 'OWN_NUMBER').length;
  const sharedModeCount = salons.length - ownModeCount;

  const overall = usageOverviewRes?.data?.overall;
  const salonUsageRows = usageOverviewRes?.data?.salons ?? [];
  const unassignedItems = unassignedRes?.data?.items ?? [];
  const unassignedTotal = unassignedRes?.data?.total ?? 0;

  const salonNameMap = new Map(salons.map((s) => [s.salon_id, s.salon_name]));

  const refreshAll = () => {
    refetchSalons();
    refetchUsage();
    refetchProvider();
    refetchUnassigned();
  };

  const handleSaveProviderConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await updateProviderConfig({
        provider: (providerCfg?.provider === 'meta' ? 'meta' : 'fast2sms'),
        is_active: providerCfg?.is_active ?? true,
        display_name: providerCfg?.display_name || 'MyChair WhatsApp',
        central_phone_number: centralPhone.trim() || null,
        central_phone_number_id: centralPhoneId.trim() || null,
        central_waba_id: centralWabaId.trim() || null,
        fast2sms_sender_id: centralSenderId.trim() || null,
        api_key: apiKeyInput.trim() || undefined,
        webhook_secret: webhookSecretInput.trim() || undefined,
        currency: providerCfg?.currency || 'INR',
        coexistence_supported: coexistenceSupported,
      }).unwrap();
      setApiKeyInput('');
      setWebhookSecretInput('');
      showToast('success', 'Central provider configuration updated');
    } catch (err: unknown) {
      showToast(
        'error',
        (err as { data?: { detail?: string } })?.data?.detail ||
          'Failed to save provider configuration'
      );
    }
  };

  const handleSyncProviderAccount = async () => {
    try {
      const res = await syncProvider().unwrap();
      showToast(
        'success',
        `Fast2SMS sync finished: ${res.data?.numbers_found ?? 0} numbers, ${res.data?.templates_synced ?? 0} templates`
      );
    } catch (err: unknown) {
      showToast(
        'error',
        (err as { data?: { detail?: string } })?.data?.detail ||
          'Fast2SMS provider sync failed'
      );
    }
  };

  const handleAssignUnassigned = async (messageId: string) => {
    const targetSalonId = assignSelections[messageId];
    if (!targetSalonId) {
      showToast('error', 'Select a target salon first');
      return;
    }
    try {
      await assignMessage({ messageId, salon_id: targetSalonId }).unwrap();
      showToast('success', 'Unassigned reply assigned to salon');
    } catch (err: unknown) {
      showToast(
        'error',
        (err as { data?: { detail?: string } })?.data?.detail ||
          'Failed to assign message'
      );
    }
  };

  const handleCreateAdminTemplate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!tplName.trim()) return;
    try {
      await upsertTemplate({
        provider: 'fast2sms',
        owner_scope: 'CENTRAL_PLATFORM',
        waba_id: centralWabaId.trim() || null,
        phone_number_id: centralPhoneId.trim() || null,
        provider_template_id: tplProviderId.trim() || null,
        template_name: tplName.trim(),
        language: tplLanguage.trim() || 'en',
        category: tplCategory,
        approval_status: tplApproval,
        var_count: 0,
        variable_names: [],
        header_type: 'NONE',
        body_text: tplBody.trim() || null,
        allow_salon_customization: true,
      }).unwrap();
      setShowTemplateModal(false);
      setTplName('');
      setTplProviderId('');
      setTplBody('');
      showToast('success', 'Central platform template registered');
    } catch (err: unknown) {
      showToast(
        'error',
        (err as { data?: { detail?: string } })?.data?.detail ||
          'Failed to save template'
      );
    }
  };

  const salonColumns: CommonTableColumn<AdminSalonWhatsAppItem>[] = [
    {
      key: 'salon_name',
      header: 'Salon',
      render: (row) => (
        <div>
          <div className="font-semibold text-[var(--color-text-primary)]">{row.salon_name}</div>
          <div className="font-mono text-[11px] text-[var(--color-text-secondary)]">{row.salon_id}</div>
        </div>
      ),
    },
    {
      key: 'mode',
      header: 'Mode & Type',
      render: (row) => (
        <div className="text-xs">
          <div className="font-medium">
            {row.connection_mode === 'OWN_NUMBER' ? 'Own Number' : 'MyChair Shared'}
          </div>
          <div className="text-[11px] text-[var(--color-text-secondary)]">
            {row.connection_type || 'SHARED_CENTRAL'} · {row.provider || 'fast2sms'}
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      render: (row) => {
        const isConn = row.status === 'CONNECTED';
        return (
          <span
            className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-semibold ${
              isConn
                ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                : 'border-amber-200 bg-amber-50 text-amber-800'
            }`}
          >
            {isConn ? <CheckCircle2 className="h-3.5 w-3.5" /> : <XCircle className="h-3.5 w-3.5" />}
            {row.status}
          </span>
        );
      },
    },
    {
      key: 'phone_number',
      header: 'Number / Display',
      render: (row) => (
        <div className="text-xs">
          <div className="font-mono">{row.phone_number || '-'}</div>
          <div className="text-[11px] text-[var(--color-text-secondary)]">{row.display_name || '-'}</div>
        </div>
      ),
    },
    {
      key: 'inspect',
      header: 'Inspect',
      render: (row) => (
        <Button variant="secondary" size="sm" onClick={() => setInspectSalon(row)}>
          <Eye className="h-3.5 w-3.5" />
          Inspect
        </Button>
      ),
    },
  ];

  const usageColumns: CommonTableColumn<WhatsAppUsageSummary>[] = [
    {
      key: 'salon_id',
      header: 'Salon',
      render: (row) => (
        <div>
          <div className="font-semibold text-[var(--color-text-primary)]">
            {(row.salon_id && salonNameMap.get(row.salon_id)) || row.salon_id || 'Unknown'}
          </div>
          <div className="font-mono text-[11px] text-[var(--color-text-secondary)]">{row.salon_id}</div>
        </div>
      ),
    },
    {
      key: 'sent',
      header: 'Sent / Delivered',
      render: (row) => (
        <span className="text-xs">
          {row.sent_messages} sent · {row.delivered_messages} delivered
        </span>
      ),
    },
    {
      key: 'failed',
      header: 'Failed',
      render: (row) => <span className="text-xs font-semibold text-red-700">{row.failed_messages}</span>,
    },
    {
      key: 'modes',
      header: 'Mode Split',
      render: (row) => (
        <span className="text-xs text-[var(--color-text-secondary)]">
          Own: {row.by_connection_mode?.OWN_NUMBER?.count ?? 0} · Shared:{' '}
          {row.by_connection_mode?.MYCHAIR_NUMBER?.count ?? 0}
        </span>
      ),
    },
    {
      key: 'cost',
      header: 'Est. / Actual Cost',
      render: (row) => (
        <div className="text-xs">
          <div className="font-semibold">
            {formatWhatsAppCurrency(row.estimated_cost, row.currency)}
          </div>
          <div className="text-[11px] text-[var(--color-text-secondary)]">
            Actual: {formatWhatsAppCurrency(row.actual_cost, row.currency)}
          </div>
        </div>
      ),
    },
  ];

  const unassignedColumns: CommonTableColumn<AdminUnassignedMessageItem>[] = [
    {
      key: 'from_phone',
      header: 'Customer Phone & Reason',
      render: (row) => (
        <div>
          <div className="font-mono text-xs font-semibold">{row.from_phone}</div>
          <div className="text-[11px] text-amber-800">{row.routing_reason || 'UNASSIGNED'}</div>
        </div>
      ),
    },
    {
      key: 'body',
      header: 'Incoming Message',
      render: (row) => (
        <div className="max-w-xs text-xs text-[var(--color-text-primary)]">
          {row.message_payload?.body || '(Media / non-text reply)'}
        </div>
      ),
    },
    {
      key: 'created_at',
      header: 'Received At',
      render: (row) => (
        <span className="text-xs text-[var(--color-text-secondary)]">
          {row.created_at ? formatDateTimeIST(row.created_at) : '-'}
        </span>
      ),
    },
    {
      key: 'assign',
      header: 'Assign to Salon',
      render: (row) => (
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-44">
            <Select
              placeholder="Choose salon..."
              options={salons.map((s) => ({ value: s.salon_id, label: s.salon_name }))}
              value={assignSelections[row.id] || ''}
              onChange={(e) =>
                setAssignSelections((prev) => ({ ...prev, [row.id]: e.target.value }))
              }
            />
          </div>
          <Button
            size="sm"
            isLoading={isAssigning}
            onClick={() => handleAssignUnassigned(row.id)}
          >
            Assign
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-6">
      {/* Platform KPI Summary */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <CommonCard>
          <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
            <span>Connected Salons</span>
            <Building2 className="h-4 w-4 text-emerald-600" />
          </div>
          <div className="mt-2 text-2xl font-bold text-[var(--color-text-primary)]">
            {connectedCount} <span className="text-sm font-normal text-[var(--color-text-secondary)]">/ {salons.length}</span>
          </div>
          <div className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
            Own: {ownModeCount} · Shared: {sharedModeCount}
          </div>
        </CommonCard>

        <CommonCard>
          <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
            <span>Platform Messages</span>
            <Activity className="h-4 w-4 text-blue-600" />
          </div>
          <div className="mt-2 text-2xl font-bold text-[var(--color-text-primary)]">
            {overall?.sent_messages ?? 0}
          </div>
          <div className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
            Delivered: {overall?.delivered_messages ?? 0} · Failed: {overall?.failed_messages ?? 0}
          </div>
        </CommonCard>

        <CommonCard>
          <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
            <span>Platform Usage Cost</span>
            <Wallet className="h-4 w-4 text-[var(--color-brand-gold-dark)]" />
          </div>
          <div className="mt-2 text-2xl font-bold text-[var(--color-text-primary)]">
            {formatWhatsAppCurrency(overall?.estimated_cost, overall?.currency)}
          </div>
          <div className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
            Billable: {overall?.billable_messages ?? 0} msgs
          </div>
        </CommonCard>

        <CommonCard>
          <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
            <span>Unassigned Replies</span>
            <Inbox className="h-4 w-4 text-amber-600" />
          </div>
          <div className="mt-2 text-2xl font-bold text-amber-700">{unassignedTotal}</div>
          <div className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
            Shared-number review queue
          </div>
        </CommonCard>

        <CommonCard>
          <div className="flex items-center justify-between text-xs font-medium text-[var(--color-text-secondary)]">
            <span>Provider Health</span>
            <Server className="h-4 w-4 text-emerald-600" />
          </div>
          <div className="mt-2 flex items-center gap-1.5 text-sm font-bold text-[var(--color-text-primary)]">
            <span className="uppercase">{providerCfg?.provider || 'fast2sms'}</span>
            {providerCfg?.has_api_key && providerCfg?.has_webhook_secret ? (
              <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] text-emerald-700">
                Healthy
              </span>
            ) : (
              <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[11px] text-amber-800">
                Keys Missing
              </span>
            )}
          </div>
          <div className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
            Wallet:{' '}
            {providerCfg?.last_wallet_balance != null
              ? formatWhatsAppCurrency(providerCfg.last_wallet_balance, providerCfg.currency)
              : 'Not synced'}
          </div>
        </CommonCard>
      </div>

      {/* Sub-tabs & Global Refresh */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-2">
          {[
            { id: 'salons' as const, label: 'Salons & Numbers', icon: Smartphone },
            { id: 'usage' as const, label: 'Salon Usage Breakdown', icon: Activity },
            { id: 'unassigned' as const, label: `Unassigned Replies (${unassignedTotal})`, icon: AlertTriangle },
            { id: 'provider' as const, label: 'Central Provider & Templates', icon: KeyRound },
          ].map((tab) => {
            const IconComp = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`inline-flex items-center gap-2 rounded-2xl border px-3.5 py-2 text-xs font-semibold transition sm:text-sm ${
                  active
                    ? 'border-[var(--color-brand-gold)] bg-[var(--color-surface-muted)] text-[var(--color-brand-gold-dark)]'
                    : 'border-[var(--color-border-soft)] bg-white text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-bg)]'
                }`}
              >
                <IconComp className="h-4 w-4" />
                <span>{tab.label}</span>
              </button>
            );
          })}
        </div>

        <Button variant="secondary" size="sm" onClick={refreshAll}>
          <RefreshCw className="h-4 w-4" />
          Refresh Platform Data
        </Button>
      </div>

      {activeTab === 'salons' && (
        <CommonTable
          title="Multi-Salon WhatsApp Status Overview"
          subtitle="Click Inspect on any salon to view isolated connection status and usage metrics."
          data={salons}
          columns={salonColumns}
          rowKey={(row) => row.salon_id}
          loading={isSalonsLoading}
          emptyTitle="No salons found"
          emptyDescription="Registered salons will appear here."
        />
      )}

      {activeTab === 'usage' && (
        <CommonTable
          title="Salon-wise Platform WhatsApp Usage"
          data={salonUsageRows}
          columns={usageColumns}
          rowKey={(row, idx) => row.salon_id || String(idx)}
          loading={isUsageLoading}
          filters={
            <div className="w-48">
              <Select
                options={periodOptions}
                value={billingPeriod}
                onChange={(e) => setBillingPeriod(e.target.value)}
              />
            </div>
          }
          emptyTitle="No usage records for period"
          emptyDescription="Messages dispatched across salons will appear here."
        />
      )}

      {activeTab === 'unassigned' && (
        <CommonTable
          title="Unassigned Shared-Number Incoming Replies"
          subtitle="Quarantined replies that could not be safely attributed to a single salon."
          data={unassignedItems}
          columns={unassignedColumns}
          rowKey={(row) => row.id}
          loading={isUnassignedLoading}
          emptyTitle="No unassigned replies"
          emptyDescription="All incoming shared-number customer messages have been matched or resolved."
          pagination
          manualPagination
          page={unassignedRes?.data?.page ?? unassignedPage}
          pageSize={unassignedRes?.data?.limit ?? 15}
          totalItems={unassignedTotal}
          onPageChange={setUnassignedPage}
        />
      )}

      {activeTab === 'provider' && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          <div className="lg:col-span-7">
            <CommonCard
              title="Central Fast2SMS Provider Health & Credentials"
              subtitle="Credentials are write-only and encrypted on the backend; stored secrets are never displayed."
              loading={isProviderLoading}
              actions={
                <Button
                  variant="outline"
                  size="sm"
                  onClick={handleSyncProviderAccount}
                  isLoading={isSyncingProvider}
                >
                  <RefreshCw className="h-4 w-4" />
                  Sync Fast2SMS Account
                </Button>
              }
            >
              <form onSubmit={handleSaveProviderConfig} className="space-y-3">
                <div className="flex flex-wrap gap-2 text-xs">
                  <span
                    className={`rounded-full border px-2.5 py-0.5 font-semibold ${
                      providerCfg?.has_api_key
                        ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                        : 'border-red-200 bg-red-50 text-red-700'
                    }`}
                  >
                    API Key: {providerCfg?.has_api_key ? 'Configured (Encrypted)' : 'Not Set'}
                  </span>
                  <span
                    className={`rounded-full border px-2.5 py-0.5 font-semibold ${
                      providerCfg?.has_webhook_secret
                        ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                        : 'border-red-200 bg-red-50 text-red-700'
                    }`}
                  >
                    Webhook Secret: {providerCfg?.has_webhook_secret ? 'Configured (Encrypted)' : 'Not Set'}
                  </span>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                      Central WhatsApp Phone Number
                    </label>
                    <Input
                      type="text"
                      autoTitleCase={false}
                      value={centralPhone}
                      onChange={(e) => setCentralPhone(e.target.value)}
                      placeholder="+919000000000"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                      Central Phone Number ID
                    </label>
                    <Input
                      type="text"
                      autoTitleCase={false}
                      value={centralPhoneId}
                      onChange={(e) => setCentralPhoneId(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                      Central WABA ID
                    </label>
                    <Input
                      type="text"
                      autoTitleCase={false}
                      value={centralWabaId}
                      onChange={(e) => setCentralWabaId(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                      Fast2SMS Sender ID
                    </label>
                    <Input
                      type="text"
                      autoTitleCase={false}
                      value={centralSenderId}
                      onChange={(e) => setCentralSenderId(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                      Rotate Fast2SMS API Key (write-only)
                    </label>
                    <Input
                      type="password"
                      autoTitleCase={false}
                      value={apiKeyInput}
                      onChange={(e) => setApiKeyInput(e.target.value)}
                      placeholder="Leave blank to keep existing"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                      Rotate Webhook Secret (write-only)
                    </label>
                    <Input
                      type="password"
                      autoTitleCase={false}
                      value={webhookSecretInput}
                      onChange={(e) => setWebhookSecretInput(e.target.value)}
                      placeholder="Leave blank to keep existing"
                    />
                  </div>
                </div>

                <label className="flex items-center gap-2 text-xs font-medium text-[var(--color-text-primary)]">
                  <input
                    type="checkbox"
                    checked={coexistenceSupported}
                    onChange={(e) => setCoexistenceSupported(e.target.checked)}
                  />
                  Enable Coexistence onboarding option when provider confirms eligibility
                </label>

                <div className="flex justify-end pt-2">
                  <Button type="submit" size="sm" isLoading={isUpdatingProvider}>
                    Save Central Provider Config
                  </Button>
                </div>
              </form>
            </CommonCard>
          </div>

          <div className="lg:col-span-5">
            <CommonCard
              title="Central Platform Templates"
              subtitle="Register or update central Fast2SMS templates synced from your WABA."
            >
              <div className="space-y-3 text-xs text-[var(--color-text-secondary)]">
                <p>
                  Templates synced via Fast2SMS appear automatically. Use this action only to register metadata for an already-approved central template ID.
                </p>
                <Button variant="outline" size="sm" onClick={() => setShowTemplateModal(true)}>
                  Register Central Template
                </Button>
              </div>
            </CommonCard>
          </div>
        </div>
      )}

      {/* Inspect Individual Salon Modal */}
      <AdminSalonInspectorModal
        salon={inspectSalon}
        billingPeriod={effectivePeriod}
        onClose={() => setInspectSalon(null)}
      />

      {/* Register Central Template Modal */}
      <CommonModal
        open={showTemplateModal}
        onClose={() => setShowTemplateModal(false)}
        title="Register Central WhatsApp Template"
        subtitle="Stores template metadata in MyChair's central platform registry."
        footer={<></>}
      >
        <form onSubmit={handleCreateAdminTemplate} className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
              Template Name *
            </label>
            <Input
              type="text"
              required
              autoTitleCase={false}
              value={tplName}
              onChange={(e) => setTplName(e.target.value)}
              placeholder="service_completion_thank_you"
            />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                Fast2SMS Template ID (message_id)
              </label>
              <Input
                type="text"
                autoTitleCase={false}
                value={tplProviderId}
                onChange={(e) => setTplProviderId(e.target.value)}
                placeholder="e.g. 9001"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                Language Code
              </label>
              <Input
                type="text"
                autoTitleCase={false}
                value={tplLanguage}
                onChange={(e) => setTplLanguage(e.target.value)}
                placeholder="en"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                Category
              </label>
              <Select
                options={[
                  { value: 'UTILITY', label: 'UTILITY' },
                  { value: 'MARKETING', label: 'MARKETING' },
                  { value: 'AUTHENTICATION', label: 'AUTHENTICATION' },
                ]}
                value={tplCategory}
                onChange={(e) =>
                  setTplCategory(e.target.value as 'UTILITY' | 'MARKETING' | 'AUTHENTICATION')
                }
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                Approval Status
              </label>
              <Select
                options={[
                  { value: 'APPROVED', label: 'APPROVED' },
                  { value: 'PENDING', label: 'PENDING' },
                  { value: 'REJECTED', label: 'REJECTED' },
                ]}
                value={tplApproval}
                onChange={(e) =>
                  setTplApproval(e.target.value as 'APPROVED' | 'PENDING' | 'REJECTED')
                }
              />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
              Template Body Preview (optional)
            </label>
            <Input
              type="text"
              autoTitleCase={false}
              value={tplBody}
              onChange={(e) => setTplBody(e.target.value)}
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" size="sm" onClick={() => setShowTemplateModal(false)}>
              Cancel
            </Button>
            <Button type="submit" size="sm" isLoading={isUpsertingTpl}>
              Save Template
            </Button>
          </div>
        </form>
      </CommonModal>
    </div>
  );
};

export default AdminWhatsAppOverview;
