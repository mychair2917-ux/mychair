import React, { useMemo, useState } from 'react';
import { CheckCircle2, FileText, RefreshCw, ShieldAlert } from 'lucide-react';

import {
  useGetWhatsAppTemplatesQuery,
  useSyncSalonTemplatesMutation,
  useUpdateSalonTemplateConfigMutation,
  type SalonTemplateConfigItem,
  type WhatsAppTemplateItem,
} from '../../redux/slices/whatsapp/whatsappApi';
import { Button, CommonCard, CommonTable, Input, Select, type CommonTableColumn } from '../common';
import { showToast } from '../common/Toast/toastService';

interface WhatsAppTemplatesPanelProps {
  salonId: string;
  canManage: boolean;
  isSuperAdmin: boolean;
}

const PURPOSE_OPTIONS = [
  { value: 'bill_receipt', label: 'Billing Receipt (Text)' },
  { value: 'bill_receipt_pdf', label: 'Billing Receipt (PDF)' },
  { value: 'appointment_booking', label: 'Appointment Booking Confirmation' },
  { value: 'appointment_reminder', label: 'Appointment Reminder' },
  { value: 'feedback_request', label: 'Feedback / Review Request' },
  { value: 'birthday_wish', label: 'Birthday Wish' },
  { value: 'offer_marketing', label: 'Marketing / Promotional Offer' },
];

export const WhatsAppTemplatesPanel: React.FC<WhatsAppTemplatesPanelProps> = ({
  salonId,
  canManage,
  isSuperAdmin,
}) => {
  const { data, isLoading, isError, refetch } = useGetWhatsAppTemplatesQuery({ salonId });
  const [syncTemplates, { isLoading: isSyncing }] = useSyncSalonTemplatesMutation();
  const [saveSalonConfig, { isLoading: isSavingConfig }] =
    useUpdateSalonTemplateConfigMutation();

  const [selectedPurpose, setSelectedPurpose] = useState('bill_receipt');
  const [selectedTemplateName, setSelectedTemplateName] = useState('');
  const [customVarsJson, setCustomVarsJson] = useState('{}');
  const [isConfigEnabled, setIsConfigEnabled] = useState(true);

  const responseData = data?.data;
  const templates = useMemo(() => responseData?.templates ?? [], [responseData]);
  const salonConfigs = responseData?.salon_configs ?? [];
  const connectionMode = responseData?.connection_mode ?? 'MYCHAIR_NUMBER';

  const approvedTemplates = useMemo(
    () => templates.filter((t) => (t.approval_status || '').toUpperCase() === 'APPROVED'),
    [templates]
  );

  const canSyncOwnWaba =
    (connectionMode === 'OWN_NUMBER' && canManage) || isSuperAdmin;

  const handleSync = async () => {
    try {
      const res = await syncTemplates({ salonId }).unwrap();
      showToast('success', `Synced ${res.data?.synced_count ?? 0} templates from Fast2SMS`);
    } catch (err: unknown) {
      const msg =
        (err as { data?: { detail?: string } })?.data?.detail ||
        'Template sync failed.';
      showToast('error', msg);
    }
  };

  const handleSaveMapping = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage || !selectedTemplateName) return;

    let parsedVars: Record<string, string> = {};
    try {
      const raw = customVarsJson.trim() ? JSON.parse(customVarsJson) : {};
      if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
        showToast('error', 'Custom variables must be a JSON object.');
        return;
      }
      parsedVars = raw as Record<string, string>;
    } catch {
      showToast('error', 'Invalid JSON in custom variables.');
      return;
    }

    const matchedTpl = approvedTemplates.find((t) => t.template_name === selectedTemplateName);
    if (!matchedTpl) {
      showToast('error', 'Only backend-approved templates may be mapped.');
      return;
    }

    try {
      await saveSalonConfig({
        salon_id: salonId,
        purpose: selectedPurpose,
        template_name: matchedTpl.template_name,
        language: matchedTpl.language || 'en',
        custom_variables: parsedVars,
        is_enabled: isConfigEnabled,
      }).unwrap();
      showToast('success', 'Salon template configuration saved');
    } catch (err: unknown) {
      const msg =
        (err as { data?: { detail?: string } })?.data?.detail ||
        'Failed to save salon template mapping.';
      showToast('error', msg);
    }
  };

  const templateColumns: CommonTableColumn<WhatsAppTemplateItem>[] = [
    {
      key: 'template_name',
      header: 'Template Name',
      render: (row) => (
        <div>
          <div className="font-mono text-xs font-semibold text-[var(--color-text-primary)]">
            {row.template_name}
          </div>
          {row.provider_template_id && (
            <div className="text-[11px] text-[var(--color-text-secondary)]">
              Provider ID: {row.provider_template_id}
            </div>
          )}
        </div>
      ),
    },
    {
      key: 'owner_scope',
      header: 'Scope',
      render: (row) => (
        <span className="text-xs font-medium">
          {row.owner_scope === 'SALON' ? 'Salon WABA' : 'MyChair Shared'}
        </span>
      ),
    },
    {
      key: 'category',
      header: 'Category / Lang',
      render: (row) => (
        <span className="text-xs">
          {row.category} · <code>{row.language}</code>
        </span>
      ),
    },
    {
      key: 'approval_status',
      header: 'Approval Status',
      render: (row) => {
        const st = (row.approval_status || 'PENDING').toUpperCase();
        const badge =
          st === 'APPROVED'
            ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
            : st === 'REJECTED' || st === 'DISABLED'
              ? 'border-red-200 bg-red-50 text-red-700'
              : 'border-amber-200 bg-amber-50 text-amber-800';
        return (
          <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-xs font-semibold ${badge}`}>
            {st}
          </span>
        );
      },
    },
    {
      key: 'variables',
      header: 'Variables',
      render: (row) => (
        <span className="text-xs text-[var(--color-text-secondary)]">
          {row.variable_names && row.variable_names.length > 0
            ? row.variable_names.join(', ')
            : `${row.var_count} positional variable(s)`}
        </span>
      ),
    },
  ];

  const configColumns: CommonTableColumn<SalonTemplateConfigItem>[] = [
    {
      key: 'purpose',
      header: 'Message Purpose',
      render: (row) => <span className="font-mono text-xs font-semibold">{row.purpose}</span>,
    },
    {
      key: 'template_name',
      header: 'Mapped Approved Template',
      render: (row) => (
        <span className="font-mono text-xs">
          {row.template_name} ({row.language})
        </span>
      ),
    },
    {
      key: 'is_enabled',
      header: 'Status',
      render: (row) => (
        <span
          className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold ${
            row.is_enabled ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-600'
          }`}
        >
          {row.is_enabled ? 'Enabled' : 'Disabled'}
        </span>
      ),
    },
  ];

  return (
    <div className="space-y-6">
      <CommonCard
        title={
          <span className="flex items-center gap-2">
            <FileText className="h-5 w-5 text-[var(--color-brand-gold-dark)]" />
            Provider Templates &amp; Salon Purpose Mapping
          </span>
        }
        subtitle={`Templates available under ${connectionMode === 'OWN_NUMBER' ? 'your Salon WABA' : "MyChair's Shared WABA"}. Approval statuses are fetched strictly from backend Fast2SMS/Meta records.`}
        actions={
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" size="sm" onClick={() => refetch()}>
              <RefreshCw className="h-4 w-4" />
              Refresh
            </Button>
            {canSyncOwnWaba && (
              <Button variant="outline" size="sm" onClick={handleSync} isLoading={isSyncing}>
                <RefreshCw className="h-4 w-4" />
                Sync WABA Templates
              </Button>
            )}
          </div>
        }
      >
        {connectionMode !== 'OWN_NUMBER' && !isSuperAdmin && (
          <div className="mb-4 flex items-start gap-2 rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] px-4 py-3 text-xs text-[var(--color-text-secondary)]">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-[var(--color-brand-gold-dark)]" />
            <span>
              Your salon uses MyChair&apos;s shared WhatsApp number. Platform-approved central templates are read-only; you can map any <strong>APPROVED</strong> central template below to your salon&apos;s purposes.
            </span>
          </div>
        )}

        {isError && (
          <div className="mb-4 rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700">
            Failed to load WhatsApp templates.
          </div>
        )}

        <CommonTable
          data={templates}
          columns={templateColumns}
          rowKey={(row) => row.id}
          loading={isLoading}
          emptyTitle="No WhatsApp templates synced"
          emptyDescription="No provider templates have been registered for this connection scope yet."
        />
      </CommonCard>

      {/* Salon Template Purpose Mapping */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <div className="lg:col-span-6">
          <CommonTable
            title="Active Salon Template Mappings"
            data={salonConfigs}
            columns={configColumns}
            rowKey={(row) => row.id}
            loading={isLoading}
            emptyTitle="No custom salon mappings yet"
            emptyDescription="Default platform or configured templates will be used unless mapped here."
          />
        </div>

        <div className="lg:col-span-6">
          <CommonCard
            title={
              <span className="flex items-center gap-2">
                <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                Assign Approved Template to Purpose
              </span>
            }
            subtitle="Only templates with backend status APPROVED can be assigned."
          >
            {approvedTemplates.length === 0 ? (
              <p className="text-xs text-[var(--color-text-secondary)]">
                No APPROVED templates are available in this scope yet. Wait for provider approval or ask Super Admin to sync approved templates.
              </p>
            ) : (
              <form onSubmit={handleSaveMapping} className="space-y-3">
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    Message Purpose
                  </label>
                  <Select
                    options={PURPOSE_OPTIONS}
                    value={selectedPurpose}
                    disabled={!canManage}
                    onChange={(e) => setSelectedPurpose(e.target.value)}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    Approved Provider Template
                  </label>
                  <Select
                    placeholder="Select an APPROVED template"
                    options={approvedTemplates.map((t) => ({
                      value: t.template_name,
                      label: `${t.template_name} (${t.category} · ${t.language})`,
                    }))}
                    value={selectedTemplateName}
                    disabled={!canManage}
                    onChange={(e) => setSelectedTemplateName(e.target.value)}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-semibold text-[var(--color-text-secondary)]">
                    Custom Default Variables (JSON object)
                  </label>
                  <Input
                    type="text"
                    autoTitleCase={false}
                    disabled={!canManage}
                    value={customVarsJson}
                    onChange={(e) => setCustomVarsJson(e.target.value)}
                    placeholder='{"salon_name": "Luxe Studio"}'
                  />
                </div>
                <label className="flex items-center gap-2 text-xs font-medium text-[var(--color-text-primary)]">
                  <input
                    type="checkbox"
                    disabled={!canManage}
                    checked={isConfigEnabled}
                    onChange={(e) => setIsConfigEnabled(e.target.checked)}
                  />
                  Enable this template mapping for automated sends
                </label>
                <div className="flex justify-end pt-2">
                  <Button
                    type="submit"
                    size="sm"
                    disabled={!canManage || !selectedTemplateName}
                    isLoading={isSavingConfig}
                  >
                    Save Salon Mapping
                  </Button>
                </div>
              </form>
            )}
          </CommonCard>
        </div>
      </div>
    </div>
  );
};

export default WhatsAppTemplatesPanel;
