import type {
  AppointmentListItem,
  AppointmentServiceSnapshot,
} from '../redux/slices/appointments/Types';
import type { BillListItem } from '../redux/slices/billing/Types';

/**
 * Splits a comma-separated staff string into trimmed non-empty names.
 */
export function splitCommaSeparatedStaffNames(value: string | null | undefined): string[] {
  if (!value) return [];
  return value
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean);
}

/**
 * Collects unique non-empty staff names while preserving first-seen order.
 */
export function collectUniqueStaffNames(rawNames: Array<string | null | undefined>): string[] {
  const seen = new Set<string>();
  const ordered: string[] = [];

  for (const raw of rawNames) {
    const trimmed = (raw ?? '').trim();
    if (!trimmed) continue;
    const key = trimmed.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    ordered.push(trimmed);
  }

  return ordered;
}

function getServiceIdentity(service: AppointmentServiceSnapshot): string {
  const id = (service.service_id || service.salon_service_id || service.name || '').trim();
  return id.toLowerCase();
}

function deduplicateServices(
  services: AppointmentServiceSnapshot[]
): AppointmentServiceSnapshot[] {
  const seen = new Set<string>();
  const ordered: AppointmentServiceSnapshot[] = [];

  for (const service of services) {
    const name = (service.name || '').trim();
    if (!name) continue;
    const key = getServiceIdentity(service);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    ordered.push(service);
  }

  return ordered;
}

/**
 * Collapses staff-expanded service rows belonging to the same appointment into a single row
 * with comma-separated unique staff names under `service_by`, while leaving product rows intact.
 */
export function collapseAppointmentServiceRows(
  items: AppointmentListItem[]
): AppointmentListItem[] {
  if (!items.length) return items;

  const serviceRowsByAppointmentId = new Map<string, AppointmentListItem[]>();

  for (const item of items) {
    if (item.row_kind === 'product') continue;
    const existing = serviceRowsByAppointmentId.get(item.id);
    if (existing) {
      existing.push(item);
    } else {
      serviceRowsByAppointmentId.set(item.id, [item]);
    }
  }

  const emittedServiceIds = new Set<string>();
  const result: AppointmentListItem[] = [];

  for (const item of items) {
    if (item.row_kind === 'product') {
      result.push(item);
      continue;
    }

    if (emittedServiceIds.has(item.id)) {
      continue;
    }
    emittedServiceIds.add(item.id);

    const group = serviceRowsByAppointmentId.get(item.id) ?? [item];
    const first = group[0];

    const allServicesSource =
      first.all_services && first.all_services.length > 0
        ? first.all_services
        : group.flatMap((row) => row.services ?? []);

    const staffNames = collectUniqueStaffNames([
      ...allServicesSource.map((service) => service.staff_name),
      ...group.flatMap((row) => (row.services ?? []).map((service) => service.staff_name)),
      ...group.flatMap((row) => splitCommaSeparatedStaffNames(row.service_by)),
    ]);

    const mergedServices = deduplicateServices([
      ...(first.all_services ?? []),
      ...group.flatMap((row) => row.services ?? []),
    ]);

    result.push({
      ...first,
      services: mergedServices,
      service_by: staffNames.length > 0 ? staffNames.join(', ') : null,
    });
  }

  return result;
}

/**
 * Formats staff names for a billing record into a comma-separated string, or null if empty.
 */
export function formatBillStaffSummary(
  bill: Pick<BillListItem, 'staff_summary' | 'items'>
): string | null {
  const fromSummary = collectUniqueStaffNames(splitCommaSeparatedStaffNames(bill.staff_summary));
  if (fromSummary.length > 0) {
    return fromSummary.join(', ');
  }

  const fromItems = collectUniqueStaffNames(
    (bill.items ?? []).map((item) => item.staff_name)
  );
  return fromItems.length > 0 ? fromItems.join(', ') : null;
}
