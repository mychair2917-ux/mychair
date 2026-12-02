from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, Query, status
from typing import List, Optional
from app.api.dependencies.auth import PermissionChecker
from app.api.dependencies.feature_lock import require_feature_unlocked
from app.api.dependencies.rbac import require_module
from app.auth.rbac_config import Module, ROLE_SUPER_ADMIN, normalize_role
from app.core.exceptions import (
    PermissionDeniedException,
    ResourceNotFoundException,
    TenantAccessDeniedException,
)
from app.models.tenant import Tenant
from app.models.user import User
from app.models.inventory import InventoryItem
from app.schemas.inventory import (
    InventoryItemCreate,
    InventoryPurchaseRequest,
    InventoryStockUpdateRequest,
    InventoryUseRequest,
    StockInRequest,
    StockReconciliationRequest,
)
from app.services.inventory import InventoryService
from app.repositories.inventory import InventoryItemRepository
from app.utils.api_response import success_response

router = APIRouter()
inventory_service = InventoryService()
item_repo = InventoryItemRepository()


async def _resolve_salon_scope(current_user: User, salon_id: Optional[str]) -> str:
    normalized_role = normalize_role(current_user.role)
    if normalized_role == ROLE_SUPER_ADMIN:
        cleaned = (salon_id or "").strip()
        if not cleaned:
            raise PermissionDeniedException(detail="salon_id is required for super admin")
        try:
            tenant_oid = PydanticObjectId(cleaned)
        except Exception as exc:
            raise ResourceNotFoundException("Salon not found") from exc
        tenant = await Tenant.find_one(
            Tenant.id == tenant_oid, Tenant.is_deleted == False
        )
        if not tenant:
            raise ResourceNotFoundException("Salon not found")
        return str(tenant.id)

    user_tenant = str(current_user.tenant_id or "").strip()
    if not user_tenant:
        raise PermissionDeniedException(detail="No salon associated with your account")
    if salon_id and salon_id.strip() and salon_id.strip() != user_tenant:
        raise TenantAccessDeniedException(
            detail="You do not have access to this salon's inventory"
        )
    return user_tenant


@router.get("/overview", dependencies=[Depends(require_feature_unlocked("inventory_overview"))])
async def get_inventory_overview(
    salon_id: str = Query(...),
    current_user: User = Depends(require_module(Module.PRODUCTS_INVENTORY)),
):
    resolved_salon_id = await _resolve_salon_scope(current_user, salon_id)
    data = await inventory_service.overview(resolved_salon_id)
    return success_response("Inventory overview retrieved successfully", data=data.model_dump(mode="json"))


@router.get("/stocks", dependencies=[Depends(require_feature_unlocked("inventory_stocks"))])
async def get_inventory_stocks(
    salon_id: str = Query(...),
    search: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    brand: Optional[str] = Query(default=None),
    product_type: Optional[str] = Query(default=None),
    type: Optional[str] = Query(default=None),
    current_user: User = Depends(require_module(Module.PRODUCTS_INVENTORY)),
):
    resolved_salon_id = await _resolve_salon_scope(current_user, salon_id)
    resolved_type = product_type or type
    data = await inventory_service.list_stocks(
        salon_id=resolved_salon_id,
        search=search,
        category=category,
        brand=brand,
        product_type=resolved_type,
    )
    return success_response(
        "Inventory stocks retrieved successfully",
        data=[item.model_dump(mode="json") for item in data],
    )


@router.put("/stocks/{inventory_id}", dependencies=[Depends(require_feature_unlocked("inventory_stocks"))])
async def update_inventory_stock(
    inventory_id: str,
    payload: InventoryStockUpdateRequest,
    salon_id: Optional[str] = Query(default=None),
    current_user: User = Depends(require_module(Module.PRODUCTS_INVENTORY)),
):
    resolved_salon_id = await _resolve_salon_scope(current_user, salon_id)
    item = await inventory_service.update_stock_item(
        actor=current_user,
        salon_id=resolved_salon_id,
        inventory_id=inventory_id,
        payload=payload,
    )
    return success_response(
        "Inventory product updated successfully",
        data=item.model_dump(mode="json"),
    )


@router.post("/purchase", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_feature_unlocked("inventory_purchase"))])
async def create_inventory_purchase(
    payload: InventoryPurchaseRequest,
    salon_id: str = Query(...),
    current_user: User = Depends(require_module(Module.PRODUCTS_INVENTORY)),
):
    resolved_salon_id = await _resolve_salon_scope(current_user, salon_id)
    item = await inventory_service.record_purchase(
        actor=current_user,
        salon_id=resolved_salon_id,
        product_id=payload.product_id,
        custom_product_name=payload.custom_product_name,
        brand_id=payload.brand_id,
        custom_brand_name=payload.custom_brand_name,
        buying_price=payload.buying_price,
        selling_price=payload.selling_price,
        quantity=payload.quantity,
        category=payload.category,
        min_threshold=payload.min_threshold,
        notes=payload.notes,
        product_type=payload.product_type,
        inventory_id=payload.inventory_id,
    )
    return success_response(
        "Inventory purchase recorded successfully",
        data=item.model_dump(mode="json"),
        status_code=201,
    )


@router.post("/use", dependencies=[Depends(require_feature_unlocked("inventory_usage"))])
async def create_inventory_use(
    payload: InventoryUseRequest,
    salon_id: str = Query(...),
    current_user: User = Depends(require_module(Module.PRODUCTS_INVENTORY)),
):
    resolved_salon_id = await _resolve_salon_scope(current_user, salon_id)
    item = await inventory_service.record_use(
        actor=current_user,
        salon_id=resolved_salon_id,
        quantity=payload.quantity,
        inventory_id=payload.inventory_id,
        product_id=payload.product_id,
        brand_id=payload.brand_id,
        tx_type=payload.type,
        reference_id=payload.reference_id,
        notes=payload.notes,
    )
    return success_response(
        "Inventory deduction recorded successfully",
        data=item.model_dump(mode="json"),
    )


@router.get("/reports", dependencies=[Depends(require_feature_unlocked("inventory_reports"))])
async def get_inventory_reports(
    salon_id: str = Query(...),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    brand: Optional[str] = Query(default=None),
    product_type: Optional[str] = Query(default=None),
    type: Optional[str] = Query(default=None),
    current_user: User = Depends(require_module(Module.PRODUCTS_INVENTORY)),
):
    resolved_salon_id = await _resolve_salon_scope(current_user, salon_id)
    resolved_type = product_type or type
    data = await inventory_service.reports(
        salon_id=resolved_salon_id,
        start_date=start_date,
        end_date=end_date,
        category=category,
        brand=brand,
        product_type=resolved_type,
    )
    return success_response("Inventory reports retrieved successfully", data=data.model_dump(mode="json"))

@router.post("/", response_model=InventoryItem, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_feature_unlocked("inventory_stocks"))])
async def create_inventory_item(
    payload: InventoryItemCreate,
    current_user: User = Depends(PermissionChecker("inventory.edit"))
) -> InventoryItem:
    """Catalog Creation API to register a new product."""
    return await item_repo.create(payload)


@router.post("/{id}/restock", response_model=InventoryItem, dependencies=[Depends(require_feature_unlocked("inventory_stocks"))])
async def restock_product(
    id: str,
    salon_id: str,
    payload: StockInRequest,
    current_user: User = Depends(PermissionChecker("inventory.edit"))
) -> InventoryItem:
    """Adds stock inventory shipments and logs transactional ledgers."""
    return await inventory_service.add_stock(
        salon_id=salon_id,
        item_id=id,
        quantity=payload.quantity,
        unit_cost=payload.unit_cost,
        notes=payload.notes
    )


@router.post("/{id}/reconcile", response_model=InventoryItem, dependencies=[Depends(require_feature_unlocked("inventory_stocks"))])
async def reconcile_product(
    id: str,
    salon_id: str,
    payload: StockReconciliationRequest,
    current_user: User = Depends(PermissionChecker("inventory.edit"))
) -> InventoryItem:
    """
    Physical stocktake auditing API.
    Reconciles discrepancy differences and modifies stock audit logs.
    """
    return await inventory_service.reconcile_stock(
        salon_id=salon_id,
        item_id=id,
        physical_count=payload.physical_count,
        notes=payload.notes
    )


@router.get("/low-stock", response_model=List[InventoryItem], dependencies=[Depends(require_feature_unlocked("inventory_stocks"))])
async def get_low_stock_warnings(
    salon_id: str,
    current_user: User = Depends(PermissionChecker("inventory.view"))
) -> List[InventoryItem]:
    """Queries product catalogs showing quantities matching low stock alerts."""
    return await item_repo.get_low_stock_items(salon_id=salon_id)
