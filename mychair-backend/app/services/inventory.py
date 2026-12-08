from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional

from beanie import PydanticObjectId
from fastapi import HTTPException

from app.db.connection import optional_mongo_transaction
from app.models.inventory import InventoryItem, InventoryTransaction, ProductInventory
from app.models.salon_product import SalonProduct
from app.repositories.inventory import InventoryItemRepository, InventoryTransactionRepository
from app.core.exceptions import (
    BookingConflictException,
    InsufficientStockException,
    ResourceNotFoundException,
)
from app.core import tenant_context
from app.models.user import User
from app.schemas.inventory import (
    InventoryOverview,
    InventoryReports,
    InventoryStockItem,
    InventoryStockUpdateRequest,
    InventoryTransactionItem,
)
from app.schemas.salon_product import SalonProductCreate
from app.services.brand import BrandService
from app.services.notifications import notification_service
from app.services.salon_product import SalonProductService

class InventoryService:
    def __init__(self) -> None:
        self.item_repo = InventoryItemRepository()
        self.tx_repo = InventoryTransactionRepository()
        self.brand_service = BrandService()
        self.salon_product_service = SalonProductService()

    @staticmethod
    def _round_money(value: float | int | None) -> float:
        if value is None:
            return 0.0
        return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    @staticmethod
    def _norm_brand_id(brand_id: str | None) -> str | None:
        cleaned = (brand_id or "").strip()
        return cleaned or None

    @staticmethod
    def _effective_tenant_id(salon_id: str, actor: User | None = None) -> str:
        ctx_tenant = tenant_context.get_tenant_id()
        if ctx_tenant and ctx_tenant != "system":
            return ctx_tenant
        if actor and getattr(actor, "tenant_id", None):
            return str(actor.tenant_id)
        return salon_id

    @staticmethod
    def _session_kwargs(session: Any) -> dict[str, Any]:
        return {"session": session} if session is not None else {}

    @staticmethod
    def _display_name(product_name: str, brand_name: str | None) -> str:
        return f"{product_name} ({brand_name})" if brand_name else product_name

    @staticmethod
    def _stock_status(stock: int, threshold: int) -> str:
        if stock <= 0:
            return "CRITICAL"
        if threshold > 0 and stock <= max(1, int(threshold * 0.2)):
            return "CRITICAL"
        if stock <= threshold:
            return "LOW"
        return "OK"

    def _inventory_to_item(
        self,
        item: ProductInventory,
        selling_price: float | None = None,
    ) -> InventoryStockItem:
        resolved_selling = (
            self._round_money(selling_price)
            if selling_price is not None
            else self._round_money(getattr(item, "selling_price", None))
        )
        return InventoryStockItem(
            id=str(item.id),
            salon_id=item.salon_id,
            product_id=item.product_id,
            brand_id=self._norm_brand_id(item.brand_id),
            product_name=item.product_name_snapshot,
            brand_name=item.brand_name_snapshot,
            display_name=self._display_name(
                item.product_name_snapshot,
                item.brand_name_snapshot,
            ),
            category=item.category,
            product_type=(getattr(item, "product_type", "SELLING") or "SELLING").strip().upper(),
            stock_quantity=item.stock_quantity,
            min_threshold=item.min_threshold,
            buying_price=self._round_money(item.buying_price),
            selling_price=resolved_selling,
            total_value=self._round_money(item.total_value),
            status=self._stock_status(item.stock_quantity, item.min_threshold),
            last_updated=item.updated_at,
        )

    def _transaction_to_item(
        self,
        tx: InventoryTransaction,
        product_name: str | None = None,
        brand_name: str | None = None,
    ) -> InventoryTransactionItem:
        tx_type = tx.type or tx.transaction_type or "ADJUSTMENT"
        quantity = tx.quantity
        if quantity is None:
            quantity = abs(tx.quantity_change or 0)
        return InventoryTransactionItem(
            id=str(tx.id),
            salon_id=tx.salon_id,
            product_id=tx.product_id,
            brand_id=tx.brand_id,
            type=tx_type,
            quantity=quantity,
            reference_id=tx.reference_id,
            price=tx.price if tx.price is not None else tx.unit_cost,
            notes=tx.notes,
            created_at=tx.created_at,
            stock_before=tx.stock_before,
            stock_after=tx.stock_after,
            sold_while_out_of_stock=tx.sold_while_out_of_stock,
            product_name=product_name,
            brand_name=brand_name,
        )

    async def _ensure_salon_products_inventory(self, salon_id: str, session: Any = None) -> None:
        """
        Ensures that every active, non-deleted SalonProduct for the given salon
        has a corresponding ProductInventory record with 0 stock if none exists,
        and keeps product_type / selling_price snapshot aligned without touching buying_price.
        """
        from app.models.salon_product import SalonProduct
        from app.models.product import Product
        from app.models.brand import Brand

        sk = self._session_kwargs(session)
        salon_products = await SalonProduct.find(
            {"salon_id": salon_id, "is_deleted": False, "status": "ACTIVE"},
            **sk,
        ).to_list()

        if not salon_products:
            return

        # Get all master products in one query
        product_ids = []
        for sp in salon_products:
            if sp.product_id:
                try:
                    product_ids.append(PydanticObjectId(sp.product_id))
                except Exception:
                    continue
        products = (
            await Product.find({"_id": {"$in": product_ids}, "is_deleted": False}, **sk).to_list()
            if product_ids
            else []
        )
        product_map = {str(p.id): p.name for p in products}

        # Get all brands in one query
        brand_ids = []
        for sp in salon_products:
            if sp.brand_id:
                try:
                    brand_ids.append(PydanticObjectId(sp.brand_id))
                except Exception:
                    continue
        brands = (
            await Brand.find({"_id": {"$in": brand_ids}, "is_deleted": False}, **sk).to_list()
            if brand_ids
            else []
        )
        brand_map = {str(b.id): b.name for b in brands}

        sp_by_key: dict[tuple[str | None, str | None], SalonProduct] = {}
        for sp in salon_products:
            key = (sp.product_id, self._norm_brand_id(sp.brand_id))
            if key not in sp_by_key:
                sp_by_key[key] = sp

        # Load existing inventories
        existing_inventories = await ProductInventory.find(
            {"salon_id": salon_id, "is_deleted": False},
            **sk,
        ).sort("-updated_at").to_list()

        existing_keys: set[tuple[str | None, str | None]] = set()
        duplicates_to_delete = []
        for inv in existing_inventories:
            norm_brand = self._norm_brand_id(inv.brand_id)
            key = (inv.product_id, norm_brand)
            if key in existing_keys:
                duplicates_to_delete.append(inv)
                continue
            existing_keys.add(key)

            sp = sp_by_key.get(key)
            if sp:
                sp_type = (getattr(sp, "product_type", None) or "SELLING").strip().upper()
                sp_price = self._round_money(sp.price)
                needs_save = False
                if (getattr(inv, "product_type", None) or "SELLING").strip().upper() != sp_type:
                    inv.product_type = sp_type
                    needs_save = True
                if getattr(inv, "selling_price", None) != sp_price:
                    inv.selling_price = sp_price
                    needs_save = True
                if inv.brand_id != norm_brand:
                    inv.brand_id = norm_brand
                    needs_save = True
                if needs_save:
                    await inv.save(**sk)

        for dup in duplicates_to_delete:
            dup.is_deleted = True
            await dup.save(**sk)

        to_create = []
        seen_keys: set[tuple[str | None, str | None]] = set()
        effective_tenant = self._effective_tenant_id(salon_id)
        for sp in salon_products:
            norm_brand = self._norm_brand_id(sp.brand_id)
            key = (sp.product_id, norm_brand)
            if key not in existing_keys and key not in seen_keys:
                seen_keys.add(key)
                product_name = (
                    product_map.get(sp.product_id)
                    or sp.custom_product_name
                    or "Unknown Product"
                )
                brand_name = brand_map.get(norm_brand) or sp.custom_brand_name or None
                sp_type = (getattr(sp, "product_type", None) or "SELLING").strip().upper()
                sp_tenant = (
                    sp.tenant_id
                    if (getattr(sp, "tenant_id", None) and sp.tenant_id != "system")
                    else effective_tenant
                )

                to_create.append(
                    ProductInventory(
                        salon_id=salon_id,
                        product_id=sp.product_id,
                        brand_id=norm_brand,
                        product_name_snapshot=product_name,
                        brand_name_snapshot=brand_name,
                        category="General",
                        product_type=sp_type,
                        stock_quantity=0,
                        min_threshold=5,
                        buying_price=0.0,
                        selling_price=self._round_money(sp.price),
                        total_value=0.0,
                        tenant_id=sp_tenant,
                    )
                )

        for new_inv in to_create:
            await new_inv.insert(**sk)

    async def _resolve_product_for_inventory(
        self,
        actor: User,
        salon_id: str,
        product_id: str | None,
        custom_product_name: str | None,
        price: float,
        product_type: str = "SELLING",
    ) -> tuple[str, str]:
        resolved_type = (product_type or "SELLING").strip().upper()
        catalog_price = self._round_money(price)
        if resolved_type != "SERVICE" and catalog_price <= 0:
            catalog_price = 1.0
        payload = SalonProductCreate(
            product_id=product_id,
            custom_product_name=custom_product_name,
            price=catalog_price,
            product_type=resolved_type,
        )
        return await self.salon_product_service._get_or_create_product(actor, payload, salon_id)

    async def _sync_product_inventory(
        self,
        inventory: ProductInventory,
        session: Any = None,
        deferred_alerts: list[dict[str, Any]] | None = None,
    ) -> ProductInventory:
        stock = await self.calculate_product_stock(
            inventory.salon_id,
            inventory.product_id,
            self._norm_brand_id(inventory.brand_id),
            session=session,
        )
        inventory.stock_quantity = stock
        inventory.buying_price = self._round_money(inventory.buying_price)
        inventory.total_value = self._round_money(inventory.stock_quantity * inventory.buying_price)
        await inventory.save(**self._session_kwargs(session))
        await self._create_stock_alert_if_needed(
            inventory,
            session=session,
            deferred_alerts=deferred_alerts,
        )
        return inventory

    @staticmethod
    async def dispatch_deferred_alerts(deferred_alerts: list[dict[str, Any]]) -> None:
        import logging
        for alert_payload in deferred_alerts or []:
            try:
                await notification_service.create_business_alert(**alert_payload)
            except Exception as exc:
                logging.getLogger("inventory").warning(
                    "Post-commit inventory alert dispatch failed (financial data remains committed): %s",
                    exc,
                )

    async def _create_stock_alert_if_needed(
        self,
        inventory: ProductInventory,
        session: Any = None,
        deferred_alerts: list[dict[str, Any]] | None = None,
    ) -> None:
        status = self._stock_status(inventory.stock_quantity, inventory.min_threshold)
        if status not in {"LOW", "CRITICAL"}:
            return
        display_name = self._display_name(
            inventory.product_name_snapshot,
            inventory.brand_name_snapshot,
        )
        alert_type = "OUT_OF_STOCK" if inventory.stock_quantity <= 0 else "LOW_STOCK"
        alert_payload = {
            "tenant_id": inventory.tenant_id or tenant_context.get_tenant_id(),
            "salon_id": inventory.salon_id,
            "alert_type": alert_type,
            "category": "INVENTORY",
            "title": "Out of stock" if alert_type == "OUT_OF_STOCK" else "Low stock",
            "message": f"{display_name} has {inventory.stock_quantity} unit(s) remaining.",
            "priority": "HIGH" if alert_type == "OUT_OF_STOCK" else "NORMAL",
            "source_id": str(inventory.id),
            "metadata": {
                "product_id": inventory.product_id,
                "brand_id": inventory.brand_id,
                "stock_quantity": inventory.stock_quantity,
                "min_threshold": inventory.min_threshold,
            },
        }
        if deferred_alerts is not None:
            deferred_alerts.append(alert_payload)
            return
        if session is not None:
            alert_payload["session"] = session
            alert_payload["broadcast"] = False
        await notification_service.create_business_alert(**alert_payload)

    async def _create_sold_out_of_stock_alert(
        self,
        tx: InventoryTransaction,
        display_name: str,
        actor_id: str | None = None,
        session: Any = None,
        deferred_alerts: list[dict[str, Any]] | None = None,
    ) -> None:
        alert_payload = {
            "tenant_id": tx.tenant_id or tenant_context.get_tenant_id(),
            "salon_id": tx.salon_id,
            "alert_type": "SOLD_OUT_OF_STOCK",
            "category": "INVENTORY",
            "title": "Product Sold While Out of Stock",
            "message": f"{display_name} was sold while out of stock (Stock before: {tx.stock_before}, stock after: {tx.stock_after}). Reference: {tx.reference_id or 'None'}.",
            "priority": "HIGH",
            "source_id": str(tx.id),
            "metadata": {
                "product_id": tx.product_id,
                "brand_id": tx.brand_id,
                "stock_before": tx.stock_before,
                "stock_after": tx.stock_after,
                "reference_id": tx.reference_id,
                "actor_id": actor_id or tx.created_by,
            },
        }
        if deferred_alerts is not None:
            deferred_alerts.append(alert_payload)
            return
        if session is not None:
            alert_payload["session"] = session
            alert_payload["broadcast"] = False
        await notification_service.create_business_alert(**alert_payload)

    async def calculate_product_stock(
        self,
        salon_id: str,
        product_id: str | None,
        brand_id: str | None = None,
        session: Any = None,
    ) -> int:
        norm_brand = self._norm_brand_id(brand_id)
        query: dict[str, Any] = {
            "salon_id": salon_id,
            "product_id": product_id,
            "is_deleted": False,
        }
        if norm_brand is None:
            query["brand_id"] = {"$in": [None, ""]}
        else:
            query["brand_id"] = norm_brand
        transactions = await InventoryTransaction.find(
            query, **self._session_kwargs(session)
        ).to_list()
        total = 0
        for tx in transactions:
            if tx.quantity_change is not None:
                total += tx.quantity_change
                continue
            quantity = tx.quantity or 0
            if (tx.type or "").upper() in {"PURCHASE", "ADJUSTMENT"}:
                total += quantity
            elif (tx.type or "").upper() in {"USAGE", "SALE"}:
                total -= quantity
        return total

    async def list_stocks(
        self,
        salon_id: str,
        search: str | None = None,
        category: str | None = None,
        brand: str | None = None,
        product_type: str | None = None,
    ) -> list[InventoryStockItem]:
        # Ensure all active salon products have inventory entries
        await self._ensure_salon_products_inventory(salon_id)

        requested_type = product_type.strip().upper() if product_type else None

        # Load active, non-deleted SalonProducts to get selling price and check presence
        from app.models.salon_product import SalonProduct

        all_salon_products = await SalonProduct.find(
            {"salon_id": salon_id, "is_deleted": False, "status": "ACTIVE"}
        ).to_list()

        salon_products = [
            sp
            for sp in all_salon_products
            if not requested_type
            or (getattr(sp, "product_type", None) or "SELLING").strip().upper() == requested_type
        ]

        configured_keys = {(sp.product_id, self._norm_brand_id(sp.brand_id)) for sp in salon_products}
        price_map = {
            (sp.product_id, self._norm_brand_id(sp.brand_id)): self._round_money(sp.price)
            for sp in salon_products
        }
        type_map = {
            (sp.product_id, self._norm_brand_id(sp.brand_id)): (
                getattr(sp, "product_type", None) or "SELLING"
            )
            .strip()
            .upper()
            for sp in salon_products
        }

        query: dict[str, Any] = {"salon_id": salon_id, "is_deleted": False}
        if category:
            query["category"] = {"$regex": category.strip(), "$options": "i"}
        if brand:
            query["brand_name_snapshot"] = {"$regex": brand.strip(), "$options": "i"}
        if search:
            term = search.strip()
            query["$or"] = [
                {"product_name_snapshot": {"$regex": term, "$options": "i"}},
                {"brand_name_snapshot": {"$regex": term, "$options": "i"}},
                {"category": {"$regex": term, "$options": "i"}},
            ]
        items = await ProductInventory.find(query).sort("-updated_at").to_list()

        # Filter: only keep items corresponding to currently active, configured salon products
        # and deduplicate by (product_id, brand_id) so we never return duplicate rows for the same product
        filtered_items = []
        seen_filtered_keys = set()
        for item in items:
            norm_brand = self._norm_brand_id(item.brand_id)
            key = (item.product_id, norm_brand)
            if key in configured_keys and key not in seen_filtered_keys:
                seen_filtered_keys.add(key)
                if key in type_map:
                    item.product_type = type_map[key]
                filtered_items.append(item)

        result: list[InventoryStockItem] = []
        for item in filtered_items:
            key = (item.product_id, self._norm_brand_id(item.brand_id))
            sp_price = price_map.get(key)
            inv_selling = getattr(item, "selling_price", None)
            if sp_price is not None and (sp_price > 0 or inv_selling is None):
                effective_selling = sp_price
            elif inv_selling is not None:
                effective_selling = self._round_money(inv_selling)
            else:
                effective_selling = 0.0
            result.append(self._inventory_to_item(item, effective_selling))
        return result

    async def record_purchase(
        self,
        actor: User,
        salon_id: str,
        product_id: str | None,
        custom_product_name: str | None,
        brand_id: str | None,
        custom_brand_name: str | None,
        buying_price: float,
        quantity: int,
        category: str,
        min_threshold: int,
        notes: str | None = None,
        product_type: str | None = "SELLING",
        selling_price: float | None = None,
        inventory_id: str | None = None,
    ) -> InventoryStockItem:
        resolved_product_type = (product_type or "SELLING").strip().upper()
        if resolved_product_type not in {"SELLING", "SERVICE"}:
            raise HTTPException(
                status_code=422, detail="product_type must be either SELLING or SERVICE"
            )

        clean_buying_price = self._round_money(buying_price)
        if clean_buying_price < 0:
            raise HTTPException(status_code=422, detail="Buying price cannot be negative")

        clean_selling_price: float | None = (
            self._round_money(selling_price) if selling_price is not None else None
        )
        if clean_selling_price is not None:
            if resolved_product_type == "SELLING" and clean_selling_price <= 0:
                raise HTTPException(
                    status_code=422,
                    detail="Selling price must be strictly greater than ₹0",
                )
            if clean_selling_price < 0:
                raise HTTPException(
                    status_code=422, detail="Selling price cannot be negative"
                )

        norm_brand_id = self._norm_brand_id(brand_id)
        active_tenant = self._effective_tenant_id(salon_id, actor)
        resolved_category = (category or "General").strip() or "General"

        async with optional_mongo_transaction() as session:
            sk = self._session_kwargs(session)
            inventory: Optional[ProductInventory] = None
            if inventory_id:
                try:
                    inv_oid = PydanticObjectId(inventory_id)
                    inv_query: dict[str, Any] = {
                        "_id": inv_oid,
                        "salon_id": salon_id,
                        "is_deleted": False,
                    }
                    inventory = await ProductInventory.find_one(inv_query, **sk)
                except Exception:
                    inventory = None

            if inventory:
                resolved_product_id = inventory.product_id
                resolved_brand_id = self._norm_brand_id(inventory.brand_id)
                product_name = inventory.product_name_snapshot
                brand_name = inventory.brand_name_snapshot
                if resolved_product_type:
                    inventory.product_type = resolved_product_type
                if category:
                    inventory.category = resolved_category
                inventory.min_threshold = min_threshold
                inventory.buying_price = clean_buying_price
                if clean_selling_price is not None:
                    inventory.selling_price = clean_selling_price
                inventory.updated_by = str(actor.id)
                await inventory.save(**sk)
            else:
                catalog_seed_price = (
                    clean_selling_price
                    if clean_selling_price is not None
                    else (
                        clean_buying_price
                        if (resolved_product_type == "SELLING" and clean_buying_price > 0)
                        else (1.0 if resolved_product_type == "SELLING" else 0.0)
                    )
                )
                resolved_product_id, product_name = await self._resolve_product_for_inventory(
                    actor,
                    salon_id,
                    product_id,
                    custom_product_name,
                    catalog_seed_price,
                    product_type=resolved_product_type,
                )
                resolved_brand_id, brand_name = await self.brand_service.resolve_brand(
                    actor,
                    norm_brand_id,
                    custom_brand_name,
                    salon_id,
                )
                resolved_brand_id = self._norm_brand_id(resolved_brand_id)

                inv_lookup: dict[str, Any] = {
                    "salon_id": salon_id,
                    "product_id": resolved_product_id,
                    "is_deleted": False,
                    "brand_id": (
                        {"$in": [None, ""]}
                        if resolved_brand_id is None
                        else resolved_brand_id
                    ),
                }
                inventory = await ProductInventory.find_one(inv_lookup, **sk)
                if not inventory:
                    inventory = ProductInventory(
                        tenant_id=active_tenant,
                        salon_id=salon_id,
                        product_id=resolved_product_id,
                        brand_id=resolved_brand_id,
                        product_name_snapshot=product_name,
                        brand_name_snapshot=brand_name,
                        category=resolved_category,
                        product_type=resolved_product_type,
                        stock_quantity=0,
                        min_threshold=min_threshold,
                        buying_price=clean_buying_price,
                        selling_price=clean_selling_price,
                        total_value=0.0,
                        created_by=str(actor.id),
                    )
                    await inventory.insert(**sk)
                else:
                    inventory.brand_id = resolved_brand_id
                    inventory.product_name_snapshot = product_name
                    inventory.brand_name_snapshot = brand_name
                    inventory.category = resolved_category
                    inventory.product_type = resolved_product_type
                    inventory.min_threshold = min_threshold
                    inventory.buying_price = clean_buying_price
                    if clean_selling_price is not None:
                        inventory.selling_price = clean_selling_price
                    inventory.updated_by = str(actor.id)
                    await inventory.save(**sk)

            sp_lookup: dict[str, Any] = {
                "salon_id": salon_id,
                "product_id": resolved_product_id,
                "is_deleted": False,
                "brand_id": (
                    {"$in": [None, ""]}
                    if resolved_brand_id is None
                    else resolved_brand_id
                ),
            }
            salon_product = await SalonProduct.find_one(sp_lookup, **sk)
            if not salon_product:
                if clean_selling_price is not None:
                    catalog_price = clean_selling_price
                elif resolved_product_type == "SERVICE":
                    catalog_price = 0.0
                else:
                    catalog_price = clean_buying_price if clean_buying_price > 0 else 1.0

                salon_product = SalonProduct(
                    tenant_id=active_tenant,
                    salon_id=salon_id,
                    product_id=resolved_product_id,
                    brand_id=resolved_brand_id,
                    custom_product_name=None,
                    custom_brand_name=brand_name if not resolved_brand_id else None,
                    price=self._round_money(catalog_price),
                    status="ACTIVE",
                    product_type=resolved_product_type,
                    created_by=str(actor.id),
                )
                await salon_product.insert(**sk)
            else:
                if getattr(salon_product, "product_type", None) != resolved_product_type:
                    salon_product.product_type = resolved_product_type
                if getattr(salon_product, "status", None) != "ACTIVE":
                    salon_product.status = "ACTIVE"
                if clean_selling_price is not None:
                    salon_product.price = clean_selling_price
                salon_product.updated_by = str(actor.id)
                await salon_product.save(**sk)

            final_selling_price = self._round_money(salon_product.price)
            if getattr(inventory, "selling_price", None) != final_selling_price:
                inventory.selling_price = final_selling_price
                await inventory.save(**sk)

            stock_before = await self.calculate_product_stock(
                salon_id,
                resolved_product_id,
                resolved_brand_id,
                session=session,
            )
            stock_after = stock_before + quantity

            tx = InventoryTransaction(
                tenant_id=active_tenant,
                salon_id=salon_id,
                product_id=resolved_product_id,
                brand_id=resolved_brand_id,
                type="PURCHASE",
                transaction_type="PURCHASE",
                quantity=quantity,
                quantity_change=quantity,
                price=clean_buying_price,
                unit_cost=clean_buying_price,
                selling_price=final_selling_price,
                total_cost=self._round_money(quantity * clean_buying_price),
                notes=notes or "Stock purchase",
                reference_id=str(inventory.id),
                created_by=str(actor.id),
                stock_before=stock_before,
                stock_after=stock_after,
                sold_while_out_of_stock=False,
            )
            await tx.insert(**sk)
            inventory = await self._sync_product_inventory(inventory, session=session)

        return self._inventory_to_item(inventory, final_selling_price)

    async def update_stock_item(
        self,
        actor: User,
        salon_id: str,
        inventory_id: str,
        payload: InventoryStockUpdateRequest,
    ) -> InventoryStockItem:
        try:
            inv_oid = PydanticObjectId(inventory_id)
        except Exception as exc:
            raise ResourceNotFoundException("Stock item not found") from exc

        inventory = await ProductInventory.find_one(
            {
                "_id": inv_oid,
                "salon_id": salon_id,
                "is_deleted": False,
            }
        )
        if not inventory:
            raise ResourceNotFoundException("Stock item not found")

        old_product_id = inventory.product_id
        old_brand_id = self._norm_brand_id(inventory.brand_id)

        new_buying_price = self._round_money(payload.buying_price)
        new_selling_price = self._round_money(payload.selling_price)
        resolved_type = payload.product_type.strip().upper()
        if resolved_type == "SELLING" and new_selling_price <= 0:
            raise HTTPException(
                status_code=422,
                detail="Selling price must be strictly greater than ₹0",
            )

        cleaned_product_name = payload.product_name.strip()
        if (
            old_product_id
            and inventory.product_name_snapshot
            and cleaned_product_name.casefold()
            == inventory.product_name_snapshot.strip().casefold()
        ):
            resolved_product_id = old_product_id
            product_name = inventory.product_name_snapshot
        else:
            resolved_product_id, product_name = await self._resolve_product_for_inventory(
                actor,
                salon_id,
                None,
                cleaned_product_name,
                new_selling_price,
                product_type=resolved_type,
            )

        resolved_brand_id, brand_name = await self.brand_service.resolve_brand(
            actor,
            self._norm_brand_id(payload.brand_id),
            payload.custom_brand_name,
            salon_id,
        )
        resolved_brand_id = self._norm_brand_id(resolved_brand_id)

        # Ensure we do not create a duplicate stock record for another product+brand combo
        duplicate_inv_query: dict[str, Any] = {
            "_id": {"$ne": inventory.id},
            "salon_id": salon_id,
            "product_id": resolved_product_id,
            "is_deleted": False,
            "brand_id": (
                {"$in": [None, ""]}
                if resolved_brand_id is None
                else resolved_brand_id
            ),
        }
        duplicate_inv = await ProductInventory.find_one(duplicate_inv_query)
        if duplicate_inv:
            raise BookingConflictException(
                detail="A stock record with this product and brand already exists for this salon"
            )

        sp_lookup: dict[str, Any] = {
            "salon_id": salon_id,
            "product_id": old_product_id,
            "is_deleted": False,
            "brand_id": (
                {"$in": [None, ""]} if old_brand_id is None else old_brand_id
            ),
        }
        salon_product = await SalonProduct.find_one(sp_lookup)

        duplicate_sp_query: dict[str, Any] = {
            "salon_id": salon_id,
            "product_id": resolved_product_id,
            "is_deleted": False,
            "brand_id": (
                {"$in": [None, ""]}
                if resolved_brand_id is None
                else resolved_brand_id
            ),
        }
        if salon_product:
            duplicate_sp_query["_id"] = {"$ne": salon_product.id}
        duplicate_sp = await SalonProduct.find_one(duplicate_sp_query)
        if duplicate_sp:
            raise BookingConflictException(
                detail="This product and brand combination already exists in the salon catalog"
            )

        active_tenant = self._effective_tenant_id(salon_id, actor)

        async with optional_mongo_transaction() as session:
            sk = self._session_kwargs(session)

            # Update ProductInventory without modifying stock_quantity or historical transactions' prices
            inventory.product_id = resolved_product_id
            inventory.brand_id = resolved_brand_id
            inventory.product_name_snapshot = product_name
            inventory.brand_name_snapshot = brand_name
            inventory.category = (payload.category or "General").strip() or "General"
            inventory.product_type = resolved_type
            inventory.buying_price = new_buying_price
            inventory.selling_price = new_selling_price
            inventory.min_threshold = payload.min_threshold
            inventory.total_value = self._round_money(
                inventory.stock_quantity * new_buying_price
            )
            inventory.updated_by = str(actor.id)
            await inventory.save(**sk)

            # Keep ledger linkage intact if product/brand identity changed (without altering prices/quantities)
            if (old_product_id, old_brand_id) != (resolved_product_id, resolved_brand_id):
                tx_filter: dict[str, Any] = {
                    "salon_id": salon_id,
                    "product_id": old_product_id,
                    "is_deleted": False,
                    "brand_id": (
                        {"$in": [None, ""]}
                        if old_brand_id is None
                        else old_brand_id
                    ),
                }
                await InventoryTransaction.find(tx_filter, **sk).update(
                    {
                        "$set": {
                            "product_id": resolved_product_id,
                            "brand_id": resolved_brand_id,
                        }
                    }
                )

            if salon_product:
                salon_product.product_id = resolved_product_id
                salon_product.brand_id = resolved_brand_id
                salon_product.custom_product_name = None
                salon_product.custom_brand_name = (
                    brand_name if not resolved_brand_id else None
                )
                salon_product.price = new_selling_price
                salon_product.product_type = resolved_type
                salon_product.status = "ACTIVE"
                salon_product.updated_by = str(actor.id)
                await salon_product.save(**sk)
            else:
                salon_product = SalonProduct(
                    tenant_id=active_tenant,
                    salon_id=salon_id,
                    product_id=resolved_product_id,
                    brand_id=resolved_brand_id,
                    custom_product_name=None,
                    custom_brand_name=brand_name if not resolved_brand_id else None,
                    price=new_selling_price,
                    status="ACTIVE",
                    product_type=resolved_type,
                    created_by=str(actor.id),
                )
                await salon_product.insert(**sk)

        await self._create_stock_alert_if_needed(inventory)
        return self._inventory_to_item(inventory, new_selling_price)

    async def record_use(
        self,
        actor: User,
        salon_id: str,
        quantity: int,
        inventory_id: str | None = None,
        product_id: str | None = None,
        brand_id: str | None = None,
        tx_type: str = "USAGE",
        reference_id: str | None = None,
        notes: str | None = None,
    ) -> InventoryStockItem:
        await self._ensure_salon_products_inventory(salon_id)
        normalized_type = (tx_type or "USAGE").upper()
        if normalized_type not in {"USAGE", "SALE"}:
            normalized_type = "USAGE"

        inventory = None
        if inventory_id:
            inventory = await ProductInventory.find_one(
                ProductInventory.id == PydanticObjectId(inventory_id),
                ProductInventory.salon_id == salon_id,
                ProductInventory.is_deleted == False,
            )
        elif product_id:
            inventory = await ProductInventory.find_one(
                {
                    "salon_id": salon_id,
                    "product_id": product_id,
                    "brand_id": brand_id,
                    "is_deleted": False,
                }
            )
        if not inventory:
            raise ResourceNotFoundException("Inventory product not found")

        current_stock = await self.calculate_product_stock(
            salon_id,
            inventory.product_id,
            inventory.brand_id,
        )
        if normalized_type != "SALE" and current_stock < quantity:
            raise InsufficientStockException(
                f"Insufficient stock for {self._display_name(inventory.product_name_snapshot, inventory.brand_name_snapshot)}. Available: {current_stock}, requested: {quantity}"
            )

        stock_before = current_stock
        stock_after = stock_before - quantity
        sold_while_out_of_stock = (normalized_type == "SALE" and stock_before <= 0)

        norm_brand_id = self._norm_brand_id(inventory.brand_id)
        tx = InventoryTransaction(
            tenant_id=self._effective_tenant_id(salon_id, actor),
            salon_id=salon_id,
            product_id=inventory.product_id,
            brand_id=norm_brand_id,
            type=normalized_type,
            transaction_type=normalized_type,
            quantity=quantity,
            quantity_change=-quantity,
            price=self._round_money(inventory.buying_price),
            unit_cost=self._round_money(inventory.buying_price),
            reference_id=reference_id,
            notes=notes,
            created_by=str(actor.id),
            stock_before=stock_before,
            stock_after=stock_after,
            sold_while_out_of_stock=sold_while_out_of_stock,
        )
        await tx.insert()
        inventory = await self._sync_product_inventory(inventory)

        if sold_while_out_of_stock:
            display_name = self._display_name(
                inventory.product_name_snapshot,
                inventory.brand_name_snapshot,
            )
            await self._create_sold_out_of_stock_alert(
                tx,
                display_name,
                actor_id=str(actor.id),
            )

        salon_product = await SalonProduct.find_one(
            {
                "salon_id": salon_id,
                "product_id": inventory.product_id,
                "brand_id": {"$in": [None, ""]} if norm_brand_id is None else norm_brand_id,
                "is_deleted": False,
            }
        )
        selling_price = (
            salon_product.price
            if salon_product
            else (getattr(inventory, "selling_price", None) or 0.0)
        )
        return self._inventory_to_item(inventory, selling_price)

    async def deduct_sold_product(
        self,
        salon_id: str,
        product_id: str,
        brand_id: str | None,
        quantity: int,
        reference_id: str | None,
        session: Any = None,
        deferred_alerts: list[dict[str, Any]] | None = None,
    ) -> None:
        sk = self._session_kwargs(session)
        await self._ensure_salon_products_inventory(salon_id, session=session)
        norm_brand = self._norm_brand_id(brand_id)
        brand_filter = {"$in": [None, ""]} if norm_brand is None else norm_brand
        inventory = await ProductInventory.find_one(
            {
                "salon_id": salon_id,
                "product_id": product_id,
                "brand_id": brand_filter,
                "is_deleted": False,
            },
            **sk,
        )
        if not inventory:
            return
        current_stock = await self.calculate_product_stock(
            salon_id,
            inventory.product_id,
            inventory.brand_id,
            session=session,
        )
        
        stock_before = current_stock
        stock_after = stock_before - quantity
        sold_while_out_of_stock = (stock_before <= 0)
        active_tenant = tenant_context.get_tenant_id() or inventory.tenant_id

        tx = InventoryTransaction(
            tenant_id=active_tenant,
            salon_id=salon_id,
            product_id=inventory.product_id,
            brand_id=inventory.brand_id,
            type="SALE",
            transaction_type="SALE",
            quantity=quantity,
            quantity_change=-quantity,
            price=inventory.buying_price,
            unit_cost=inventory.buying_price,
            reference_id=reference_id,
            notes="Auto deducted from appointment billing",
            created_by=tenant_context.get_user_id(),
            stock_before=stock_before,
            stock_after=stock_after,
            sold_while_out_of_stock=sold_while_out_of_stock,
        )
        await tx.insert(**sk)
        await self._sync_product_inventory(
            inventory,
            session=session,
            deferred_alerts=deferred_alerts,
        )

        if sold_while_out_of_stock:
            display_name = self._display_name(
                inventory.product_name_snapshot,
                inventory.brand_name_snapshot,
            )
            await self._create_sold_out_of_stock_alert(
                tx,
                display_name,
                actor_id=tenant_context.get_user_id(),
                session=session,
                deferred_alerts=deferred_alerts,
            )

    async def restore_sold_product(
        self,
        salon_id: str,
        product_id: str,
        brand_id: str | None,
        quantity: int,
        reference_id: str | None,
        notes: str = "Stock restored from appointment",
        session: Any = None,
        deferred_alerts: list[dict[str, Any]] | None = None,
    ) -> None:
        if quantity <= 0:
            return
        sk = self._session_kwargs(session)
        await self._ensure_salon_products_inventory(salon_id, session=session)
        norm_brand = self._norm_brand_id(brand_id)
        brand_filter = {"$in": [None, ""]} if norm_brand is None else norm_brand
        inventory = await ProductInventory.find_one(
            {
                "salon_id": salon_id,
                "product_id": product_id,
                "brand_id": brand_filter,
                "is_deleted": False,
            },
            **sk,
        )
        if not inventory:
            return

        if reference_id and notes and "cancelled" in notes.lower():
            existing_tx = await InventoryTransaction.find_one(
                {
                    "salon_id": salon_id,
                    "product_id": inventory.product_id,
                    "brand_id": inventory.brand_id,
                    "reference_id": reference_id,
                    "transaction_type": "ADJUSTMENT",
                    "notes": notes,
                    "is_deleted": False,
                },
                **sk,
            )
            if existing_tx:
                return

        current_stock = await self.calculate_product_stock(
            salon_id,
            inventory.product_id,
            inventory.brand_id,
            session=session,
        )
        stock_before = current_stock
        stock_after = stock_before + quantity
        active_tenant = tenant_context.get_tenant_id() or inventory.tenant_id

        tx = InventoryTransaction(
            tenant_id=active_tenant,
            salon_id=salon_id,
            product_id=inventory.product_id,
            brand_id=inventory.brand_id,
            type="ADJUSTMENT",
            transaction_type="ADJUSTMENT",
            quantity=quantity,
            quantity_change=quantity,
            price=inventory.buying_price,
            unit_cost=inventory.buying_price,
            reference_id=reference_id,
            notes=notes,
            created_by=tenant_context.get_user_id(),
            stock_before=stock_before,
            stock_after=stock_after,
            sold_while_out_of_stock=False,
        )
        await tx.insert(**sk)
        await self._sync_product_inventory(
            inventory,
            session=session,
            deferred_alerts=deferred_alerts,
        )

    async def overview(self, salon_id: str) -> InventoryOverview:
        stocks = await self.list_stocks(salon_id)
        category_map: dict[str, int] = {}
        brand_map: dict[str, int] = {}
        warnings = []
        for item in stocks:
            category_map[item.category] = category_map.get(item.category, 0) + 1
            brand_label = item.brand_name or "Unbranded"
            brand_map[brand_label] = brand_map.get(brand_label, 0) + 1
            if item.status in {"LOW", "CRITICAL"}:
                daily_usage = await self._average_daily_usage(
                    salon_id,
                    item.product_id,
                    item.brand_id,
                )
                days_left = (
                    int(item.stock_quantity / daily_usage)
                    if (daily_usage > 0 and item.stock_quantity > 0)
                    else 0
                )
                warnings.append(
                    {
                        "inventory_id": item.id,
                        "product_name": item.display_name,
                        "status": item.status,
                        "message": f"Stock will end in {days_left} days - Reorder required",
                    }
                )

        usage_trend = await self._usage_trend(salon_id)
        return InventoryOverview(
            total_products=len(stocks),
            low_stock_alerts=sum(1 for item in stocks if item.status == "LOW"),
            critical_alerts=sum(1 for item in stocks if item.status == "CRITICAL"),
            category_breakdown=[
                {"category": key, "count": value} for key, value in sorted(category_map.items())
            ],
            brand_distribution=[
                {"brand": key, "count": value} for key, value in sorted(brand_map.items())
            ],
            usage_trend=usage_trend,
            warnings=warnings,
        )

    async def _average_daily_usage(
        self,
        salon_id: str,
        product_id: str,
        brand_id: str | None,
    ) -> float:
        since = datetime.now(timezone.utc) - timedelta(days=30)
        transactions = await InventoryTransaction.find(
            {
                "salon_id": salon_id,
                "product_id": product_id,
                "brand_id": brand_id,
                "type": {"$in": ["USAGE", "SALE"]},
                "created_at": {"$gte": since},
                "is_deleted": False,
            }
        ).to_list()
        used = sum(tx.quantity or abs(tx.quantity_change or 0) for tx in transactions)
        return used / 30 if used else 0

    async def _usage_trend(self, salon_id: str) -> list[dict]:
        since = datetime.now(timezone.utc) - timedelta(days=6)
        transactions = await InventoryTransaction.find(
            {
                "salon_id": salon_id,
                "type": {"$in": ["USAGE", "SALE"]},
                "created_at": {"$gte": datetime.combine(since.date(), time.min, tzinfo=timezone.utc)},
                "is_deleted": False,
            }
        ).to_list()
        buckets = {
            (since.date() + timedelta(days=offset)).isoformat(): 0
            for offset in range(7)
        }
        for tx in transactions:
            key = tx.created_at.date().isoformat()
            if key in buckets:
                buckets[key] += tx.quantity or abs(tx.quantity_change or 0)
        return [{"date": key, "quantity": value} for key, value in buckets.items()]

    async def reports(
        self,
        salon_id: str,
        start_date: str | None = None,
        end_date: str | None = None,
        category: str | None = None,
        brand: str | None = None,
        product_type: str | None = None,
    ) -> InventoryReports:
        query: dict[str, Any] = {"salon_id": salon_id, "is_deleted": False}
        if start_date or end_date:
            query["created_at"] = {}
            if start_date:
                query["created_at"]["$gte"] = datetime.combine(
                    datetime.strptime(start_date, "%Y-%m-%d").date(),
                    time.min,
                    tzinfo=timezone.utc,
                )
            if end_date:
                query["created_at"]["$lte"] = datetime.combine(
                    datetime.strptime(end_date, "%Y-%m-%d").date(),
                    time.max,
                    tzinfo=timezone.utc,
                )
        transactions = await InventoryTransaction.find(query).sort("-created_at").limit(200).to_list()
        stocks = await self.list_stocks(salon_id, category=category, brand=brand, product_type=product_type)
        product_lookup = {
            (item.product_id, self._norm_brand_id(item.brand_id)): item for item in stocks
        }

        # Build name lookup for all inventory items (including inactive/deleted ones for logs)
        all_inventories = await ProductInventory.find({"salon_id": salon_id}).to_list()
        inventory_name_map = {
            (inv.product_id, self._norm_brand_id(inv.brand_id)): (
                inv.product_name_snapshot,
                inv.brand_name_snapshot,
            )
            for inv in all_inventories
        }

        total_purchase_cost = 0.0
        usage_cost_summary = 0.0
        category_consumption: dict[str, int] = {}
        brand_spending: dict[str, float] = {}
        filtered_transactions = []
        for tx in transactions:
            tx_key = (tx.product_id, self._norm_brand_id(tx.brand_id))
            item = product_lookup.get(tx_key)
            if (category or brand or product_type) and not item:
                continue
            filtered_transactions.append(tx)
            quantity = tx.quantity or abs(tx.quantity_change or 0)
            price = self._round_money(tx.price if tx.price is not None else tx.unit_cost)
            if tx.type == "PURCHASE":
                amount = self._round_money(quantity * price)
                total_purchase_cost = self._round_money(total_purchase_cost + amount)
                brand_label = item.brand_name if item and item.brand_name else "Unbranded"
                brand_spending[brand_label] = self._round_money(
                    brand_spending.get(brand_label, 0.0) + amount
                )
            if tx.type in {"USAGE", "SALE"}:
                amount = self._round_money(quantity * price)
                usage_cost_summary = self._round_money(usage_cost_summary + amount)
                category_label = item.category if item else "General"
                category_consumption[category_label] = category_consumption.get(category_label, 0) + quantity

        return InventoryReports(
            total_purchase_cost=self._round_money(total_purchase_cost),
            usage_cost_summary=self._round_money(usage_cost_summary),
            profit_impact_estimation=self._round_money(total_purchase_cost - usage_cost_summary),
            category_consumption=[
                {"category": key, "quantity": value}
                for key, value in sorted(category_consumption.items())
            ],
            brand_spending=[
                {"brand": key, "amount": self._round_money(value)}
                for key, value in sorted(brand_spending.items())
            ],
            transactions=[
                self._transaction_to_item(
                    tx,
                    product_name=inventory_name_map.get(
                        (tx.product_id, self._norm_brand_id(tx.brand_id)), (None, None)
                    )[0],
                    brand_name=inventory_name_map.get(
                        (tx.product_id, self._norm_brand_id(tx.brand_id)), (None, None)
                    )[1],
                )
                for tx in filtered_transactions
            ],
        )

    async def _update_cached_stock(self, item_id: str, salon_id: str) -> int:
        """
        Re-calculates physical stock level from the transactions ledger
        and updates the cached value in the primary InventoryItem document.
        """
        actual_stock = await self.tx_repo.calculate_actual_stock(item_id, salon_id)
        item = await self.item_repo.get(item_id)
        item.quantity_in_stock = actual_stock
        await item.save()
        return actual_stock

    async def add_stock(
        self,
        salon_id: str,
        item_id: str,
        quantity: int,
        unit_cost: float,
        notes: Optional[str] = None
    ) -> InventoryItem:
        """Adds stock to a salon branch (restock flow) and logs transaction ledger."""
        item = await self.item_repo.get(item_id)
        
        # Log ledger entry
        tx_data = {
            "item_id": item_id,
            "salon_id": salon_id,
            "transaction_type": "STOCK_IN",
            "quantity_change": quantity,
            "unit_cost": unit_cost,
            "notes": notes or f"Restock shipment of {quantity} units"
        }
        await self.tx_repo.create(tx_data)
        
        # Refresh cache
        await self._update_cached_stock(item_id, salon_id)
        return await self.item_repo.get(item_id)

    async def consume_stock_for_appointment(
        self,
        salon_id: str,
        appointment_id: str,
        item_id: str,
        quantity: int,
        notes: Optional[str] = None
    ) -> InventoryItem:
        """Deducts inventory consumed dynamically during an appointment service."""
        item = await self.item_repo.get(item_id)
        
        # Enforce actual stock balance check
        actual_stock = await self.tx_repo.calculate_actual_stock(item_id, salon_id)
        if actual_stock < quantity:
            raise InsufficientStockException(
                f"Insufficient stock for product '{item.name}'. Available: {actual_stock}, requested: {quantity}"
            )
            
        # Log ledger entry
        tx_data = {
            "item_id": item_id,
            "salon_id": salon_id,
            "transaction_type": "APPOINTMENT_CONSUMPTION",
            "quantity_change": -quantity,
            "unit_cost": item.cost_price,
            "reference_id": appointment_id,
            "notes": notes or f"Consumed {quantity} units in Appointment ID {appointment_id}"
        }
        await self.tx_repo.create(tx_data)
        
        # Refresh cache
        await self._update_cached_stock(item_id, salon_id)
        return await self.item_repo.get(item_id)

    async def record_wastage(
        self,
        salon_id: str,
        item_id: str,
        quantity: int,
        notes: str
    ) -> InventoryItem:
        """Deducts inventory lost, expired, or damaged (wastage)."""
        item = await self.item_repo.get(item_id)
        
        actual_stock = await self.tx_repo.calculate_actual_stock(item_id, salon_id)
        if actual_stock < quantity:
            raise InsufficientStockException(f"Insufficient stock to write-off wastage of {quantity} units.")
            
        tx_data = {
            "item_id": item_id,
            "salon_id": salon_id,
            "transaction_type": "WASTAGE",
            "quantity_change": -quantity,
            "unit_cost": item.cost_price,
            "notes": notes
        }
        await self.tx_repo.create(tx_data)
        
        await self._update_cached_stock(item_id, salon_id)
        return await self.item_repo.get(item_id)

    async def reconcile_stock(
        self,
        salon_id: str,
        item_id: str,
        physical_count: int,
        notes: Optional[str] = None
    ) -> InventoryItem:
        """
        Stocktake reconciliation flow.
        Calculates discrepancies between manual physical count and ledger totals,
        adjusting the ledger with a reconciliation record to match reality.
        """
        item = await self.item_repo.get(item_id)
        actual_stock = await self.tx_repo.calculate_actual_stock(item_id, salon_id)
        
        discrepancy = physical_count - actual_stock
        
        if discrepancy != 0:
            tx_data = {
                "item_id": item_id,
                "salon_id": salon_id,
                "transaction_type": "RECONCILIATION",
                "quantity_change": discrepancy,
                "unit_cost": item.cost_price,
                "notes": notes or f"Stocktake adjustment (physical count = {physical_count})"
            }
            await self.tx_repo.create(tx_data)
            
        await self._update_cached_stock(item_id, salon_id)
        return await self.item_repo.get(item_id)
