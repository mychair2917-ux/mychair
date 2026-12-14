export type DashboardRoleView = 'super_admin' | 'admin' | 'manager' | 'staff';

export interface DashboardKpi {
  key: string;
  label: string;
  value: string;
  sub?: string | null;
  tone: string;
}

export interface DashboardQuickAction {
  key: string;
  label: string;
  module: string;
}

export interface TrendPoint {
  label: string;
  value: number;
}

export interface DashboardAppointmentItem {
  id: string;
  time: string;
  client_name: string;
  service_summary: string;
  staff_name: string;
  status: string;
}

export interface PerformanceItem {
  id: string;
  name: string;
  subtitle?: string | null;
  value: string;
}

export interface DashboardAlert {
  key: string;
  title: string;
  message: string;
  severity: 'info' | 'warning' | 'error';
}

export interface DashboardOperation {
  key: string;
  label: string;
  value: string;
  sub?: string | null;
}

export interface StaffPerformanceMetrics {
  monthly_services: number;
  customer_rating?: number | null;
  target_progress_percent: number;
}

export interface AttendanceSnapshot {
  present_count: number;
  late_count: number;
  absent_count: number;
  leave_count?: number;
  total_staff: number;
}

export interface StaffAttendanceStatus {
  status?: string | null;
  is_checked_in: boolean;
  is_checked_out: boolean;
  total_hours: number;
}

export interface PaymentMethodTotals {
  cash: number;
  upi: number;
  card: number;
  other: number;
  total: number;
  transaction_count: number;
}

export interface DashboardPaymentSummary {
  today: PaymentMethodTotals;
  monthly: PaymentMethodTotals;
  today_date: string;
  month_label: string;
  currency: string;
  timezone: string;
}

export interface DashboardServiceEarningItem {
  id: string;
  date: string;
  service_name: string;
  item_type: 'SERVICE' | 'PRODUCT' | string;
  client_name?: string | null;
  appointment_id?: string | null;
  invoice_id?: string | null;
  invoice_number?: string | null;
  service_value: number;
  commission_rate_pct: number;
  commission_earned: number;
  earning_status: string;
}

export interface PersonalEarningsOverview {
  today_services_count: number;
  today_service_value: number;
  today_product_value: number;
  today_earnings: number;
  today_service_earnings: number;
  today_product_earnings: number;
  month_services_count: number;
  month_service_value: number;
  month_product_value: number;
  month_earnings: number;
  month_service_earnings: number;
  month_product_earnings: number;
  service_incentive_percent: number;
  product_incentive_percent: number;
  incentive_base: boolean;
  timezone: string;
  recent_services: DashboardServiceEarningItem[];
}

export interface StaffPerformanceSummaryItem {
  staff_id: string;
  staff_name: string;
  role: string;
  today_services_count: number;
  today_service_value: number;
  today_earnings: number;
  month_services_count: number;
  month_service_value: number;
  month_earnings: number;
  service_incentive_percent: number;
  incentive_base: boolean;
}

export interface TeamPerformanceOverview {
  today_services_count: number;
  today_service_value: number;
  today_staff_earnings: number;
  month_services_count: number;
  month_service_value: number;
  month_staff_earnings: number;
  can_inspect_staff: boolean;
  timezone: string;
  staff_breakdown: StaffPerformanceSummaryItem[];
}

export interface DashboardData {
  role_view: DashboardRoleView;
  subtitle: string;
  kpis: DashboardKpi[];
  quick_actions: DashboardQuickAction[];
  revenue_trend: TrendPoint[];
  appointment_trend: TrendPoint[];
  upcoming_appointments: DashboardAppointmentItem[];
  top_staff: PerformanceItem[];
  top_services: PerformanceItem[];
  top_salons: PerformanceItem[];
  operations: DashboardOperation[];
  alerts: DashboardAlert[];
  attendance_summary?: AttendanceSnapshot | null;
  staff_attendance?: StaffAttendanceStatus | null;
  performance?: StaffPerformanceMetrics | null;
  payment_summary?: DashboardPaymentSummary | null;
  personal_earnings?: PersonalEarningsOverview | null;
  team_performance?: TeamPerformanceOverview | null;
  revenue_date?: string | null;
  revenue_today_date?: string | null;
  revenue_timezone?: string | null;
  can_select_revenue_date?: boolean;
}

export interface DashboardQueryParams {
  salonId?: string;
  revenueDate?: string;
}

export interface DashboardRevenueQueryParams {
  date?: string;
  salonId?: string;
}

export interface DashboardDateRevenue {
  date: string;
  today_date: string;
  is_today: boolean;
  revenue: number;
  formatted_revenue: string;
  label: string;
  currency: string;
  timezone: string;
  scope: 'all_salons' | 'salon';
}
