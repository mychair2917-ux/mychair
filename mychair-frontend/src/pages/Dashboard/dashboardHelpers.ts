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
