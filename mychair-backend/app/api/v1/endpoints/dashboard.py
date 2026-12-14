from typing import Dict, Optional

from fastapi import APIRouter, Depends, Query

from app.api.dependencies.feature_lock import require_feature_unlocked
from app.api.dependencies.rbac import get_merged_permissions, require_module
from app.auth.rbac_config import Module
from app.models.user import User
from app.services.dashboard_service import DashboardService
from app.utils.api_response import success_response

router = APIRouter(dependencies=[Depends(require_feature_unlocked("dashboard"))])
dashboard_service = DashboardService()


@router.get("")
async def get_dashboard(
    salon_id: Optional[str] = Query(default=None, alias="salonId"),
    revenue_date: Optional[str] = Query(default=None, alias="revenueDate"),
    current_user: User = Depends(require_module(Module.DASHBOARD)),
    merged_permissions: Dict[str, bool] = Depends(get_merged_permissions),
):
    data = await dashboard_service.get_dashboard(
        current_user,
        salon_id=salon_id,
        merged_permissions=merged_permissions,
        revenue_date=revenue_date,
    )
    return success_response(
        "Dashboard loaded successfully",
        data=data.model_dump(mode="json"),
    )


@router.get("/revenue")
async def get_dashboard_revenue(
    date: Optional[str] = Query(default=None),
    salon_id: Optional[str] = Query(default=None, alias="salonId"),
    current_user: User = Depends(require_module(Module.DASHBOARD)),
    merged_permissions: Dict[str, bool] = Depends(get_merged_permissions),
):
    data = await dashboard_service.get_date_revenue(
        current_user,
        date_str=date,
        salon_id=salon_id,
        merged_permissions=merged_permissions,
    )
    return success_response(
        "Dashboard revenue loaded successfully",
        data=data.model_dump(mode="json"),
    )
