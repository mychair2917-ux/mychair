import React, { useState } from 'react';
import {
  Activity,
  FileText,
  History,
  Inbox,
  PlugZap,
  ShieldAlert,
} from 'lucide-react';

import { useAppSelector } from '../../redux/hooks';
import {
  canManageWhatsAppConnection,
  canViewWhatsAppData,
  resolveAuthorizedWhatsAppSalonId,
} from '../../utils/whatsappHelpers';
import { CommonCard } from '../common';
import { WhatsAppConnectionPanel } from './WhatsAppConnectionPanel';
import { WhatsAppInboxPanel } from './WhatsAppInboxPanel';
import { WhatsAppMessageHistory } from './WhatsAppMessageHistory';
import { WhatsAppTemplatesPanel } from './WhatsAppTemplatesPanel';
import { WhatsAppUsageDashboard } from './WhatsAppUsageDashboard';

interface WhatsAppSettingsTabProps {
  salonId?: string;
}

type SalonWhatsAppSubTab = 'connection' | 'usage' | 'history' | 'inbox' | 'templates';

const SUB_TABS: Array<{ id: SalonWhatsAppSubTab; label: string; icon: React.ElementType }> = [
  { id: 'connection', label: 'Connection & Settings', icon: PlugZap },
  { id: 'usage', label: 'Usage & Costs', icon: Activity },
  { id: 'history', label: 'Message History', icon: History },
  { id: 'inbox', label: 'Inbox & Replies', icon: Inbox },
  { id: 'templates', label: 'Templates', icon: FileText },
];

export const WhatsAppSettingsTab: React.FC<WhatsAppSettingsTabProps> = ({ salonId: explicitSalonId }) => {
  const [activeSubTab, setActiveSubTab] = useState<SalonWhatsAppSubTab>('connection');

  const user = useAppSelector((state) => state.auth.user);
  const orgId = useAppSelector((state) => state.auth.orgId);
  const selectedSalonId = useAppSelector((state) => state.auth.selectedSalonId);
  const permissions = useAppSelector((state) => state.auth.permissions);

  const isSuperAdmin = user?.role?.trim().toLowerCase() === 'super_admin';
  const resolvedSalonId =
    resolveAuthorizedWhatsAppSalonId(user, explicitSalonId ?? selectedSalonId, orgId) || '';
  const canView = canViewWhatsAppData(user?.role, permissions);
  const canManage = canManageWhatsAppConnection(user?.role);

  if (!canView) {
    return (
      <CommonCard>
        <div className="flex items-start gap-3 text-red-700">
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0" />
          <div>
            <h3 className="font-semibold">Access Restricted</h3>
            <p className="text-xs text-red-600">
              Your role does not have permission to view WhatsApp integration settings or usage data.
            </p>
          </div>
        </div>
      </CommonCard>
    );
  }

  if (!resolvedSalonId) {
    return (
      <CommonCard>
        <div className="flex items-start gap-3 text-amber-800">
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-amber-600" />
          <div>
            <h3 className="font-semibold">Select a Salon Branch</h3>
            <p className="text-xs text-amber-700">
              {isSuperAdmin
                ? 'Choose a specific salon from the top branch selector (or inspect one from the Admin WhatsApp Console) to view salon-level WhatsApp settings.'
                : 'No salon branch context was found on your profile.'}
            </p>
          </div>
        </div>
      </CommonCard>
    );
  }

  return (
    <div className="space-y-5">
      {/* Sub-navigation bar */}
      <div className="flex flex-wrap items-center gap-2">
        {SUB_TABS.map((tab) => {
          const IconComp = tab.icon;
          const active = activeSubTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setActiveSubTab(tab.id)}
              className={`inline-flex items-center gap-2 rounded-2xl border px-3.5 py-2 text-xs font-semibold transition sm:text-sm ${
                active
                  ? 'border-[var(--color-brand-gold)] bg-[var(--color-surface-muted)] text-[var(--color-brand-gold-dark)] shadow-sm'
                  : 'border-[var(--color-border-soft)] bg-white text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-bg)] hover:text-[var(--color-text-primary)]'
              }`}
            >
              <IconComp className="h-4 w-4" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {activeSubTab === 'connection' && (
        <WhatsAppConnectionPanel
          salonId={resolvedSalonId}
          canManage={canManage}
          isSuperAdmin={isSuperAdmin}
        />
      )}

      {activeSubTab === 'usage' && <WhatsAppUsageDashboard salonId={resolvedSalonId} />}

      {activeSubTab === 'history' && <WhatsAppMessageHistory salonId={resolvedSalonId} />}

      {activeSubTab === 'inbox' && (
        <WhatsAppInboxPanel salonId={resolvedSalonId} canManage={canManage} />
      )}

      {activeSubTab === 'templates' && (
        <WhatsAppTemplatesPanel
          salonId={resolvedSalonId}
          canManage={canManage}
          isSuperAdmin={isSuperAdmin}
        />
      )}
    </div>
  );
};

export default WhatsAppSettingsTab;
