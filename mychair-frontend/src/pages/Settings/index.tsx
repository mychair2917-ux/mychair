import React, { useState } from 'react';
import { MapPin, MessageSquare, ShieldAlert } from 'lucide-react';

import AttendanceLocationSettings from '../../components/attendance/AttendanceLocationSettings';
import { FeatureLockTabGate } from '../../components/featureLock/FeatureLockGuard';
import { MembershipSettingsComponent } from '../../components/membership/MembershipSettingsComponent';
import { AdminWhatsAppOverview } from '../../components/whatsapp/AdminWhatsAppOverview';
import { WhatsAppSettingsTab } from '../../components/whatsapp/WhatsAppSettingsTab';
import { isSuperAdmin } from '../../config/rbac';
import { useAppSelector } from '../../redux/hooks';
import { resolveAuthorizedWhatsAppSalonId } from '../../utils/whatsappHelpers';

const Settings: React.FC = () => {
  const user = useAppSelector((state) => state.auth.user);
  const orgId = useAppSelector((state) => state.auth.orgId);
  const selectedSalonId = useAppSelector((state) => state.auth.selectedSalonId);
  const isPlatformAdmin = isSuperAdmin(user?.role);
  const [activeTab, setActiveTab] = useState<'whatsapp' | 'attendance' | 'admin_whatsapp'>(
    isPlatformAdmin ? 'admin_whatsapp' : 'whatsapp'
  );

  const effectiveSalonId =
    resolveAuthorizedWhatsAppSalonId(user, selectedSalonId, orgId) || undefined;

  return (
    <div className="min-h-screen space-y-6 bg-[var(--color-surface-bg)] p-3.5 text-[var(--color-text-primary)] sm:p-6">
      <div>
        <h1 className="text-2xl font-semibold text-[var(--color-text-primary)]">Settings</h1>
        <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
          Manage salon WhatsApp Business connections, usage reports, attendance tracking, and membership preferences.
        </p>
      </div>

      {/* Tab Navigation */}
      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--color-border-soft)] pb-3">
        {isPlatformAdmin && (
          <button
            type="button"
            onClick={() => setActiveTab('admin_whatsapp')}
            className={`inline-flex items-center gap-2 rounded-2xl border px-4 py-2 text-sm font-semibold transition ${
              activeTab === 'admin_whatsapp'
                ? 'border-[var(--color-brand-gold)] bg-[var(--color-surface-muted)] text-[var(--color-brand-gold-dark)]'
                : 'border-[var(--color-border-soft)] bg-white text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-bg)] hover:text-[var(--color-text-primary)]'
            }`}
          >
            <ShieldAlert className="h-4 w-4" />
            Admin WhatsApp Console
          </button>
        )}

        <button
          type="button"
          onClick={() => setActiveTab('whatsapp')}
          className={`inline-flex items-center gap-2 rounded-2xl border px-4 py-2 text-sm font-semibold transition ${
            activeTab === 'whatsapp'
              ? 'border-[var(--color-brand-gold)] bg-[var(--color-surface-muted)] text-[var(--color-brand-gold-dark)]'
              : 'border-[var(--color-border-soft)] bg-white text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-bg)] hover:text-[var(--color-text-primary)]'
          }`}
        >
          <MessageSquare className="h-4 w-4" />
          WhatsApp Integration
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('attendance')}
          className={`inline-flex items-center gap-2 rounded-2xl border px-4 py-2 text-sm font-semibold transition ${
            activeTab === 'attendance'
              ? 'border-[var(--color-brand-gold)] bg-[var(--color-surface-muted)] text-[var(--color-brand-gold-dark)]'
              : 'border-[var(--color-border-soft)] bg-white text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-bg)] hover:text-[var(--color-text-primary)]'
          }`}
        >
          <MapPin className="h-4 w-4" />
          Attendance &amp; Location
        </button>
      </div>

      {/* Active Tab Content */}
      {activeTab === 'whatsapp' && <WhatsAppSettingsTab salonId={effectiveSalonId} />}

      {activeTab === 'attendance' && (
        <div className="space-y-6">
          <FeatureLockTabGate featureKey="customer_analytics_membership" compact autoPrompt={false}>
            <MembershipSettingsComponent />
          </FeatureLockTabGate>
          <FeatureLockTabGate featureKey="attendance" compact autoPrompt={false}>
            <AttendanceLocationSettings />
          </FeatureLockTabGate>
        </div>
      )}

      {activeTab === 'admin_whatsapp' && isPlatformAdmin && <AdminWhatsAppOverview />}
    </div>
  );
};

export default Settings;
