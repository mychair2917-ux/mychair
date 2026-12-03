import React, { useMemo } from 'react';
import ReactECharts from 'echarts-for-react';
import {
  AlertCircle,
  Banknote,
  Bell,
  Calendar as CalendarIcon,
  Clock,
  IndianRupee,
  QrCode,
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
  TrendPoint,
} from '../../redux/slices/dashboard/Types';
import { formatKpiValue } from './dashboardActions';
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
  incentives_earned: TrendingUp,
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
      'rounded-2xl border border-[var(--color-border-soft)] bg-white p-3.5 sm:p-5 shadow-soft md:p-6',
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

export const KpiGrid: React.FC<{
  kpis: DashboardKpi[];
  onKpiClick?: (key: string) => void;
}> = ({ kpis, onKpiClick }) => {
  if (!kpis.length) return null;

  return (
    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-[repeat(auto-fill,minmax(min(100%,220px),1fr))] sm:gap-4 md:gap-5">
      {kpis.map((kpi) => {
        const Icon = KPI_ICONS[kpi.key] || TrendingUp;
        const tone = KPI_TONES[kpi.tone] || KPI_TONES.blue;
        const isClickable = Boolean(onKpiClick && kpi.key === 'pending_leave_requests');
        const Wrapper = isClickable ? 'button' : 'div';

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
              <p className="mt-auto pt-2.5 sm:pt-4 text-xs sm:text-sm font-medium text-[var(--color-text-secondary)] line-clamp-1">
                {kpi.label}
              </p>
              <h3 className="mt-0.5 sm:mt-1 text-lg sm:text-2xl font-bold leading-tight text-[var(--color-text-primary)]">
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
                'flex w-full items-center justify-between rounded-xl border border-gray-100 px-4 py-3',
                isClickable &&
                  'cursor-pointer text-left transition-colors hover:bg-gray-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-brand-gold)]'
              )}
            >
              <div>
                <p className="text-sm font-semibold text-[var(--color-text-primary)]">{op.label}</p>
                {op.sub && <p className="text-xs text-[var(--color-text-secondary)]">{op.sub}</p>}
              </div>
              <span className="text-lg font-bold text-[var(--color-brand-gold-dark)]">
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
    cardLabels: { cash: string; upi: string; total: string }
  ) => {
    const shareText = (part: number, whole: number) => {
      if (whole <= 0) return `0% of ${periodWord}`;
      return `${Math.round((part / whole) * 100)}% of ${periodWord}`;
    };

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
        key: 'total',
        label: cardLabels.total,
        amount: totals.total,
        helper:
          totals.other > 0
            ? `Includes ${formatCurrency(totals.other)} other (${totals.transaction_count} txns)`
            : `${totals.transaction_count} payment${totals.transaction_count === 1 ? '' : 's'}`,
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
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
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
      label: 'Other',
      today: today.other,
      monthly: monthly.other,
      dotClass: 'bg-sky-500',
    },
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
              Actual Cash, UPI & other payment receipts · {formattedToday} & {monthLabel}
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
          total: "Today's Total Collection",
        })}
        {renderGroup('Monthly Payment Summary', monthLabel, monthly, 'this month', {
          cash: 'Monthly Cash Collection',
          upi: 'Monthly UPI Collection',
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
