from typing import List, Literal, Optional

from pydantic import BaseModel, Field


DashboardRoleView = Literal["super_admin", "admin", "manager", "staff"]


class DashboardKpi(BaseModel):
    key: str
    label: str
    value: str
    sub: Optional[str] = None
    tone: str = "blue"


class DashboardQuickAction(BaseModel):
    key: str
    label: str
    module: str


class TrendPoint(BaseModel):
    label: str
    value: float


class DashboardAppointmentItem(BaseModel):
    id: str
    time: str
    client_name: str
    service_summary: str
    staff_name: str
    status: str


class PerformanceItem(BaseModel):
    id: str
    name: str
    subtitle: Optional[str] = None
    value: str


class DashboardAlert(BaseModel):
    key: str
    title: str
    message: str
    severity: Literal["info", "warning", "error"] = "warning"


class DashboardOperation(BaseModel):
    key: str
    label: str
    value: str
    sub: Optional[str] = None


class StaffPerformanceMetrics(BaseModel):
    monthly_services: int = 0
    customer_rating: Optional[float] = None
    target_progress_percent: float = 0.0


class AttendanceSnapshot(BaseModel):
    present_count: int = 0
    late_count: int = 0
    absent_count: int = 0
    leave_count: int = 0
    total_staff: int = 0


class StaffAttendanceStatus(BaseModel):
    status: Optional[str] = None
    is_checked_in: bool = False
    is_checked_out: bool = False
    total_hours: float = 0.0


class PaymentMethodTotals(BaseModel):
    cash: float = 0.0
    upi: float = 0.0
    card: float = 0.0
    other: float = 0.0
    total: float = 0.0
    transaction_count: int = 0


class DashboardPaymentSummary(BaseModel):
    today: PaymentMethodTotals = Field(default_factory=PaymentMethodTotals)
    monthly: PaymentMethodTotals = Field(default_factory=PaymentMethodTotals)
    today_date: str
    month_label: str
    currency: str = "INR"
    timezone: str = "Asia/Kolkata"


class DashboardServiceEarningItem(BaseModel):
    id: str
    date: str
    service_name: str
    item_type: str = "SERVICE"
    client_name: Optional[str] = None
    appointment_id: Optional[str] = None
    invoice_id: Optional[str] = None
    invoice_number: Optional[str] = None
    service_value: float = 0.0
    commission_rate_pct: float = 0.0
    commission_earned: float = 0.0
    earning_status: str = "EARNED"


class PersonalEarningsOverview(BaseModel):
    today_services_count: int = 0
    today_service_value: float = 0.0
    today_product_value: float = 0.0
    today_earnings: float = 0.0
    today_service_earnings: float = 0.0
    today_product_earnings: float = 0.0
    month_services_count: int = 0
    month_service_value: float = 0.0
    month_product_value: float = 0.0
    month_earnings: float = 0.0
    month_service_earnings: float = 0.0
    month_product_earnings: float = 0.0
    service_incentive_percent: float = 0.0
    product_incentive_percent: float = 0.0
    incentive_base: bool = False
    timezone: str = "Asia/Kolkata"
    recent_services: List[DashboardServiceEarningItem] = Field(default_factory=list)


class StaffPerformanceSummaryItem(BaseModel):
    staff_id: str
    staff_name: str
    role: str = "employee"
    today_services_count: int = 0
    today_service_value: float = 0.0
    today_earnings: float = 0.0
    month_services_count: int = 0
    month_service_value: float = 0.0
    month_earnings: float = 0.0
    service_incentive_percent: float = 0.0
    incentive_base: bool = False


class TeamPerformanceOverview(BaseModel):
    today_services_count: int = 0
    today_service_value: float = 0.0
    today_staff_earnings: float = 0.0
    month_services_count: int = 0
    month_service_value: float = 0.0
    month_staff_earnings: float = 0.0
    can_inspect_staff: bool = True
    timezone: str = "Asia/Kolkata"
    staff_breakdown: List[StaffPerformanceSummaryItem] = Field(default_factory=list)


class DashboardResponse(BaseModel):
    role_view: DashboardRoleView
    subtitle: str
    kpis: List[DashboardKpi] = Field(default_factory=list)
    quick_actions: List[DashboardQuickAction] = Field(default_factory=list)
    revenue_trend: List[TrendPoint] = Field(default_factory=list)
    appointment_trend: List[TrendPoint] = Field(default_factory=list)
    upcoming_appointments: List[DashboardAppointmentItem] = Field(default_factory=list)
    top_staff: List[PerformanceItem] = Field(default_factory=list)
    top_services: List[PerformanceItem] = Field(default_factory=list)
    top_salons: List[PerformanceItem] = Field(default_factory=list)
    operations: List[DashboardOperation] = Field(default_factory=list)
    alerts: List[DashboardAlert] = Field(default_factory=list)
    attendance_summary: Optional[AttendanceSnapshot] = None
    staff_attendance: Optional[StaffAttendanceStatus] = None
    performance: Optional[StaffPerformanceMetrics] = None
    payment_summary: Optional[DashboardPaymentSummary] = None
    personal_earnings: Optional[PersonalEarningsOverview] = None
    team_performance: Optional[TeamPerformanceOverview] = None
    revenue_date: Optional[str] = None
    revenue_today_date: Optional[str] = None
    revenue_timezone: Optional[str] = None
    can_select_revenue_date: bool = False


class DashboardDateRevenueResponse(BaseModel):
    date: str
    today_date: str
    is_today: bool
    revenue: float = 0.0
    formatted_revenue: str = "0.00"
    label: str
    currency: str = "INR"
    timezone: str = "Asia/Kolkata"
    scope: Literal["all_salons", "salon"] = "salon"
