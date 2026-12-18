export type WhatsAppConnectionMode = 'OWN_NUMBER' | 'MYCHAIR_NUMBER';
export type WhatsAppConnectionType = 'COEXISTENCE' | 'API_ONLY' | 'SHARED_CENTRAL';
export type OwnWhatsAppConnectionType = 'COEXISTENCE' | 'API_ONLY';

/**
 * Safely normalizes backend `connection_type` strings (`COEXISTENCE`, `API_ONLY`, `SHARED_CENTRAL`, etc.)
 * into a strict salon-owned connection type without relying on unsafe type assertions.
 */
export function normalizeOwnConnectionType(value?: string | null): OwnWhatsAppConnectionType {
  if (typeof value !== 'string') return 'API_ONLY';
  const normalized = value.trim().toUpperCase();
  if (normalized === 'COEXISTENCE') return 'COEXISTENCE';
  return 'API_ONLY';
}

export type WhatsAppDisplayStatus =
  | 'Not Connected'
  | 'Connecting'
  | 'Connected'
  | 'Pending Verification'
  | 'Failed'
  | 'Disconnected';

export interface MinimalAuthUser {
  role?: string;
  salon_id?: string | null;
  branch_id?: string | null;
  tenant_id?: string | null;
}

export interface WhatsAppAccountLike {
  salon_id?: string;
  connected?: boolean;
  connection_mode?: string | null;
  connection_type?: string | null;
  provider?: string | null;
  status?: string | null;
  connection_status?: string | null;
  verification_status?: string | null;
  coexistence_eligible?: boolean | null;
  coexistence_status?: string | null;
  waba_id?: string | null;
  phone_number_id?: string | null;
  business_phone_number?: string | null;
  fast2sms_sender_id?: string | null;
  display_name?: string | null;
  quality_rating?: string | null;
  messaging_limit?: string | null;
  last_error?: string | null;
  connected_at?: string | null;
  disconnected_at?: string | null;
}

export interface WhatsAppMessageFilterItem {
  id: string;
  template_name?: string | null;
  connection_mode?: string | null;
  status?: string | null;
  message_type?: string | null;
  direction?: string | null;
  created_at?: string | null;
  sent_at?: string | null;
}

export interface WhatsAppClientFilters {
  dateFrom?: string;
  dateTo?: string;
  templateName?: string;
  connectionMode?: string;
}

function normalizeRoleValue(role?: string | null): string {
  const cleaned = (role || '').trim().toLowerCase();
  if (cleaned === 'admin') return 'salon_admin';
  if (cleaned === 'manager') return 'salon_manager';
  if (cleaned === 'standard') return 'employee';
  return cleaned;
}

/**
 * Resolves the authorized salon ID from authenticated user state.
 * Branch managers with an explicit `branch_id` are strictly pinned to their assigned branch
 * rather than falling back to parent `orgId`.
 */
export function resolveAuthorizedWhatsAppSalonId(
  user: MinimalAuthUser | null | undefined,
  selectedSalonId?: string | null,
  orgId?: string | null
): string | null {
  const role = normalizeRoleValue(user?.role);
  if (role === 'super_admin') {
    const chosen = (selectedSalonId || '').trim();
    return chosen && chosen !== 'system' ? chosen : null;
  }
  if (role === 'salon_manager') {
    const branchId = (user?.branch_id || user?.salon_id || '').trim();
    if (branchId) return branchId;
    const fallback = (orgId || user?.tenant_id || '').trim();
    return fallback && fallback !== 'system' ? fallback : null;
  }
  if (role === 'salon_owner' || role === 'salon_admin') {
    const candidate = (selectedSalonId || user?.salon_id || orgId || user?.tenant_id || '').trim();
    return candidate && candidate !== 'system' ? candidate : null;
  }
  return null;
}

/** Only Super Admin, Salon Owner, and Salon Admin may modify WhatsApp connection/settings. */
export function canManageWhatsAppConnection(role?: string | null): boolean {
  const normalized = normalizeRoleValue(role);
  return (
    normalized === 'super_admin' ||
    normalized === 'salon_owner' ||
    normalized === 'salon_admin'
  );
}

/** Authorized view access aligns with backend RBAC (super_admin, owner, admin, manager when settings enabled). */
export function canViewWhatsAppData(
  role?: string | null,
  permissions?: Record<string, boolean> | null
): boolean {
  const normalized = normalizeRoleValue(role);
  if (normalized === 'super_admin') return true;
  if (normalized === 'employee' || !normalized) return false;
  if (permissions && 'settings' in permissions) {
    return Boolean(permissions.settings);
  }
  return normalized === 'salon_owner' || normalized === 'salon_admin';
}

export function isRealWhatsAppIdentifier(val?: string | null): boolean {
  if (!val || typeof val !== 'string') return false;
  const trimmed = val.trim().toLowerCase();
  return (
    trimmed !== '' &&
    trimmed !== 'pending_phone_id' &&
    trimmed !== 'pending_waba_id' &&
    trimmed !== 'pending meta setup' &&
    trimmed !== 'pending'
  );
}

/**
 * Derives an honest, user-understandable connection status directly from backend flags.
 * Never displays `Connected` unless backend confirms active connection.
 */
export function deriveWhatsAppConnectionDisplay(
  account: WhatsAppAccountLike | null | undefined,
  options?: { isConnecting?: boolean }
): {
  label: WhatsAppDisplayStatus;
  tone: 'success' | 'warning' | 'danger' | 'info' | 'neutral';
  isConnected: boolean;
  isCoexistenceActive: boolean;
} {
  if (options?.isConnecting) {
    return {
      label: 'Connecting',
      tone: 'info',
      isConnected: false,
      isCoexistenceActive: false,
    };
  }

  if (!account) {
    return {
      label: 'Not Connected',
      tone: 'neutral',
      isConnected: false,
      isCoexistenceActive: false,
    };
  }

  const mode = (account.connection_mode || 'MYCHAIR_NUMBER').toUpperCase();
  const status = (account.status || 'DISCONNECTED').toUpperCase();
  const connStatus = (account.connection_status || '').toUpperCase();
  const isCoexistenceActive =
    mode === 'OWN_NUMBER' &&
    (account.connection_type || '').toUpperCase() === 'COEXISTENCE' &&
    Boolean(account.coexistence_eligible) &&
    (account.coexistence_status || '').toUpperCase() === 'CONNECTED';

  if (account.connected === true && status === 'CONNECTED') {
    return {
      label: 'Connected',
      tone: 'success',
      isConnected: true,
      isCoexistenceActive,
    };
  }

  if (status === 'ERROR' || status === 'FAILED') {
    return {
      label: 'Failed',
      tone: 'danger',
      isConnected: false,
      isCoexistenceActive: false,
    };
  }

  if (
    status === 'PENDING' ||
    status === 'AUTHORIZED' ||
    status === 'VERIFICATION_REQUIRED' ||
    status === 'COEXISTENCE_REQUIRED' ||
    status === 'PHONE_SETUP_REQUIRED' ||
    status === 'PHONE_SELECTION_REQUIRED' ||
    connStatus === 'VERIFICATION_REQUIRED' ||
    connStatus === 'COEXISTENCE_REQUIRED' ||
    connStatus === 'PHONE_SETUP_REQUIRED' ||
    connStatus === 'AUTHORIZED' ||
    connStatus === 'PHONE_SELECTION_REQUIRED'
  ) {
    return {
      label: 'Pending Verification',
      tone: 'warning',
      isConnected: false,
      isCoexistenceActive: false,
    };
  }

  if (status === 'DISCONNECTED' && (account.disconnected_at || isRealWhatsAppIdentifier(account.phone_number_id))) {
    return {
      label: 'Disconnected',
      tone: 'neutral',
      isConnected: false,
      isCoexistenceActive: false,
    };
  }

  return {
    label: 'Not Connected',
    tone: 'neutral',
    isConnected: false,
    isCoexistenceActive: false,
  };
}

/**
 * Applies page-level client refinement filters (date range, template name, connection mode)
 * on messages returned by the backend API.
 */
export function filterWhatsAppMessagesClientSide<T extends WhatsAppMessageFilterItem>(
  items: T[],
  filters: WhatsAppClientFilters
): T[] {
  const parseIstBoundary = (dateStr?: string, endOfDay = false): number | null => {
    if (!dateStr || !dateStr.trim()) return null;
    const trimmed = dateStr.trim();
    const suffix = endOfDay ? 'T23:59:59.999+05:30' : 'T00:00:00.000+05:30';
    const d = new Date(/^\d{4}-\d{2}-\d{2}$/.test(trimmed) ? `${trimmed}${suffix}` : trimmed);
    return Number.isNaN(d.getTime()) ? null : d.getTime();
  };
  const parseMessageTs = (rawDate: string): number => {
    const trimmed = rawDate.trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) {
      return new Date(`${trimmed}T00:00:00.000+05:30`).getTime();
    }
    let normalized = trimmed.replace(' ', 'T');
    if (
      /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(normalized) &&
      !normalized.endsWith('Z') &&
      !/[+-]\d{2}:?\d{2}$/.test(normalized)
    ) {
      normalized = `${normalized}Z`;
    }
    return new Date(normalized).getTime();
  };

  const fromTs = parseIstBoundary(filters.dateFrom, false);
  const toTs = parseIstBoundary(filters.dateTo, true);
  const tplNeedle = (filters.templateName || '').trim().toLowerCase();
  const modeNeedle = (filters.connectionMode || '').trim().toUpperCase();

  return items.filter((item) => {
    if (modeNeedle && (item.connection_mode || '').toUpperCase() !== modeNeedle) {
      return false;
    }
    if (tplNeedle && !(item.template_name || '').toLowerCase().includes(tplNeedle)) {
      return false;
    }
    if (fromTs !== null || toTs !== null) {
      const rawDate = item.sent_at || item.created_at;
      if (!rawDate) return false;
      const itemTs = parseMessageTs(rawDate);
      if (Number.isNaN(itemTs)) return false;
      if (fromTs !== null && itemTs < fromTs) return false;
      if (toTs !== null && itemTs > toTs) return false;
    }
    return true;
  });
}

export function formatWhatsAppCurrency(amount?: number | null, currency = 'INR'): string {
  const numeric = typeof amount === 'number' && Number.isFinite(amount) ? amount : 0;
  try {
    return new Intl.NumberFormat('en-IN', {
      style: 'currency',
      currency: currency || 'INR',
      minimumFractionDigits: 2,
      maximumFractionDigits: 4,
    }).format(numeric);
  } catch {
    return `${currency || 'INR'} ${numeric.toFixed(2)}`;
  }
}

export function getCurrentBillingPeriod(): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
  }).formatToParts(new Date());
  const y = parts.find((p) => p.type === 'year')?.value || String(new Date().getUTCFullYear());
  const m = parts.find((p) => p.type === 'month')?.value || String(new Date().getUTCMonth() + 1).padStart(2, '0');
  return `${y}-${m}`;
}

export function getBillingPeriodOptions(monthsBack = 6): Array<{ value: string; label: string }> {
  const options: Array<{ value: string; label: string }> = [];
  const [curY, curM] = getCurrentBillingPeriod().split('-').map((n) => parseInt(n, 10));
  const cursor = new Date(Date.UTC(curY, curM - 1, 15));
  for (let i = 0; i < monthsBack; i += 1) {
    const year = cursor.getUTCFullYear();
    const month = String(cursor.getUTCMonth() + 1).padStart(2, '0');
    const value = `${year}-${month}`;
    const label = cursor.toLocaleDateString('en-US', { timeZone: 'Asia/Kolkata', year: 'numeric', month: 'short' });
    options.push({ value, label });
    cursor.setUTCMonth(cursor.getUTCMonth() - 1);
  }
  return options;
}
