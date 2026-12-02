from __future__ import annotations

import re

from beanie import PydanticObjectId

from app.auth.rbac_config import ROLE_SUPER_ADMIN, normalize_role
from app.constants.master_products import MASTER_PRODUCT_NAMES
from app.core import tenant_context
from app.core.exceptions import PermissionDeniedException, ResourceNotFoundException
from app.models.product import Product
from app.models.salon_product import SalonProduct
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.salon_product import (
    MasterProductItem,
    SalonProductCreate,
    SalonProductListItem,
    SalonProductUpdate,
    SalonProductBulkDelete,
)
from app.services.brand import BrandService


class SalonProductService:
    def __init__(self) -> None:
        self.brand_service = BrandService()

    @staticmethod
    def _normalize_name(value: str | None) -> str:
        return (value or "").strip().casefold()

    @staticmethod
    def _combined_name(product_name: str, brand_name: str | None) -> str:
        cleaned_product = (product_name or "").strip() or "-"
        cleaned_brand = (brand_name or "").strip()
        return f"{cleaned_product} ({cleaned_brand})" if cleaned_brand else cleaned_product

    async def seed_master_products(self) -> None:
        existing = await Product.find(
            {"tenant_id": None, "is_deleted": False}
        ).to_list()
        existing_names = {
            self._normalize_name(item.name) for item in existing if getattr(item, "name", None)
        }

        items_to_create = []
        for name in MASTER_PRODUCT_NAMES:
            normalized = self._normalize_name(name)
            if normalized in existing_names:
                continue
            items_to_create.append(
                Product(
                    tenant_id=None,
                    name=name,
                    description=None,
                    price=1,
                    tax_rate=0,
                    is_active=True,
                )
            )
            existing_names.add(normalized)

        if items_to_create:
            await Product.insert_many(items_to_create)

    async def list_master_products(self, actor: User) -> list[MasterProductItem]:
        tenant_id = tenant_context.get_tenant_id()
        if normalize_role(actor.role) != ROLE_SUPER_ADMIN:
            tenant_id = str(actor.tenant_id or "").strip() or tenant_id

        query = {
            "is_deleted": False,
            "is_active": True,
        }
        if tenant_id:
            query["$or"] = [{"tenant_id": None}, {"tenant_id": tenant_id}]
        else:
            query["tenant_id"] = None

        products = await Product.find(query).sort("name").to_list()
        return [
            MasterProductItem(
                id=str(product.id),
                name=product.name,
                status="ACTIVE" if product.is_active else "INACTIVE",
                created_at=product.created_at,
                updated_at=product.updated_at,
            )
            for product in products
        ]

    async def _resolve_actor_salon_scope(
        self, actor: User, salon_id: str | None = None
    ) -> str:
        normalized_role = normalize_role(actor.role)
        if normalized_role == ROLE_SUPER_ADMIN:
            if not salon_id:
                raise PermissionDeniedException(detail="salon_id is required for super admin")
            tenant = await Tenant.find_one(
                Tenant.id == PydanticObjectId(salon_id), Tenant.is_deleted == False
            )
            if not tenant:
                raise ResourceNotFoundException("Salon not found")
            return str(tenant.id)

        resolved_salon_id = salon_id or (actor.tenant_id and str(actor.tenant_id))
        if not resolved_salon_id:
            raise PermissionDeniedException(detail="No salon associated with your account")
        return resolved_salon_id

    async def _get_master_product(self, actor: User, product_id: str) -> Product:
        try:
            object_id = PydanticObjectId(product_id)
        except Exception as exc:
            raise ResourceNotFoundException("Master product not found") from exc

        tenant_id = tenant_context.get_tenant_id()
        if normalize_role(actor.role) != ROLE_SUPER_ADMIN:
            tenant_id = str(actor.tenant_id or "").strip() or tenant_id

        query = {
            "_id": object_id,
            "is_deleted": False,
            "is_active": True,
        }
        if tenant_id:
            query["$or"] = [{"tenant_id": None}, {"tenant_id": tenant_id}]
        else:
            query["tenant_id"] = None

        product = await Product.find_one(query)
        if not product:
            raise ResourceNotFoundException("Master product not found")
        return product

    async def _ensure_no_duplicate(
        self,
        salon_id: str,
        product_id: str | None,
        custom_product_name: str | None,
        brand_id: str | None,
        custom_brand_name: str | None,
        exclude_id: str | None = None,
    ) -> None:
        query: dict = {
            "salon_id": salon_id,
            "is_deleted": False,
            "brand_id": brand_id,
            "custom_brand_name": custom_brand_name,
        }
        if product_id:
            query["product_id"] = product_id
        else:
            query["custom_product_name"] = custom_product_name

        existing = await SalonProduct.find_one(query)
        if existing and str(existing.id) != exclude_id:
            raise PermissionDeniedException(
                detail="This product and brand combination already exists for the selected salon"
            )

    async def _get_or_create_product(
        self,
        actor: User,
        payload: SalonProductCreate | SalonProductUpdate,
        tenant_id: str,
    ) -> tuple[str | None, str]:
        if payload.product_id:
            master_product = await self._get_master_product(actor, payload.product_id)
            payload.custom_product_name = None
            return str(master_product.id), master_product.name

        product_name = (payload.custom_product_name or "").strip()
        name_regex = {"$regex": f"^{re.escape(product_name)}$", "$options": "i"}
        existing_product = await Product.find_one(
            {
                "tenant_id": tenant_id,
                "name": name_regex,
                "is_deleted": False,
                "is_active": True,
            }
        )
        if not existing_product:
            existing_product = await Product.find_one(
                {
                    "tenant_id": None,
                    "name": name_regex,
                    "is_deleted": False,
                    "is_active": True,
                }
            )
        if existing_product:
            return str(existing_product.id), existing_product.name

        created_product = Product(
            tenant_id=tenant_id,
            name=product_name,
            price=max(round(float(payload.price or 0.0), 2), 0.0),
            tax_rate=0.0,
            is_active=True,
            created_by=str(actor.id),
        )
        await created_product.insert()
        return str(created_product.id), created_product.name

    async def create_salon_product(
        self, actor: User, payload: SalonProductCreate, salon_id: str | None = None
    ) -> SalonProductListItem:
        effective_type = (payload.product_type or "SELLING").strip().upper()
        if effective_type == "SERVICE":
            if payload.price is None or payload.price < 0:
                from fastapi import HTTPException
                raise HTTPException(status_code=422, detail="Selling price cannot be negative")
        elif payload.price is None or payload.price <= 0:
            from fastapi import HTTPException
            raise HTTPException(status_code=422, detail="Selling price must be strictly greater than ₹0")
        resolved_salon_id = await self._resolve_actor_salon_scope(actor, salon_id)
        resolved_product_id, product_name = await self._get_or_create_product(
            actor, payload, resolved_salon_id
        )
        resolved_brand_id, brand_name = await self.brand_service.resolve_brand(
            actor,
            payload.brand_id,
            payload.custom_brand_name,
            resolved_salon_id,
        )

        await self._ensure_no_duplicate(
            resolved_salon_id,
            resolved_product_id,
            payload.custom_product_name,
            resolved_brand_id,
            brand_name if not resolved_brand_id else None,
        )

        item = SalonProduct(
            salon_id=resolved_salon_id,
            product_id=resolved_product_id,
            brand_id=resolved_brand_id,
            custom_product_name=payload.custom_product_name,
            custom_brand_name=brand_name if not resolved_brand_id else None,
            price=round(float(payload.price), 2),
            status="ACTIVE",
            product_type=effective_type or "SELLING",
            created_by=str(actor.id),
        )
        await item.insert()
        return SalonProductListItem(
            id=str(item.id),
            salon_id=item.salon_id,
            product_id=item.product_id,
            brand_id=item.brand_id,
            custom_product_name=item.custom_product_name,
            custom_brand_name=item.custom_brand_name,
            product_name=self._combined_name(product_name, brand_name),
            base_product_name=product_name,
            brand_name=brand_name,
            price=item.price,
            status=item.status,
            product_type=item.product_type,
            created_by=item.created_by,
            created_at=item.created_at,
            updated_at=item.updated_at,
        )

    async def list_salon_products(
        self, actor: User, salon_id: str | None = None, product_type: str | None = None
    ) -> list[SalonProductListItem]:
        resolved_salon_id = await self._resolve_actor_salon_scope(actor, salon_id)
        query: dict = {
            "salon_id": resolved_salon_id,
            "is_deleted": False,
        }
        if product_type:
            query["product_type"] = product_type.strip().upper()

        items = await SalonProduct.find(query).sort("-created_at").to_list()

        master_product_ids = [
            PydanticObjectId(item.product_id) for item in items if item.product_id
        ]
        master_product_map: dict[str, Product] = {}
        if master_product_ids:
            master_products = await Product.find(
                {"_id": {"$in": master_product_ids}, "is_deleted": False}
            ).to_list()
            master_product_map = {str(product.id): product for product in master_products}

        brand_ids = [
            PydanticObjectId(item.brand_id) for item in items if item.brand_id
        ]
        brand_map: dict[str, str] = {}
        if brand_ids:
            from app.models.brand import Brand

            brands = await Brand.find(
                {"_id": {"$in": brand_ids}, "is_deleted": False}
            ).to_list()
            brand_map = {str(brand.id): brand.name for brand in brands}

        result: list[SalonProductListItem] = []
        for item in items:
            base_product_name = (
                master_product_map.get(item.product_id).name
                if item.product_id and master_product_map.get(item.product_id)
                else item.custom_product_name
            ) or "-"
            brand_name = (
                brand_map.get(item.brand_id)
                if item.brand_id and brand_map.get(item.brand_id)
                else item.custom_brand_name
            )
            result.append(
                SalonProductListItem(
                    id=str(item.id),
                    salon_id=item.salon_id,
                    product_id=item.product_id,
                    brand_id=item.brand_id,
                    custom_product_name=item.custom_product_name,
                    custom_brand_name=item.custom_brand_name,
                    product_name=self._combined_name(base_product_name, brand_name),
                    base_product_name=base_product_name,
                    brand_name=brand_name,
                    price=item.price,
                    status=item.status,
                    product_type=getattr(item, "product_type", "SELLING"),
                    created_by=item.created_by,
                    created_at=item.created_at,
                    updated_at=item.updated_at,
                )
            )
        return result

    async def update_salon_product(
        self,
        actor: User,
        salon_product_id: str,
        payload: SalonProductUpdate,
        salon_id: str | None = None,
    ) -> SalonProductListItem:
        resolved_salon_id = await self._resolve_actor_salon_scope(actor, salon_id)
        item = await SalonProduct.find_one(
            SalonProduct.id == PydanticObjectId(salon_product_id),
            SalonProduct.salon_id == resolved_salon_id,
            SalonProduct.is_deleted == False,
        )
        if not item:
            raise ResourceNotFoundException("Salon product not found")

        effective_type = (
            payload.product_type or getattr(item, "product_type", "SELLING") or "SELLING"
        ).strip().upper()
        if effective_type == "SERVICE":
            if payload.price is None or payload.price < 0:
                from fastapi import HTTPException
                raise HTTPException(status_code=422, detail="Selling price cannot be negative")
        elif payload.price is None or payload.price <= 0:
            from fastapi import HTTPException
            raise HTTPException(status_code=422, detail="Selling price must be strictly greater than ₹0")

        old_product_id = item.product_id
        old_brand_id = item.brand_id

        resolved_product_id, product_name = await self._get_or_create_product(
            actor, payload, resolved_salon_id
        )
        resolved_brand_id, brand_name = await self.brand_service.resolve_brand(
            actor,
            payload.brand_id,
            payload.custom_brand_name,
            resolved_salon_id,
        )

        await self._ensure_no_duplicate(
            resolved_salon_id,
            resolved_product_id,
            payload.custom_product_name,
            resolved_brand_id,
            brand_name if not resolved_brand_id else None,
            exclude_id=str(item.id),
        )

        rounded_selling_price = round(float(payload.price), 2)
        item.product_id = resolved_product_id
        item.brand_id = resolved_brand_id
        item.custom_product_name = payload.custom_product_name
        item.custom_brand_name = brand_name if not resolved_brand_id else None
        item.price = rounded_selling_price
        item.status = payload.status
        item.product_type = effective_type
        item.updated_by = str(actor.id)
        await item.save()

        # Sync to ProductInventory snapshot without overwriting buying_price
        from app.models.inventory import InventoryTransaction, ProductInventory

        if (old_product_id, old_brand_id) != (resolved_product_id, resolved_brand_id):
            await InventoryTransaction.find(
                {
                    "salon_id": resolved_salon_id,
                    "product_id": old_product_id,
                    "brand_id": old_brand_id,
                    "is_deleted": False,
                }
            ).update(
                {
                    "$set": {
                        "product_id": resolved_product_id,
                        "brand_id": resolved_brand_id,
                    }
                }
            )

        # Check if new inventory key already exists
        existing_new_inventory = await ProductInventory.find_one({
            "salon_id": resolved_salon_id,
            "product_id": resolved_product_id,
            "brand_id": resolved_brand_id,
            "is_deleted": False,
        })

        old_inventory = await ProductInventory.find_one({
            "salon_id": resolved_salon_id,
            "product_id": old_product_id,
            "brand_id": old_brand_id,
            "is_deleted": False,
        })

        if old_inventory:
            if existing_new_inventory and existing_new_inventory.id != old_inventory.id:
                # Merge old inventory into the existing new inventory
                existing_new_inventory.stock_quantity += old_inventory.stock_quantity
                existing_new_inventory.product_name_snapshot = product_name
                existing_new_inventory.brand_name_snapshot = brand_name
                existing_new_inventory.selling_price = rounded_selling_price
                existing_new_inventory.product_type = item.product_type
                existing_new_inventory.total_value = round(
                    existing_new_inventory.stock_quantity * existing_new_inventory.buying_price,
                    2,
                )
                await existing_new_inventory.save()

                # Soft delete the old inventory
                old_inventory.is_deleted = True
                await old_inventory.save()
            else:
                # Update old inventory with new key and snapshots while preserving buying_price
                old_inventory.product_id = resolved_product_id
                old_inventory.brand_id = resolved_brand_id
                old_inventory.product_name_snapshot = product_name
                old_inventory.brand_name_snapshot = brand_name
                old_inventory.selling_price = rounded_selling_price
                old_inventory.product_type = item.product_type
                old_inventory.total_value = round(
                    old_inventory.stock_quantity * old_inventory.buying_price,
                    2,
                )
                await old_inventory.save()

        return SalonProductListItem(
            id=str(item.id),
            salon_id=item.salon_id,
            product_id=item.product_id,
            brand_id=item.brand_id,
            custom_product_name=item.custom_product_name,
            custom_brand_name=item.custom_brand_name,
            product_name=self._combined_name(product_name, brand_name),
            base_product_name=product_name,
            brand_name=brand_name,
            price=item.price,
            status=item.status,
            product_type=item.product_type,
            created_by=item.created_by,
            created_at=item.created_at,
            updated_at=item.updated_at,
        )

    async def delete_salon_product(
        self, actor: User, salon_product_id: str, salon_id: str | None = None
    ) -> None:
        resolved_salon_id = await self._resolve_actor_salon_scope(actor, salon_id)
        item = await SalonProduct.find_one(
            SalonProduct.id == PydanticObjectId(salon_product_id),
            SalonProduct.salon_id == resolved_salon_id,
            SalonProduct.is_deleted == False,
        )
        if not item:
            raise ResourceNotFoundException("Salon product not found")
        item.is_deleted = True
        item.updated_by = str(actor.id)
        await item.save()

        # Soft delete the corresponding ProductInventory as well
        from app.models.inventory import ProductInventory
        inventory = await ProductInventory.find_one({
            "salon_id": resolved_salon_id,
            "product_id": item.product_id,
            "brand_id": item.brand_id,
            "is_deleted": False,
        })
        if inventory:
            inventory.is_deleted = True
            await inventory.save()

    async def bulk_delete_salon_products(
        self, actor: User, payload: SalonProductBulkDelete, salon_id: str | None = None
    ) -> None:
        resolved_salon_id = await self._resolve_actor_salon_scope(actor, salon_id)
        
        try:
            object_ids = [PydanticObjectId(id_) for id_ in payload.ids]
        except Exception:
            return

        items = await SalonProduct.find(
            {"_id": {"$in": object_ids}},
            SalonProduct.salon_id == resolved_salon_id,
            SalonProduct.is_deleted == False,
        ).to_list()

        from app.models.inventory import ProductInventory

        for item in items:
            item.is_deleted = True
            item.updated_by = str(actor.id)
            await item.save()

            inventory = await ProductInventory.find_one({
                "salon_id": resolved_salon_id,
                "product_id": item.product_id,
                "brand_id": item.brand_id,
                "is_deleted": False,
            })
            if inventory:
                inventory.is_deleted = True
                await inventory.save()
