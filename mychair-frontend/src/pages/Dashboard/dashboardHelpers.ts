export function formatKpiValue(key: string, value: string): string {
  if (
    key.includes('revenue') ||
    key.includes('incentive') ||
    key.includes('earning') ||
    key.includes('service_value')
  ) {
    const numeric = Number(String(value).replace(/,/g, ''));
    if (Number.isFinite(numeric)) {
      return new Intl.NumberFormat('en-IN', {
        style: 'currency',
        currency: 'INR',
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      }).format(numeric);
    }
  }
  return value;
}

export function formatINRCurrency(amount: number | null | undefined): string {
  const safe = typeof amount === 'number' && Number.isFinite(amount) ? amount : 0;
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(safe);
}

export function buildMyEarningsPath(options: {
  isSuperAdminRole: boolean;
  orgId?: string | null;
  employeeId?: string;
  adminRoutePath: string;
  orgRoutePath: string;
}): string | null {
  const search = options.employeeId ? `?employeeId=${encodeURIComponent(options.employeeId)}` : '';
  if (options.isSuperAdminRole) {
    return `/${options.adminRoutePath}${search}`;
  }
  if (!options.orgId || options.orgId === 'system') {
    return null;
  }
  return `/orgs/${options.orgId}/${options.orgRoutePath}${search}`;
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export function isValidIsoDate(dateStr: string | null | undefined): dateStr is string {
  if (!dateStr || !ISO_DATE_RE.test(dateStr)) return false;
  const [y, m, d] = dateStr.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return (
    dt.getUTCFullYear() === y &&
    dt.getUTCMonth() === m - 1 &&
    dt.getUTCDate() === d
  );
}

export function isFutureRevenueDate(dateStr: string, todayDateStr: string): boolean {
  if (!isValidIsoDate(dateStr) || !isValidIsoDate(todayDateStr)) return false;
  return dateStr > todayDateStr;
}

export function clampRevenueDate(dateStr: string | null | undefined, todayDateStr: string): string {
  if (!isValidIsoDate(dateStr)) return todayDateStr;
  return dateStr > todayDateStr ? todayDateStr : dateStr;
}

export function shiftIsoDate(dateStr: string, deltaDays: number): string {
  if (!isValidIsoDate(dateStr)) return dateStr;
  const [y, m, d] = dateStr.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + deltaDays));
  const year = dt.getUTCFullYear();
  const month = String(dt.getUTCMonth() + 1).padStart(2, '0');
  const day = String(dt.getUTCDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

export function getRevenueCardLabel(
  baseLabel: string,
  selectedDate: string,
  todayDate: string
): string {
  if (selectedDate === todayDate) return baseLabel;
  return baseLabel.replace(/^Today's\s+/i, '');
}
