export const EMPLOYEE_ROLE_LABELS: Record<string, string> = {
  salon_owner: 'Salon Owner',
  salon_manager: 'Manager',
  employee: 'Staff',
};

export const EMPLOYEE_ROLE_FILTER_OPTIONS = [
  { value: '', label: 'All roles' },
  { value: 'salon_manager', label: 'Manager' },
  { value: 'employee', label: 'Staff' },
];

export const SUPER_ADMIN_EMPLOYEE_ROLE_FILTER_OPTIONS = [
  { value: '', label: 'All roles' },
  { value: 'salon_owner', label: 'Salon Owner' },
  { value: 'salon_manager', label: 'Manager' },
  { value: 'employee', label: 'Staff' },
];

export const EMPLOYEE_STATUS_FILTER_OPTIONS = [
  { value: '', label: 'All statuses' },
  { value: 'ACTIVE', label: 'Active' },
  { value: 'INACTIVE', label: 'Inactive' },
];
