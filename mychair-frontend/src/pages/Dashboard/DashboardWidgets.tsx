import React, { useMemo } from 'react';
import ReactECharts from 'echarts-for-react';
import {
  AlertCircle,
  ArrowUpRight,
  Banknote,
  Bell,
  Calendar as CalendarIcon,
  ChevronLeft,
  ChevronRight,
  Clock,
  CreditCard,
  HandCoins,
  IndianRupee,
  QrCode,
  Scissors,
  Star,
  TrendingUp,
  Users,
  Wallet,
} from 'lucide-react';

import '../../utils/echarts-init';
import { cn } from '../../utils/cn';
import type {
  DashboardAlert,
  DashboardKpi,
  DashboardOperation,
  DashboardPaymentSummary,
  DashboardQuickAction,
  PaymentMethodTotals,
  PerformanceItem,
  PersonalEarningsOverview,
  TeamPerformanceOverview,
  TrendPoint,
} from '../../redux/slices/dashboard/Types';
import { formatKpiValue } from './dashboardActions';
import { getRevenueCardLabel } from './dashboardHelpers';
import { formatCurrency } from '../../utils/currency';
import { formatDateDMY } from '../../utils/utilities';

const KPI_TONES: Record<string, string> = {
  blue: 'bg-blue-50 text-blue-600',
  emerald: 'bg-emerald-50 text-emerald-600',
  purple: 'bg-purple-50 text-purple-600',
  gold: 'bg-[var(--color-brand-gold-light)]/20 text-[var(--color-brand-gold)]',
  amber: 'bg-amber-50 text-amber-600',
};

const KPI_ICONS: Record<string, React.ElementType> = {
  appointments_today: CalendarIcon,
  active_appointments: CalendarIcon,
  today_revenue: TrendingUp,
  monthly_revenue: TrendingUp,
  walk_ins: Users,
  active_clients: Users,
  total_users: Users,
  total_staff: Users,
  total_salons: Users,
  active_salons: Users,
  inventory_alerts: AlertCircle,
  low_stock: AlertCircle,
  staff_present: Users,
  staff_attendance: Users,
  pending_services: Clock,
  pending_leave_requests: Clock,
  incentives_earned: HandCoins,
  completed_services: Scissors,
  today_service_value: Scissors,
  today_earnings: Wallet,
  my_service_value: Scissors,
  my_earnings: Wallet,
  team_service_value: Users,
  team_staff_earnings: HandCoins,
  attendance_status: Clock,
  unread_notifications: Bell,
  business_alerts: AlertCircle,
  subscription_alerts: AlertCircle,
};

const SectionCard: React.FC<{ children: React.ReactNode; className?: string }> = ({
  children,
  className,
}) => (
  <div
    className={cn(
      'min-w-0 rounded-2xl border border-[var(--color-border-soft)] bg-white p-3.5 sm:p-5 shadow-soft md:p-6',
      className
    )}
  >
    {children}
  </div>
);

const SectionHeading: React.FC<{ children: React.ReactNode; className?: string }> = ({
  children,
  className,
}) => (
  <h2
    className={cn(
      'text-sm font-bold tracking-tight text-[var(--color-text-primary)] sm:text-base md:text-lg',
      className
    )}
  >
    {children}
  </h2>
);

export interface RevenueHistoryControls {
  selectedDate: string;
  todayDate: string;
  isToday: boolean;
  isLoading?: boolean;
  isError?: boolean;
  overrideValue?: string;
  overrideLabel?: string;
  onDateChange: (date: string) => void;
  onPrevDay: () => void;
  onNextDay: () => void;
  onResetToday?: () => void;
  onRetry?: () => void;
}

export const KpiGrid: React.FC<{
  kpis: DashboardKpi[];
  onKpiClick?: (key: string) => void;
  revenueHistory?: RevenueHistoryControls;
}> = ({ kpis, onKpiClick, revenueHistory }) => {
  if (!kpis.length) return null;

  return (
    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-[repeat(auto-fill,minmax(min(100%,220px),1fr))] sm:gap-4 md:gap-5">
      {kpis.map((kpi) => {
        const Icon = KPI_ICONS[kpi.key] || TrendingUp;
        const tone = KPI_TONES[kpi.tone] || KPI_TONES.blue;
        const hasRevenueHistory = Boolean(revenueHistory && kpi.key === 'today_revenue');
        const isClickable = Boolean(onKpiClick && kpi.key === 'pending_leave_requests');
        const Wrapper = isClickable ? 'button' : 'div';

        if (hasRevenueHistory && revenueHistory) {
          const displayLabel =
            revenueHistory.overrideLabel ??
            getRevenueCardLabel(kpi.label, revenueHistory.selectedDate, revenueHistory.todayDate);
          const displayValue = revenueHistory.overrideValue ?? kpi.value;

          return (
            <SectionCard
              key={kpi.key}
              className="col-span-2 sm:col-span-1 flex h-full min-h-[120px] sm:min-h-[148px] flex-col p-3 sm:p-5"
            >
              <div className="flex h-full w-full flex-col text-left">
                <div className="flex items-start justify-between gap-2">
                  <div
                    className={cn(
                      'flex h-9 w-9 sm:h-11 sm:w-11 shrink-0 items-center justify-center rounded-xl sm:rounded-2xl',
                      tone
                    )}
                  >
                    <Icon className="h-4 w-4 sm:h-5 sm:w-5" />
                  </div>
                  {!revenueHistory.isToday && revenueHistory.onResetToday ? (
                    <button
                      type="button"
                      onClick={revenueHistory.onResetToday}
                      className="shrink-0 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[10px] sm:text-xs font-semibold text-emerald-700 transition-colors hover:bg-emerald-100"
                    >
                      Today
                    </button>
                  ) : (
                    kpi.sub && (
                      <span className="shrink-0 rounded-full bg-[var(--color-surface-muted)] px-2 py-0.5 text-[10px] sm:text-xs font-semibold text-[var(--color-text-secondary)]">
                        {kpi.sub}
                      </span>
                    )
                  )}
                </div>

                <p className="mt-auto pt-2.5 sm:pt-3 text-xs sm:text-sm font-medium text-[var(--color-text-secondary)] line-clamp-1">
                  {displayLabel}
                </p>
                <p className="mt-0.5 text-[11px] font-medium text-[var(--color-text-secondary)]">
                  Selected Date:{' '}
                  <span className="font-semibold text-[var(--color-text-primary)]">
                    {formatDateDMY(revenueHistory.selectedDate)}
                  </span>
                </p>

                {revenueHistory.isError ? (
                  <div className="mt-1 flex items-center gap-2 text-xs font-medium text-red-600">
                    <span>Unable to load</span>
                    {revenueHistory.onRetry && (
                      <button
                        type="button"
                        onClick={revenueHistory.onRetry}
                        className="font-semibold underline hover:text-red-700"
                      >
                        Retry
                      </button>
                    )}
                  </div>
                ) : (
                  <h3
                    className={cn(
                      'mt-0.5 sm:mt-1 text-lg sm:text-2xl font-bold leading-tight text-[var(--color-text-primary)] transition-opacity',
                      revenueHistory.isLoading && 'opacity-50'
                    )}
                  >
                    {formatKpiValue(kpi.key, displayValue)}
                  </h3>
                )}

                <div className="mt-2.5 flex items-center gap-1 border-t border-[var(--color-border-soft)] pt-2">
                  <button
                    type="button"
                    onClick={revenueHistory.onPrevDay}
                    aria-label="Previous day revenue"
                    title="Previous day"
                    className="flex h-8 w-8 sm:h-7 sm:w-7 shrink-0 items-center justify-center rounded-lg border border-[var(--color-border-soft)] bg-[var(--color-surface-muted)] text-[var(--color-text-secondary)] transition-colors hover:border-[var(--color-brand-gold-light)] hover:bg-white hover:text-[var(--color-text-primary)]"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                  </button>
                  <input
                    type="date"
                    aria-label="Select revenue date"
                    value={revenueHistory.selectedDate}
                    max={revenueHistory.todayDate}
                    onChange={(event) => revenueHistory.onDateChange(event.target.value)}
                    className="h-8 sm:h-7 min-w-0 flex-1 rounded-lg border border-[var(--color-border-soft)] bg-[var(--color-surface-muted)] px-2 text-xs font-medium text-[var(--color-text-primary)] focus:border-[var(--color-brand-gold)] focus:bg-white focus:outline-none"
                  />
                  <button
                    type="button"
                    onClick={revenueHistory.onNextDay}
                    disabled={revenueHistory.isToday}
                    aria-label="Next day revenue"
                    title={revenueHistory.isToday ? 'Future dates are disabled' : 'Next day'}
                    className={cn(
                      'flex h-8 w-8 sm:h-7 sm:w-7 shrink-0 items-center justify-center rounded-lg border border-[var(--color-border-soft)] bg-[var(--color-surface-muted)] text-[var(--color-text-secondary)] transition-colors',
                      revenueHistory.isToday
                        ? 'cursor-not-allowed opacity-40'
                        : 'hover:border-[var(--color-brand-gold-light)] hover:bg-white hover:text-[var(--color-text-primary)]'
                    )}
                  >
                    <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            </SectionCard>
          );
        }

        return (
          <SectionCard key={kpi.key} className="flex h-full min-h-[120px] sm:min-h-[148px] flex-col p-3 sm:p-5">
            <Wrapper
              type={isClickable ? 'button' : undefined}
              onClick={isClickable ? () => onKpiClick?.(kpi.key) : undefined}
              className={cn(
                'flex h-full w-full flex-col text-left',
                isClickable &&
                  'cursor-pointer transition-shadow hover:shadow-md focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-brand-gold)]'
              )}
            >
              <div className="flex items-start justify-between gap-2">
                <div className={cn('flex h-9 w-9 sm:h-11 sm:w-11 shrink-0 items-center justify-center rounded-xl sm:rounded-2xl', tone)}>
                  <Icon className="h-4 w-4 sm:h-5 sm:w-5" />
                </div>
                {kpi.sub && (
                  <span className="shrink-0 rounded-full bg-[var(--color-surface-muted)] px-2 py-0.5 text-[10px] sm:text-xs font-semibold text-[var(--color-text-secondary)]">
                    {kpi.sub}
                  </span>
                )}
              </div>
              <p className="mt-auto pt-2.5 sm:pt-4 text-xs sm:text-sm font-medium text-[var(--color-text-secondary)] line-clamp-2 sm:line-clamp-1">
                {kpi.label}
              </p>
              <h3 className="mt-0.5 sm:mt-1 break-words text-base sm:text-2xl font-bold leading-tight text-[var(--color-text-primary)]">
                {formatKpiValue(kpi.key, kpi.value)}
              </h3>
              {isClickable && (
                <p className="mt-1.5 sm:mt-2 text-[10px] sm:text-xs font-semibold text-[var(--color-brand-gold-dark)]">
                  View requests
                </p>
              )}
            </Wrapper>
          </SectionCard>
        );
      })}
    </div>
  );
};

export const QuickActionsBar: React.FC<{
  actions: DashboardQuickAction[];
  onAction: (key: string) => void;
}> = ({ actions, onAction }) => {
  if (!actions.length) return null;

  return (
    <SectionCard>
      <SectionHeading className="mb-3 sm:mb-4">Quick Actions</SectionHeading>
      <div className="flex flex-wrap gap-2 sm:gap-2.5">
        {actions.map((action) => (
          <button
            key={action.key}
            type="button"
            onClick={() => onAction(action.key)}
            className="min-h-[44px] rounded-xl border border-[var(--color-border-soft)] bg-[var(--color-surface-muted)] px-3.5 py-2 sm:px-4 sm:py-2.5 text-xs sm:text-sm font-semibold text-[var(--color-text-primary)] transition-all hover:border-[var(--color-brand-gold-light)] hover:bg-white hover:text-[var(--color-brand-gold-dark)] hover:shadow-xs active:scale-[0.98]"
          >
            {action.label}
          </button>
        ))}
      </div>
    </SectionCard>
  );
};

const useTrendChartOption = (title: string, points: TrendPoint[], color: string) =>
  useMemo(
    () => ({
      grid: { left: 40, right: 16, top: 32, bottom: 28 },
      tooltip: { trigger: 'axis' },
      xAxis: {
        type: 'category',
        data: points.map((point) => point.label),
        axisLine: { lineStyle: { color: '#e5e7eb' } },
        axisLabel: { color: '#6b7280' },
      },
      yAxis: {
        type: 'value',
        axisLine: { show: false },
        splitLine: { lineStyle: { color: '#f3f4f6' } },
        axisLabel: { color: '#6b7280' },
      },
      series: [
        {
          name: title,
          type: 'line',
          smooth: true,
          data: points.map((point) => point.value),
          lineStyle: { color, width: 3 },
          itemStyle: { color },
          areaStyle: { color: `${color}22` },
        },
      ],
    }),
    [color, points, title]
  );

export const TrendCharts: React.FC<{
  revenueTrend: TrendPoint[];
  appointmentTrend: TrendPoint[];
}> = ({ revenueTrend, appointmentTrend }) => {
  const hasRevenue = revenueTrend.length > 0;
  const hasAppointments = appointmentTrend.length > 0;
  if (!hasRevenue && !hasAppointments) return null;

  const revenueOption = useTrendChartOption('Revenue', revenueTrend, '#059669');
  const appointmentOption = useTrendChartOption('Appointments', appointmentTrend, '#2563eb');

  return (
    <div
      className={cn(
        'grid gap-5',
        hasRevenue && hasAppointments
          ? 'grid-cols-1 lg:grid-cols-2'
          : 'grid-cols-1'
      )}
    >
      {hasRevenue && (
        <SectionCard className="h-full">
          <SectionHeading className="mb-4">Revenue Trend</SectionHeading>
          <ReactECharts option={revenueOption} style={{ height: 260 }} />
        </SectionCard>
      )}
      {hasAppointments && (
        <SectionCard className="h-full">
          <SectionHeading className="mb-4">Appointment Trend</SectionHeading>
          <ReactECharts option={appointmentOption} style={{ height: 260 }} />
        </SectionCard>
      )}
    </div>
  );
};

export const PerformanceList: React.FC<{
  title: string;
  items: PerformanceItem[];
  icon?: React.ElementType;
}> = ({ title, items, icon: Icon = Star }) => {
  if (!items.length) return null;

  return (
    <SectionCard className="h-full">
      <div className="mb-4 flex items-center justify-between gap-3">
        <SectionHeading>{title}</SectionHeading>
        <Icon className="h-4 w-4 text-[var(--color-brand-gold)]" />
      </div>
      <div className="space-y-4">
        {items.map((item) => (
          <div key={item.id} className="flex items-center justify-between gap-3">
            <div className="min-w-0">
              <h4 className="truncate text-sm font-semibold text-[var(--color-text-primary)]">
                {item.name}
              </h4>
              {item.subtitle && (
                <p className="text-xs text-[var(--color-text-secondary)]">{item.subtitle}</p>
              )}
            </div>
            <span className="shrink-0 text-sm font-bold text-[var(--color-brand-gold-dark)]">
              {formatPerformanceValue(item.value)}
            </span>
          </div>
        ))}
      </div>
    </SectionCard>
  );
};

export const OperationsPanel: React.FC<{
  operations: DashboardOperation[];
  onOperationClick?: (key: string) => void;
}> = ({ operations, onOperationClick }) => {
  if (!operations.length) return null;

  return (
    <SectionCard className="h-full">
      <SectionHeading className="mb-4">Operations</SectionHeading>
      <div className="space-y-3">
        {operations.map((op) => {
          const isClickable = Boolean(
            onOperationClick && op.key === 'pending_leave_requests'
          );
          const Wrapper = isClickable ? 'button' : 'div';

          return (
            <Wrapper
              key={op.key}
              type={isClickable ? 'button' : undefined}
              onClick={isClickable ? () => onOperationClick?.(op.key) : undefined}
              className={cn(
                'flex w-full items-center justify-between gap-3 rounded-xl border border-gray-100 px-4 py-3 text-left',
                isClickable &&
                  'cursor-pointer transition-colors hover:bg-gray-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-brand-gold)]'
              )}
            >
              <div className="min-w-0">
                <p className="text-sm font-semibold text-[var(--color-text-primary)]">{op.label}</p>
                {op.sub && <p className="text-xs text-[var(--color-text-secondary)]">{op.sub}</p>}
              </div>
              <span className="shrink-0 text-lg font-bold text-[var(--color-brand-gold-dark)]">
                {op.value}
              </span>
            </Wrapper>
          );
        })}
      </div>
    </SectionCard>
  );
};

const ALERT_STYLES: Record<DashboardAlert['severity'], string> = {
  error: 'bg-red-50',
  warning: 'bg-amber-50',
  info: 'bg-blue-50',
};

const ALERT_ICON_STYLES: Record<DashboardAlert['severity'], string> = {
  error: 'text-red-500',
  warning: 'text-amber-500',
  info: 'text-blue-500',
};

const ALERT_TEXT_STYLES: Record<DashboardAlert['severity'], string> = {
  error: 'text-red-800',
  warning: 'text-amber-800',
  info: 'text-blue-800',
};

export const AlertsPanel: React.FC<{ alerts: DashboardAlert[] }> = ({ alerts }) => {
  if (!alerts.length) return null;

  return (
    <SectionCard className="h-full">
      <SectionHeading className="mb-4">Action Required</SectionHeading>
      <div className="space-y-3">
        {alerts.map((alert) => (
          <div
            key={alert.key}
            className={cn('flex items-start gap-3 rounded-xl p-3', ALERT_STYLES[alert.severity])}
          >
            <AlertCircle
              className={cn('mt-0.5 h-5 w-5 shrink-0', ALERT_ICON_STYLES[alert.severity])}
            />
            <div>
              <h4 className={cn('text-sm font-semibold', ALERT_TEXT_STYLES[alert.severity])}>
                {alert.title}
              </h4>
              <p className="mt-1 text-xs text-[var(--color-text-secondary)]">{alert.message}</p>
            </div>
          </div>
        ))}
      </div>
    </SectionCard>
  );
};

export const StaffPerformancePanel: React.FC<{
  monthlyServices: number;
  targetProgress: number;
}> = ({ monthlyServices, targetProgress }) => (
  <SectionCard className="h-full">
    <SectionHeading className="mb-4">Performance</SectionHeading>
    <div className="space-y-4">
      <div>
        <p className="text-sm text-[var(--color-text-secondary)]">Monthly Services</p>
        <p className="text-2xl font-bold text-[var(--color-text-primary)]">{monthlyServices}</p>
      </div>
      <div>
        <div className="mb-2 flex items-center justify-between text-sm">
          <span className="text-[var(--color-text-secondary)]">Target Progress</span>
          <span className="font-semibold text-[var(--color-brand-gold-dark)]">
            {targetProgress.toFixed(0)}%
          </span>
        </div>
        <div className="h-2 overflow-hidden rounded-full bg-gray-100">
          <div
            className="h-full rounded-full bg-[var(--color-brand-gold)] transition-all"
            style={{ width: `${Math.min(targetProgress, 100)}%` }}
          />
        </div>
      </div>
    </div>
  </SectionCard>
);

function formatPerformanceValue(value: string): string {
  const numeric = Number(String(value).replace(/,/g, ''));
  if (Number.isFinite(numeric) && /^\d/.test(value.trim())) {
    return formatCurrency(numeric);
  }
  return value;
}

export const PaymentCollectionSection: React.FC<{
  summary?: DashboardPaymentSummary | null;
}> = ({ summary }) => {
  if (!summary) return null;

  const { today, monthly, today_date: todayDate, month_label: monthLabel } = summary;
  const formattedToday = formatDateDMY(todayDate);
  const hasAnyCollection = today.total > 0 || monthly.total > 0;

  const renderGroup = (
    title: string,
    periodBadge: string,
    totals: PaymentMethodTotals,
    periodWord: 'today' | 'this month',
    cardLabels: { cash: string; upi: string; card: string; total: string }
  ) => {
    const shareText = (part: number, whole: number) => {
      if (whole <= 0) return `0% of ${periodWord}`;
      return `${Math.round((part / whole) * 100)}% of ${periodWord}`;
    };

    const cardAmount = totals.card ?? 0;
    const cards = [
      {
        key: 'cash',
        label: cardLabels.cash,
        amount: totals.cash,
        helper: shareText(totals.cash, totals.total),
        icon: Banknote,
        cardTint: 'border-emerald-200/80 bg-emerald-50/40',
        iconTint: 'bg-emerald-100 text-emerald-700',
        badgeText: 'Cash',
        badgeClass: 'bg-emerald-100 text-emerald-800',
      },
      {
        key: 'upi',
        label: cardLabels.upi,
        amount: totals.upi,
        helper: shareText(totals.upi, totals.total),
        icon: QrCode,
        cardTint: 'border-indigo-200/80 bg-indigo-50/40',
        iconTint: 'bg-indigo-100 text-indigo-700',
        badgeText: 'UPI',
        badgeClass: 'bg-indigo-100 text-indigo-800',
      },
      {
        key: 'card',
        label: cardLabels.card,
        amount: cardAmount,
        helper: shareText(cardAmount, totals.total),
        icon: CreditCard,
        cardTint: 'border-sky-200/80 bg-sky-50/40',
        iconTint: 'bg-sky-100 text-sky-700',
        badgeText: 'Card',
        badgeClass: 'bg-sky-100 text-sky-800',
      },
      {
        key: 'total',
        label: cardLabels.total,
        amount: totals.total,
        helper:
          totals.other > 0
            ? `Includes ${formatCurrency(totals.other)} other (${totals.transaction_count} bills)`
            : `${totals.transaction_count} bill${totals.transaction_count === 1 ? '' : 's'}`,
        icon: Wallet,
        cardTint: 'border-[var(--color-brand-gold-light)]/60 bg-[var(--color-surface-muted)]/60',
        iconTint: 'bg-[var(--color-brand-gold)]/15 text-[var(--color-brand-gold-dark)]',
        badgeText: 'Total',
        badgeClass: 'bg-[var(--color-brand-gold)]/15 text-[var(--color-brand-gold-dark)]',
      },
    ];

    return (
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
            {title}
          </h3>
          <span className="rounded-full bg-[var(--color-surface-muted)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--color-text-secondary)]">
            {periodBadge}
          </span>
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 2xl:grid-cols-4">
          {cards.map((card) => {
            const Icon = card.icon;
            return (
              <div
                key={card.key}
                className={cn(
                  'flex flex-col justify-between rounded-2xl border p-4 transition-shadow hover:shadow-sm',
                  card.cardTint
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <div
                    className={cn(
                      'flex h-10 w-10 shrink-0 items-center justify-center rounded-xl',
                      card.iconTint
                    )}
                  >
                    <Icon className="h-5 w-5" />
                  </div>
                  <span
                    className={cn(
                      'rounded-full px-2.5 py-0.5 text-[11px] font-bold',
                      card.badgeClass
                    )}
                  >
                    {card.badgeText}
                  </span>
                </div>
                <div className="mt-3">
                  <p className="text-xs font-semibold text-[var(--color-text-secondary)]">
                    {card.label}
                  </p>
                  <p className="mt-1 text-xl font-bold text-[var(--color-text-primary)] sm:text-2xl">
                    {formatCurrency(card.amount)}
                  </p>
                  <p className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
                    {card.helper}
                  </p>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    );
  };

  const breakdownRows = [
    {
      label: 'Cash',
      today: today.cash,
      monthly: monthly.cash,
      dotClass: 'bg-emerald-500',
    },
    {
      label: 'UPI',
      today: today.upi,
      monthly: monthly.upi,
      dotClass: 'bg-indigo-500',
    },
    {
      label: 'Card',
      today: today.card ?? 0,
      monthly: monthly.card ?? 0,
      dotClass: 'bg-sky-500',
    },
    ...((today.other ?? 0) > 0 || (monthly.other ?? 0) > 0
      ? [
          {
            label: 'Other',
            today: today.other ?? 0,
            monthly: monthly.other ?? 0,
            dotClass: 'bg-gray-400',
          },
        ]
      : []),
  ];

  return (
    <SectionCard className="space-y-5">
      <div className="flex flex-col justify-between gap-2 border-b border-[var(--color-border-soft)] pb-4 sm:flex-row sm:items-center">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-[var(--color-brand-gold)]/15 text-[var(--color-brand-gold-dark)]">
            <IndianRupee className="h-5 w-5" />
          </div>
          <div>
            <SectionHeading>Payment Collection Tracking</SectionHeading>
            <p className="text-xs text-[var(--color-text-secondary)]">
              Actual Cash, UPI, Card &amp; other payment receipts · {formattedToday} & {monthLabel}
            </p>
          </div>
        </div>
        <span className="inline-flex w-fit items-center rounded-full border border-[var(--color-border-strong)] bg-[var(--color-surface-bg)] px-3 py-1 text-xs font-semibold text-[var(--color-text-secondary)]">
          Currency: INR (₹)
        </span>
      </div>

      {!hasAnyCollection && (
        <div className="rounded-xl border border-dashed border-[var(--color-border-strong)] bg-[var(--color-surface-bg)]/60 px-4 py-3 text-xs text-[var(--color-text-secondary)]">
          No eligible payment collections recorded for today ({formattedToday}) or {monthLabel} yet.
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-2">
        {renderGroup("Today's Payment Summary", formattedToday, today, 'today', {
          cash: "Today's Cash Collection",
          upi: "Today's UPI Collection",
          card: "Today's Card Collection",
          total: "Today's Total Collection",
        })}
        {renderGroup('Monthly Payment Summary', monthLabel, monthly, 'this month', {
          cash: 'Monthly Cash Collection',
          upi: 'Monthly UPI Collection',
          card: 'Monthly Card Collection',
          total: 'Monthly Total Collection',
        })}
      </div>

      <div className="overflow-hidden rounded-xl border border-[var(--color-border-soft)]">
        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-[var(--color-border-soft)] text-sm">
            <thead className="bg-[var(--color-surface-bg)] text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
              <tr>
                <th className="px-4 py-2.5 text-left">Payment Type</th>
                <th className="px-4 py-2.5 text-right">Today&apos;s Collection</th>
                <th className="px-4 py-2.5 text-right">Monthly Collection</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--color-border-soft)] bg-white">
              {breakdownRows.map((row) => (
                <tr key={row.label} className="hover:bg-[var(--color-surface-bg)]/50">
                  <td className="px-4 py-2.5 font-medium text-[var(--color-text-primary)]">
                    <span className="inline-flex items-center gap-2">
                      <span className={cn('h-2.5 w-2.5 rounded-full', row.dotClass)} />
                      {row.label}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 text-right font-semibold tabular-nums text-[var(--color-text-primary)]">
                    {formatCurrency(row.today)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-semibold tabular-nums text-[var(--color-text-primary)]">
                    {formatCurrency(row.monthly)}
                  </td>
                </tr>
              ))}
              <tr className="bg-[var(--color-surface-muted)]/60 font-bold text-[var(--color-text-primary)]">
                <td className="px-4 py-3">Total</td>
                <td className="px-4 py-3 text-right tabular-nums">{formatCurrency(today.total)}</td>
                <td className="px-4 py-3 text-right tabular-nums">{formatCurrency(monthly.total)}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </SectionCard>
  );
};

const EARNING_STATUS_MAP: Record<string, { label: string; className: string }> = {
  EARNED: { label: 'Earned', className: 'bg-emerald-50 text-emerald-700 ring-emerald-200' },
  SETTLED: { label: 'Settled', className: 'bg-teal-50 text-teal-700 ring-teal-200' },
  PARTIALLY_PAID: { label: 'Partially Paid', className: 'bg-blue-50 text-blue-700 ring-blue-200' },
  PARTIALLY_REFUNDED: { label: 'Partial Refund', className: 'bg-amber-50 text-amber-700 ring-amber-200' },
  REFUNDED: { label: 'Refunded', className: 'bg-red-50 text-red-700 ring-red-200' },
  CANCELLED: { label: 'Cancelled', className: 'bg-gray-100 text-gray-600 ring-gray-200' },
  PENDING_PAYMENT: { label: 'Pending Payment', className: 'bg-amber-50 text-amber-700 ring-amber-200' },
  NO_COMMISSION: { label: 'No Commission', className: 'bg-gray-100 text-gray-600 ring-gray-200' },
};

export const EarningStatusBadge: React.FC<{ status?: string }> = ({ status }) => {
  const meta = EARNING_STATUS_MAP[(status || 'EARNED').toUpperCase()] ?? {
    label: status || 'Earned',
    className: 'bg-gray-100 text-gray-700 ring-gray-200',
  };
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-2.5 py-0.5 text-[11px] font-semibold ring-1',
        meta.className
      )}
    >
      {meta.label}
    </span>
  );
};

export const PersonalEarningsSection: React.FC<{
  overview: PersonalEarningsOverview;
  onOpenMyEarnings?: () => void;
}> = ({ overview, onOpenMyEarnings }) => (
  <SectionCard className="space-y-5">
    <div className="flex flex-col justify-between gap-3 border-b border-[var(--color-border-soft)] pb-4 sm:flex-row sm:items-center">
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-[var(--color-brand-gold)]/15 text-[var(--color-brand-gold-dark)]">
          <Wallet className="h-5 w-5" />
        </div>
        <div>
          <SectionHeading>My Work Performance &amp; Earnings</SectionHeading>
          <p className="text-xs text-[var(--color-text-secondary)]">
            Service value performed vs. your actual commission earnings
            {overview.incentive_base && overview.service_incentive_percent > 0
              ? ` · Service rate: ${overview.service_incentive_percent}%`
              : ''}
          </p>
        </div>
      </div>
      {onOpenMyEarnings && (
        <button
          type="button"
          onClick={onOpenMyEarnings}
          className="inline-flex w-fit items-center gap-1.5 rounded-xl border border-[var(--color-border-soft)] bg-[var(--color-surface-muted)] px-3.5 py-2 text-xs font-semibold text-[var(--color-text-primary)] transition-colors hover:border-[var(--color-brand-gold-light)] hover:bg-white hover:text-[var(--color-brand-gold-dark)]"
        >
          View My Earnings
          <ArrowUpRight className="h-3.5 w-3.5" />
        </button>
      )}
    </div>

    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
            Today
          </span>
          <span className="rounded-full bg-blue-50 px-2.5 py-0.5 text-[11px] font-semibold text-blue-700">
            {overview.today_services_count} service{overview.today_services_count === 1 ? '' : 's'}
          </span>
        </div>
        <div className="grid grid-cols-1 min-[360px]:grid-cols-2 gap-2.5 sm:gap-3">
          <div className="min-w-0 rounded-xl border border-[var(--color-border-soft)] bg-white p-3">
            <p className="text-xs font-medium text-[var(--color-text-secondary)]">Total Service Value</p>
            <p className="mt-1 break-words text-lg sm:text-xl font-bold tabular-nums text-[var(--color-text-primary)]">
              {formatCurrency(overview.today_service_value)}
            </p>
          </div>
          <div className="min-w-0 rounded-xl border border-emerald-200/80 bg-emerald-50/50 p-3">
            <p className="text-xs font-medium text-emerald-800">My Earnings</p>
            <p className="mt-1 break-words text-lg sm:text-xl font-bold tabular-nums text-emerald-700">
              {formatCurrency(overview.today_earnings)}
            </p>
          </div>
        </div>
        {overview.today_product_value > 0 && (
          <p className="text-[11px] text-[var(--color-text-secondary)]">
            Includes product sales of {formatCurrency(overview.today_product_value)} (commission:{' '}
            {formatCurrency(overview.today_product_earnings)})
          </p>
        )}
      </div>

      <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
            This Month
          </span>
          <span className="rounded-full bg-purple-50 px-2.5 py-0.5 text-[11px] font-semibold text-purple-700">
            {overview.month_services_count} service{overview.month_services_count === 1 ? '' : 's'}
          </span>
        </div>
        <div className="grid grid-cols-1 min-[360px]:grid-cols-2 gap-2.5 sm:gap-3">
          <div className="min-w-0 rounded-xl border border-[var(--color-border-soft)] bg-white p-3">
            <p className="text-xs font-medium text-[var(--color-text-secondary)]">Total Service Value</p>
            <p className="mt-1 break-words text-lg sm:text-xl font-bold tabular-nums text-[var(--color-text-primary)]">
              {formatCurrency(overview.month_service_value)}
            </p>
          </div>
          <div className="min-w-0 rounded-xl border border-emerald-200/80 bg-emerald-50/50 p-3">
            <p className="text-xs font-medium text-emerald-800">My Earnings</p>
            <p className="mt-1 break-words text-lg sm:text-xl font-bold tabular-nums text-emerald-700">
              {formatCurrency(overview.month_earnings)}
            </p>
          </div>
        </div>
        {overview.month_product_value > 0 && (
          <p className="text-[11px] text-[var(--color-text-secondary)]">
            Includes product sales of {formatCurrency(overview.month_product_value)} (commission:{' '}
            {formatCurrency(overview.month_product_earnings)})
          </p>
        )}
      </div>
    </div>

    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
          Recent Completed Services Breakdown
        </h3>
      </div>

      {overview.recent_services.length === 0 ? (
        <div className="rounded-xl border border-dashed border-[var(--color-border-strong)] bg-[var(--color-surface-bg)]/60 px-4 py-4 text-center text-xs text-[var(--color-text-secondary)]">
          No completed billed services recorded for this month yet.
        </div>
      ) : (
        <>
          <div className="block md:hidden space-y-2.5">
            {overview.recent_services.map((item) => (
              <div
                key={item.id}
                className="rounded-xl border border-[var(--color-border-soft)] bg-white p-3.5 space-y-2"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-semibold text-[var(--color-text-primary)]">
                      {item.service_name}
                    </p>
                    <p className="text-xs text-[var(--color-text-secondary)]">
                      {item.client_name || 'Client'} · {item.invoice_number || item.appointment_id || 'Bill'}
                    </p>
                  </div>
                  <EarningStatusBadge status={item.earning_status} />
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--color-border-soft)] pt-2 text-xs">
                  <span className="text-[var(--color-text-secondary)]">{formatDateDMY(item.date)}</span>
                  <div className="flex flex-wrap items-center gap-3 tabular-nums">
                    <span>
                      Value: <strong>{formatCurrency(item.service_value)}</strong>
                    </span>
                    <span className="font-bold text-emerald-700">
                      Earned: {formatCurrency(item.commission_earned)}
                    </span>
                  </div>
                </div>
              </div>
            ))}
          </div>

          <div className="hidden md:block overflow-hidden rounded-xl border border-[var(--color-border-soft)]">
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-[var(--color-border-soft)] text-sm">
                <thead className="bg-[var(--color-surface-bg)] text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
                  <tr>
                    <th className="px-4 py-2.5 text-left">Service</th>
                    <th className="px-4 py-2.5 text-left">Client / Reference</th>
                    <th className="px-4 py-2.5 text-left">Date</th>
                    <th className="px-4 py-2.5 text-right">Service Value</th>
                    <th className="px-4 py-2.5 text-right">My Earnings</th>
                    <th className="px-4 py-2.5 text-center">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--color-border-soft)] bg-white">
                  {overview.recent_services.map((item) => (
                    <tr key={item.id} className="hover:bg-[var(--color-surface-bg)]/50">
                      <td className="px-4 py-2.5 font-semibold text-[var(--color-text-primary)]">
                        {item.service_name}
                      </td>
                      <td className="px-4 py-2.5 text-xs text-[var(--color-text-secondary)]">
                        {item.client_name || 'Walk-in'} ·{' '}
                        <span className="font-mono">{item.invoice_number || item.appointment_id || '-'}</span>
                      </td>
                      <td className="px-4 py-2.5 text-xs text-[var(--color-text-secondary)]">
                        {formatDateDMY(item.date)}
                      </td>
                      <td className="px-4 py-2.5 text-right font-semibold tabular-nums text-[var(--color-text-primary)]">
                        {formatCurrency(item.service_value)}
                      </td>
                      <td className="px-4 py-2.5 text-right font-bold tabular-nums text-emerald-700">
                        {formatCurrency(item.commission_earned)}
                        {item.commission_rate_pct > 0 ? (
                          <span className="ml-1 text-[11px] font-normal text-gray-500">
                            ({item.commission_rate_pct}%)
                          </span>
                        ) : null}
                      </td>
                      <td className="px-4 py-2.5 text-center">
                        <EarningStatusBadge status={item.earning_status} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  </SectionCard>
);

export const TeamPerformanceSection: React.FC<{
  team: TeamPerformanceOverview;
  onInspectStaff?: (staffId: string) => void;
}> = ({ team, onInspectStaff }) => (
  <SectionCard className="space-y-5">
    <div className="flex flex-col justify-between gap-2 border-b border-[var(--color-border-soft)] pb-4 sm:flex-row sm:items-center">
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-purple-50 text-purple-700">
          <Users className="h-5 w-5" />
        </div>
        <div>
          <SectionHeading>Staff Performance &amp; Earnings</SectionHeading>
          <p className="text-xs text-[var(--color-text-secondary)]">
            Overall team service value and commission earnings for today and this month
          </p>
        </div>
      </div>
    </div>

    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
            Today (All Staff)
          </span>
          <span className="rounded-full bg-blue-50 px-2.5 py-0.5 text-[11px] font-semibold text-blue-700">
            {team.today_services_count} service{team.today_services_count === 1 ? '' : 's'}
          </span>
        </div>
        <div className="grid grid-cols-1 min-[360px]:grid-cols-2 gap-2.5 sm:gap-3">
          <div className="min-w-0 rounded-xl border border-[var(--color-border-soft)] bg-white p-3">
            <p className="text-xs font-medium text-[var(--color-text-secondary)]">Staff Service Value</p>
            <p className="mt-1 break-words text-lg sm:text-xl font-bold tabular-nums text-[var(--color-text-primary)]">
              {formatCurrency(team.today_service_value)}
            </p>
          </div>
          <div className="min-w-0 rounded-xl border border-emerald-200/80 bg-emerald-50/50 p-3">
            <p className="text-xs font-medium text-emerald-800">Staff Earnings</p>
            <p className="mt-1 break-words text-lg sm:text-xl font-bold tabular-nums text-emerald-700">
              {formatCurrency(team.today_staff_earnings)}
            </p>
          </div>
        </div>
      </div>

      <div className="rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)]/60 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
            This Month (All Staff)
          </span>
          <span className="rounded-full bg-purple-50 px-2.5 py-0.5 text-[11px] font-semibold text-purple-700">
            {team.month_services_count} service{team.month_services_count === 1 ? '' : 's'}
          </span>
        </div>
        <div className="grid grid-cols-1 min-[360px]:grid-cols-2 gap-2.5 sm:gap-3">
          <div className="min-w-0 rounded-xl border border-[var(--color-border-soft)] bg-white p-3">
            <p className="text-xs font-medium text-[var(--color-text-secondary)]">Staff Service Value</p>
            <p className="mt-1 break-words text-lg sm:text-xl font-bold tabular-nums text-[var(--color-text-primary)]">
              {formatCurrency(team.month_service_value)}
            </p>
          </div>
          <div className="min-w-0 rounded-xl border border-emerald-200/80 bg-emerald-50/50 p-3">
            <p className="text-xs font-medium text-emerald-800">Staff Earnings</p>
            <p className="mt-1 break-words text-lg sm:text-xl font-bold tabular-nums text-emerald-700">
              {formatCurrency(team.month_staff_earnings)}
            </p>
          </div>
        </div>
      </div>
    </div>

    <div className="space-y-3">
      <h3 className="text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
        Staff-wise Performance Breakdown
      </h3>
      {team.staff_breakdown.length === 0 ? (
        <div className="rounded-xl border border-dashed border-[var(--color-border-strong)] bg-[var(--color-surface-bg)]/60 px-4 py-4 text-center text-xs text-[var(--color-text-secondary)]">
          No staff members found in your branch.
        </div>
      ) : (
        <>
          <div className="block md:hidden space-y-2.5">
            {team.staff_breakdown.map((staff) => (
              <div
                key={staff.staff_id}
                className="rounded-xl border border-[var(--color-border-soft)] bg-white p-3.5 space-y-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <p className="text-sm font-bold text-[var(--color-text-primary)]">{staff.staff_name}</p>
                    <p className="text-[11px] text-[var(--color-text-secondary)]">
                      {staff.incentive_base && staff.service_incentive_percent > 0
                        ? `Commission: ${staff.service_incentive_percent}%`
                        : 'Commission not configured'}
                    </p>
                  </div>
                  {team.can_inspect_staff && onInspectStaff && (
                    <button
                      type="button"
                      onClick={() => onInspectStaff(staff.staff_id)}
                      className="rounded-lg border border-[var(--color-border-soft)] bg-[var(--color-surface-muted)] px-2.5 py-1 text-xs font-semibold text-[var(--color-brand-gold-dark)]"
                    >
                      Inspect
                    </button>
                  )}
                </div>
                <div className="grid grid-cols-1 min-[360px]:grid-cols-2 gap-2 text-xs">
                  <div className="rounded-lg bg-[var(--color-surface-bg)] p-2">
                    <p className="text-[10px] uppercase font-semibold text-gray-500">
                      Today ({staff.today_services_count} svc)
                    </p>
                    <p className="mt-0.5 font-semibold text-gray-900">
                      Val: {formatCurrency(staff.today_service_value)}
                    </p>
                    <p className="font-bold text-emerald-700">
                      Earn: {formatCurrency(staff.today_earnings)}
                    </p>
                  </div>
                  <div className="rounded-lg bg-[var(--color-surface-bg)] p-2">
                    <p className="text-[10px] uppercase font-semibold text-gray-500">
                      Month ({staff.month_services_count} svc)
                    </p>
                    <p className="mt-0.5 font-semibold text-gray-900">
                      Val: {formatCurrency(staff.month_service_value)}
                    </p>
                    <p className="font-bold text-emerald-700">
                      Earn: {formatCurrency(staff.month_earnings)}
                    </p>
                  </div>
                </div>
              </div>
            ))}
          </div>

          <div className="hidden md:block overflow-hidden rounded-xl border border-[var(--color-border-soft)]">
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-[var(--color-border-soft)] text-sm">
                <thead className="bg-[var(--color-surface-bg)] text-xs font-bold uppercase tracking-wider text-[var(--color-text-secondary)]">
                  <tr>
                    <th className="px-4 py-2.5 text-left">Staff Member</th>
                    <th className="px-4 py-2.5 text-right">Today Svcs</th>
                    <th className="px-4 py-2.5 text-right">Today Value</th>
                    <th className="px-4 py-2.5 text-right">Today Earnings</th>
                    <th className="px-4 py-2.5 text-right">Month Svcs</th>
                    <th className="px-4 py-2.5 text-right">Month Value</th>
                    <th className="px-4 py-2.5 text-right">Month Earnings</th>
                    {team.can_inspect_staff && <th className="px-4 py-2.5 text-right">Action</th>}
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--color-border-soft)] bg-white">
                  {team.staff_breakdown.map((staff) => (
                    <tr key={staff.staff_id} className="hover:bg-[var(--color-surface-bg)]/50">
                      <td className="px-4 py-2.5">
                        <p className="font-semibold text-[var(--color-text-primary)]">{staff.staff_name}</p>
                        <p className="text-[11px] text-[var(--color-text-secondary)]">
                          {staff.incentive_base && staff.service_incentive_percent > 0
                            ? `${staff.service_incentive_percent}% service commission`
                            : '0% commission'}
                        </p>
                      </td>
                      <td className="px-4 py-2.5 text-right tabular-nums">{staff.today_services_count}</td>
                      <td className="px-4 py-2.5 text-right font-medium tabular-nums">
                        {formatCurrency(staff.today_service_value)}
                      </td>
                      <td className="px-4 py-2.5 text-right font-bold tabular-nums text-emerald-700">
                        {formatCurrency(staff.today_earnings)}
                      </td>
                      <td className="px-4 py-2.5 text-right tabular-nums">{staff.month_services_count}</td>
                      <td className="px-4 py-2.5 text-right font-medium tabular-nums">
                        {formatCurrency(staff.month_service_value)}
                      </td>
                      <td className="px-4 py-2.5 text-right font-bold tabular-nums text-emerald-700">
                        {formatCurrency(staff.month_earnings)}
                      </td>
                      {team.can_inspect_staff && (
                        <td className="px-4 py-2.5 text-right">
                          {onInspectStaff && (
                            <button
                              type="button"
                              onClick={() => onInspectStaff(staff.staff_id)}
                              className="inline-flex items-center gap-1 rounded-lg border border-[var(--color-border-soft)] bg-[var(--color-surface-muted)] px-2.5 py-1 text-xs font-semibold text-[var(--color-brand-gold-dark)] transition-colors hover:bg-white"
                            >
                              Inspect
                              <ArrowUpRight className="h-3 w-3" />
                            </button>
                          )}
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  </SectionCard>
);

export const DashboardSkeleton: React.FC = () => (
  <div className="animate-pulse space-y-6 md:space-y-8">
    <div className="h-20 rounded-2xl bg-gray-100" />
    <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,220px),1fr))] gap-4 md:gap-5">
      {Array.from({ length: 4 }).map((_, index) => (
        <div key={index} className="h-[148px] rounded-2xl bg-gray-100" />
      ))}
    </div>
    <div className="h-64 rounded-2xl bg-gray-100" />
    <div className="h-48 rounded-2xl bg-gray-100" />
  </div>
);
