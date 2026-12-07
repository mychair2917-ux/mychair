from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.feature_lock import require_feature_unlocked
from app.auth.rbac_config import ROLE_SALON_OWNER, normalize_role
from app.models.user import User
from app.services.my_earnings import MyEarningsService
from app.services.salon_earnings import SalonEarningsService
from app.services.tip import tip_service
from app.utils.api_response import success_response

router = APIRouter(dependencies=[Depends(require_feature_unlocked("my_earnings"))])
my_earnings_service = MyEarningsService()
salon_earnings_service = SalonEarningsService()


def _require_salon_owner(current_user: User) -> User:
    if normalize_role(current_user.role) != ROLE_SALON_OWNER:
        raise HTTPException(
            status_code=403,
            detail="Salon earnings overview is available to salon owners only",
        )
    return current_user


async def _resolve_target_user(current_user: User, employee_id: Optional[str]) -> User:
    if not employee_id or str(employee_id) == str(current_user.id):
        return current_user
    from app.models.user import User as UserModel
    from beanie import PydanticObjectId
    from app.auth.module_permission_registry import (
        can_access_permission,
        default_permissions_for_role,
    )
    from app.auth.rbac_config import (
        Module,
        ROLE_SUPER_ADMIN,
        ROLE_SALON_OWNER,
        ROLE_SALON_ADMIN,
        ROLE_SALON_MANAGER,
        employee_list_roles_visible,
        normalize_role,
    )
    from app.services.permission_service import PermissionService

    try:
        target_user = await UserModel.find_one(
            {"_id": PydanticObjectId(employee_id), "is_deleted": False}
        )
    except Exception:
        target_user = None
    if not target_user:
        raise HTTPException(status_code=404, detail="Employee not found")

    actor_role = normalize_role(current_user.role)
    target_role = normalize_role(target_user.role)
    is_authorized = False
    if actor_role == ROLE_SUPER_ADMIN:
        is_authorized = True
    elif actor_role == ROLE_SALON_OWNER:
        if target_user.tenant_id == current_user.tenant_id:
            is_authorized = True
    elif actor_role == ROLE_SALON_ADMIN:
        if (
            target_user.tenant_id == current_user.tenant_id
            and target_role != ROLE_SALON_OWNER
        ):
            is_authorized = True
    elif actor_role == ROLE_SALON_MANAGER:
        visible_roles = employee_list_roles_visible(ROLE_SALON_MANAGER)
        same_tenant = target_user.tenant_id == current_user.tenant_id
        actor_branch = str(getattr(current_user, "branch_id", None) or "").strip()
        target_branch = str(getattr(target_user, "branch_id", None) or "").strip()
        same_branch = not (actor_branch and target_branch and actor_branch != target_branch)
        try:
            merged = await PermissionService().get_merged_permissions(current_user)
        except Exception:
            merged = default_permissions_for_role(actor_role)
        has_emp_perm = can_access_permission(actor_role, Module.EMPLOYEES.value, merged)
        if same_tenant and same_branch and target_role in visible_roles and has_emp_perm:
            is_authorized = True

    if not is_authorized:
        raise HTTPException(status_code=403, detail="Not authorized to view this employee's earnings")
    return target_user


@router.get("/summary")
async def get_my_earnings_summary(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=3000),
    period: Optional[str] = Query(default="monthly"),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    employee_id: Optional[str] = Query(default=None, alias="employeeId"),
    current_user: User = Depends(get_current_user),
):
    target_user = await _resolve_target_user(current_user, employee_id)
    data = await my_earnings_service.get_summary(
        target_user,
        month=month,
        year=year,
        period=period,
        start_date=start_date,
        end_date=end_date,
    )
    return success_response("My earnings summary fetched successfully", data=data.model_dump(mode="json"))


@router.get("/daily")
async def list_my_daily_earnings(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=3000),
    period: Optional[str] = Query(default="monthly"),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    employee_id: Optional[str] = Query(default=None, alias="employeeId"),
    current_user: User = Depends(get_current_user),
):
    target_user = await _resolve_target_user(current_user, employee_id)
    rows = await my_earnings_service.list_daily_earnings(
        target_user,
        month=month,
        year=year,
        period=period,
        start_date=start_date,
        end_date=end_date,
    )
    return success_response(
        "My daily earnings fetched successfully",
        data=[row.model_dump(mode="json") for row in rows],
    )


@router.get("/wallet")
async def get_my_wallet(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=3000),
    period: Optional[str] = Query(default="monthly"),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    employee_id: Optional[str] = Query(default=None, alias="employeeId"),
    current_user: User = Depends(get_current_user),
):
    target_user = await _resolve_target_user(current_user, employee_id)
    data = await my_earnings_service.get_wallet(
        target_user,
        month=month,
        year=year,
        period=period,
        start_date=start_date,
        end_date=end_date,
    )
    return success_response("My incentive wallet fetched successfully", data=data.model_dump(mode="json"))


@router.get("/salary-history")
async def list_my_salary_history(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=12, ge=1, le=100),
    employee_id: Optional[str] = Query(default=None, alias="employeeId"),
    current_user: User = Depends(get_current_user),
):
    target_user = await _resolve_target_user(current_user, employee_id)
    data = await my_earnings_service.list_salary_history(target_user, page=page, limit=limit)
    return success_response("My salary history fetched successfully", data=data.model_dump(mode="json"))


@router.get("/salary-history/{payroll_id}/slip")
async def get_my_salary_slip(
    payroll_id: str,
    employee_id: Optional[str] = Query(default=None, alias="employeeId"),
    current_user: User = Depends(get_current_user),
):
    target_user = await _resolve_target_user(current_user, employee_id)
    try:
        data = await my_earnings_service.get_salary_slip(target_user, payroll_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return success_response("My salary slip fetched successfully", data=data)


@router.get("/breakdown")
async def get_my_incentive_breakdown(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=3000),
    period: Optional[str] = Query(default="monthly"),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    employee_id: Optional[str] = Query(default=None, alias="employeeId"),
    current_user: User = Depends(get_current_user),
):
    target_user = await _resolve_target_user(current_user, employee_id)
    data = await my_earnings_service.get_incentive_breakdown(
        target_user,
        month=month,
        year=year,
        period=period,
        start_date=start_date,
        end_date=end_date,
    )
    return success_response(
        "My incentive breakdown fetched successfully", data=data.model_dump(mode="json")
    )


@router.get("/activity")
async def list_my_recent_activity(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=3000),
    period: Optional[str] = Query(default="monthly"),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    limit: int = Query(default=12, ge=1, le=50),
    employee_id: Optional[str] = Query(default=None, alias="employeeId"),
    current_user: User = Depends(get_current_user),
):
    target_user = await _resolve_target_user(current_user, employee_id)
    rows = await my_earnings_service.list_recent_activity(
        target_user,
        month=month,
        year=year,
        period=period,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
    )
    return success_response(
        "My recent earnings activity fetched successfully",
        data=[row.model_dump(mode="json") for row in rows],
    )


@router.get("/transactions")
async def list_my_earnings_transactions(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=3000),
    period: Optional[str] = Query(default="monthly"),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    item_type: Optional[str] = Query(default=None, alias="itemType"),
    earning_status: Optional[str] = Query(default=None, alias="earningStatus"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    employee_id: Optional[str] = Query(default=None, alias="employeeId"),
    current_user: User = Depends(get_current_user),
):
    target_user = await _resolve_target_user(current_user, employee_id)
    data = await my_earnings_service.list_transactions(
        target_user,
        month=month,
        year=year,
        period=period,
        start_date=start_date,
        end_date=end_date,
        item_type=item_type,
        earning_status=earning_status,
        page=page,
        limit=limit,
    )
    return success_response(
        "My earnings transactions fetched successfully",
        data=data.model_dump(mode="json"),
    )


@router.get("/salon/report")
async def get_salon_earnings_report(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=3000),
    period: Optional[str] = Query(default="monthly"),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    staff_id: Optional[str] = Query(default=None, alias="staffId"),
    service_id: Optional[str] = Query(default=None, alias="serviceId"),
    product_id: Optional[str] = Query(default=None, alias="productId"),
    payment_method: Optional[str] = Query(default=None, alias="paymentMethod"),
    revenue_type: Optional[str] = Query(default=None, alias="revenueType"),
    current_user: User = Depends(get_current_user),
):
    owner = _require_salon_owner(current_user)
    data = await salon_earnings_service.get_report(
        owner,
        month=month,
        year=year,
        period=period,
        start_date=start_date,
        end_date=end_date,
        staff_id=staff_id,
        service_id=service_id,
        product_id=product_id,
        payment_method=payment_method,
        revenue_type=revenue_type,
    )
    return success_response(
        "Salon earnings report fetched successfully",
        data=data.model_dump(mode="json"),
    )


@router.get("/salon/transactions")
async def list_salon_earnings_transactions(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=3000),
    period: Optional[str] = Query(default="monthly"),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    staff_id: Optional[str] = Query(default=None, alias="staffId"),
    service_id: Optional[str] = Query(default=None, alias="serviceId"),
    product_id: Optional[str] = Query(default=None, alias="productId"),
    payment_method: Optional[str] = Query(default=None, alias="paymentMethod"),
    revenue_type: Optional[str] = Query(default=None, alias="revenueType"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
):
    owner = _require_salon_owner(current_user)
    data = await salon_earnings_service.list_transactions(
        owner,
        month=month,
        year=year,
        period=period,
        start_date=start_date,
        end_date=end_date,
        staff_id=staff_id,
        service_id=service_id,
        product_id=product_id,
        payment_method=payment_method,
        revenue_type=revenue_type,
        page=page,
        limit=limit,
    )
    return success_response(
        "Salon earnings transactions fetched successfully",
        data=data.model_dump(mode="json"),
    )


@router.get("/tips")
async def get_my_tips_report(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=3000),
    period: Optional[str] = Query(default="monthly"),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    employee_id: Optional[str] = Query(default=None, alias="employeeId"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
):
    """Staff-level personal tip summary, ledger, payout history, and adjustments."""
    target_user = await _resolve_target_user(current_user, employee_id)
    tenant_id = my_earnings_service._resolve_tenant_id(target_user)
    salon_id = str(getattr(target_user, "branch_id", None) or "").strip() or tenant_id
    staff_id = str(target_user.id)

    summary = await tip_service.get_summary(
        tenant_id=tenant_id,
        salon_id=salon_id,
        staff_id=staff_id,
        period=period,
        start_date=start_date,
        end_date=end_date,
        month=month,
        year=year,
    )
    ledger = await tip_service.list_ledger(
        tenant_id=tenant_id,
        salon_id=salon_id,
        staff_id=staff_id,
        period=period,
        start_date=start_date,
        end_date=end_date,
        month=month,
        year=year,
        page=page,
        limit=limit,
    )
    payouts = await tip_service.list_payouts(
        tenant_id=tenant_id,
        salon_id=salon_id,
        staff_id=staff_id,
        period=period,
        start_date=start_date,
        end_date=end_date,
        month=month,
        year=year,
        page=1,
        limit=50,
    )
    adjustments = await tip_service.list_adjustments(
        tenant_id=tenant_id,
        salon_id=salon_id,
        staff_id=staff_id,
        page=1,
        limit=50,
    )
    return success_response(
        "My tips report fetched successfully",
        data={
            "summary": summary,
            "ledger": ledger,
            "payouts": payouts,
            "adjustments": adjustments,
        },
    )
