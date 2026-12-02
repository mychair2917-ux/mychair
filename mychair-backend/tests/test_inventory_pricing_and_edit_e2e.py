"""
End-to-end tests for Purchase Entry Pricing, Stock Management Display,
SalonProduct sync protection, and Stock Management Edit Action.
"""

from __future__ import annotations

import sys
import types
from unittest.mock import AsyncMock

import pytest
from beanie import init_beanie
from bson import ObjectId
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rbac import get_merged_permissions
from app.api.v1.endpoints import inventory
from app.auth.module_permission_registry import default_permissions_for_role
from app.core import tenant_context
from app.core.exceptions import SalonERPException
from app.middleware.tenant import TenantMiddleware
from app.models.audit import AuditLog
from app.models.brand import Brand
from app.models.inventory import InventoryItem, InventoryTransaction, ProductInventory
from app.models.notification import Notification
from app.models.notification_communication import BusinessAlert
from app.models.product import Product
from app.models.salon_product import SalonProduct
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.salon_product import SalonProductCreate, SalonProductUpdate
from app.services.inventory import InventoryService
from app.services.salon_product import SalonProductService
from tests.conftest import make_user


def _build_test_app() -> FastAPI:
    test_app = FastAPI()
    test_app.add_middleware(TenantMiddleware)

    @test_app.exception_handler(SalonERPException)
    async def salon_erp_exception_handler(request: Request, exc: SalonERPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "success": False,
                "message": exc.detail if isinstance(exc.detail, str) else str(exc.detail),
                "data": None,
                "errors": None,
            },
        )

    test_app.include_router(inventory.router, prefix="/api/v1/inventory")
    return test_app


app = _build_test_app()


@pytest.fixture
async def inventory_db():
    client = AsyncMongoMockClient()
    db = client["mychair_test_inventory"]
    await init_beanie(
        database=db,
        document_models=[
            Tenant,
            User,
            Product,
            Brand,
            SalonProduct,
            ProductInventory,
            InventoryItem,
            InventoryTransaction,
            BusinessAlert,
            Notification,
            AuditLog,
        ],
    )
    salon = Tenant(
        id=ObjectId("507f1f77bcf86cd799439012"),
        name="Luxe Salon",
        slug="luxe-salon",
        owner_email="owner@example.com",
    )
    await salon.insert()

    other_salon = Tenant(
        id=ObjectId("507f1f77bcf86cd799439099"),
        name="Other Salon",
        slug="other-salon",
        owner_email="other@example.com",
    )
    await other_salon.insert()

    yield salon, other_salon

    app.dependency_overrides.clear()


@pytest.fixture
def mock_plan_feature():
    """Stub app.services.plan_service cleanly for host Python 3.9 compatibility."""
    prev = sys.modules.get("app.services.plan_service")
    stub_mod = types.ModuleType("app.services.plan_service")

    class _MockPlanService:
        is_feature_enabled_for_tenant = AsyncMock(return_value=True)

    stub_mod.PlanService = _MockPlanService  # type: ignore[attr-defined]
    sys.modules["app.services.plan_service"] = stub_mod
    try:
        yield
    finally:
        if prev is not None:
            sys.modules["app.services.plan_service"] = prev
        else:
            sys.modules.pop("app.services.plan_service", None)


def _as_actor(role: str, tenant_id: str | None = "507f1f77bcf86cd799439012"):
    actor = make_user(
        role=role,
        user_id="507f1f77bcf86cd799439011",
        tenant_id=tenant_id or "",
    )
    if tenant_id is None:
        actor.tenant_id = None
    app.dependency_overrides[get_current_user] = lambda: actor
    app.dependency_overrides[get_merged_permissions] = lambda: default_permissions_for_role(role)
    return actor


@pytest.mark.asyncio
async def test_purchase_entry_saves_exact_buying_and_selling_prices_for_selling_and_service(inventory_db, mock_plan_feature):
    salon, _ = inventory_db
    salon_id = str(salon.id)
    _as_actor("salon_owner", salon_id)
    tenant_context.set_tenant_id(salon_id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Create Selling Product purchase entry
            resp_sell = await client.post(
                f"/api/v1/inventory/purchase?salon_id={salon_id}",
                json={
                    "custom_product_name": "Argan Hair Serum",
                    "custom_brand_name": "Moroccanoil",
                    "buying_price": 450.75,
                    "selling_price": 899.50,
                    "quantity": 10,
                    "category": "Treatment",
                    "product_type": "SELLING",
                    "min_threshold": 3,
                },
            )
            assert resp_sell.status_code == 201, resp_sell.text
            sell_data = resp_sell.json()["data"]
            assert sell_data["buying_price"] == 450.75
            assert sell_data["selling_price"] == 899.50
            assert sell_data["stock_quantity"] == 10
            assert sell_data["total_value"] == 4507.50
            assert sell_data["product_type"] == "SELLING"

            # 2. Create Service Product purchase entry with explicit selling price
            resp_svc = await client.post(
                f"/api/v1/inventory/purchase?salon_id={salon_id}",
                json={
                    "custom_product_name": "Keratin Mask",
                    "custom_brand_name": "Loreal",
                    "buying_price": 320.25,
                    "selling_price": 650.00,
                    "quantity": 4,
                    "category": "Treatment",
                    "product_type": "SERVICE",
                    "min_threshold": 2,
                },
            )
            assert resp_svc.status_code == 201, resp_svc.text
            svc_data = resp_svc.json()["data"]
            assert svc_data["buying_price"] == 320.25
            assert svc_data["selling_price"] == 650.00
            assert svc_data["stock_quantity"] == 4
            assert svc_data["total_value"] == 1281.00
            assert svc_data["product_type"] == "SERVICE"

            # 3. Create Service Product without selling price -> should NOT copy buying_price
            resp_svc_no_sell = await client.post(
                f"/api/v1/inventory/purchase?salon_id={salon_id}",
                json={
                    "custom_product_name": "Bleach Developer",
                    "custom_brand_name": "Schwarzkopf",
                    "buying_price": 210.00,
                    "quantity": 6,
                    "category": "Color",
                    "product_type": "SERVICE",
                    "min_threshold": 2,
                },
            )
            assert resp_svc_no_sell.status_code == 201, resp_svc_no_sell.text
            svc_no_sell_data = resp_svc_no_sell.json()["data"]
            assert svc_no_sell_data["buying_price"] == 210.00
            assert svc_no_sell_data["selling_price"] == 0.0
            assert svc_no_sell_data["stock_quantity"] == 6

            # 4. Verify Stock Management GET (simulates page refresh) for Selling & Service
            get_sell = await client.get(
                f"/api/v1/inventory/stocks?salon_id={salon_id}&product_type=SELLING"
            )
            assert get_sell.status_code == 200
            sell_rows = get_sell.json()["data"]
            assert len(sell_rows) == 1
            assert sell_rows[0]["buying_price"] == 450.75
            assert sell_rows[0]["selling_price"] == 899.50
            assert sell_rows[0]["stock_quantity"] == 10

            get_svc = await client.get(
                f"/api/v1/inventory/stocks?salon_id={salon_id}&product_type=SERVICE"
            )
            assert get_svc.status_code == 200
            svc_rows = {row["product_name"]: row for row in get_svc.json()["data"]}
            assert svc_rows["Keratin Mask"]["buying_price"] == 320.25
            assert svc_rows["Keratin Mask"]["selling_price"] == 650.00
            assert svc_rows["Keratin Mask"]["stock_quantity"] == 4
            assert svc_rows["Bleach Developer"]["buying_price"] == 210.00
            assert svc_rows["Bleach Developer"]["selling_price"] == 0.0
            assert svc_rows["Bleach Developer"]["stock_quantity"] == 6


@pytest.mark.asyncio
async def test_multiple_purchase_entries_preserve_historical_prices_without_averaging(inventory_db, mock_plan_feature):
    salon, _ = inventory_db
    salon_id = str(salon.id)
    _as_actor("salon_owner", salon_id)
    tenant_context.set_tenant_id(salon_id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r1 = await client.post(
            f"/api/v1/inventory/purchase?salon_id={salon_id}",
            json={
                "custom_product_name": "Hydrating Shampoo",
                "custom_brand_name": "Matrix",
                "buying_price": 100.00,
                "selling_price": 220.00,
                "quantity": 5,
                "category": "Shampoo",
                "product_type": "SELLING",
                "min_threshold": 3,
            },
        )
        assert r1.status_code == 201
        inv_id = r1.json()["data"]["id"]

        r2 = await client.post(
            f"/api/v1/inventory/purchase?salon_id={salon_id}",
            json={
                "inventory_id": inv_id,
                "buying_price": 125.50,
                "selling_price": 250.00,
                "quantity": 3,
                "category": "Shampoo",
                "product_type": "SELLING",
                "min_threshold": 3,
            },
        )
        assert r2.status_code == 201
        d2 = r2.json()["data"]
        assert d2["stock_quantity"] == 8
        # Latest purchase buying_price is stored without unintended averaging
        assert d2["buying_price"] == 125.50
        assert d2["selling_price"] == 250.00
        assert d2["total_value"] == 1004.00  # 8 * 125.50

        # Verify historical transaction #1 kept buying_price=100.00 and selling_price=220.00
        txs = await InventoryTransaction.find({"salon_id": salon_id}).sort("created_at").to_list()
        assert len(txs) == 2
        assert txs[0].price == 100.00
        assert txs[0].unit_cost == 100.00
        assert txs[0].selling_price == 220.00
        assert txs[0].total_cost == 500.00
        assert txs[1].price == 125.50
        assert txs[1].unit_cost == 125.50
        assert txs[1].selling_price == 250.00
        assert txs[1].total_cost == 376.50

        # Reports total_purchase_cost reflects exact historical sum (500 + 376.50)
        rep = await client.get(f"/api/v1/inventory/reports?salon_id={salon_id}")
        assert rep.status_code == 200
        assert rep.json()["data"]["total_purchase_cost"] == 876.50


@pytest.mark.asyncio
async def test_salon_product_update_never_overwrites_buying_price_and_syncs_service_type(inventory_db, mock_plan_feature):
    salon, _ = inventory_db
    salon_id = str(salon.id)
    actor = _as_actor("salon_owner", salon_id)
    tenant_context.set_tenant_id(salon_id)
    sp_service = SalonProductService()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Create purchase entry
        resp = await client.post(
            f"/api/v1/inventory/purchase?salon_id={salon_id}",
            json={
                "custom_product_name": "Styling Wax",
                "custom_brand_name": "Gatsby",
                "buying_price": 180.00,
                "selling_price": 350.00,
                "quantity": 10,
                "category": "Wax",
                "product_type": "SELLING",
                "min_threshold": 2,
            },
        )
        assert resp.status_code == 201
        stock_item = resp.json()["data"]

        sp_list = await sp_service.list_salon_products(actor, salon_id=salon_id)
        assert len(sp_list) == 1
        sp = sp_list[0]

        # Update selling price via SalonProductService
        await sp_service.update_salon_product(
            actor,
            sp.id,
            SalonProductUpdate(
                product_id=stock_item["product_id"],
                brand_id=stock_item["brand_id"],
                price=399.00,
                status="ACTIVE",
            ),
            salon_id=salon_id,
        )

        # Verify Stock Management still shows buying_price=180.00 and updated selling_price=399.00
        stocks = await client.get(
            f"/api/v1/inventory/stocks?salon_id={salon_id}&product_type=SELLING"
        )
        row = stocks.json()["data"][0]
        assert row["buying_price"] == 180.00
        assert row["selling_price"] == 399.00
        assert row["total_value"] == 1800.00

        # Also verify a SERVICE SalonProduct created directly appears under Service Products Stock
        await sp_service.create_salon_product(
            actor,
            SalonProductCreate(
                custom_product_name="Developer Lotion",
                custom_brand_name="Wella",
                price=520.00,
                product_type="SERVICE",
            ),
            salon_id=salon_id,
        )
        svc_stocks = await client.get(
            f"/api/v1/inventory/stocks?salon_id={salon_id}&product_type=SERVICE"
        )
        assert svc_stocks.status_code == 200
        svc_rows = svc_stocks.json()["data"]
        assert len(svc_rows) == 1
        assert svc_rows[0]["product_name"] == "Developer Lotion"
        assert svc_rows[0]["buying_price"] == 0.0
        assert svc_rows[0]["selling_price"] == 520.00


@pytest.mark.asyncio
async def test_edit_stock_item_updates_selling_and_service_products_preserves_stock_and_history(inventory_db, mock_plan_feature):
    salon, _ = inventory_db
    salon_id = str(salon.id)
    _as_actor("salon_owner", salon_id)
    tenant_context.set_tenant_id(salon_id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Seed 2 selling products + 1 service product
        p1 = (
            await client.post(
                f"/api/v1/inventory/purchase?salon_id={salon_id}",
                json={
                    "custom_product_name": "Volume Shampoo",
                    "custom_brand_name": "Tresemme",
                    "buying_price": 200.00,
                    "selling_price": 380.00,
                    "quantity": 25,
                    "category": "Shampoo",
                    "product_type": "SELLING",
                    "min_threshold": 5,
                },
            )
        ).json()["data"]

        p2 = (
            await client.post(
                f"/api/v1/inventory/purchase?salon_id={salon_id}",
                json={
                    "custom_product_name": "Volume Shampoo",
                    "custom_brand_name": "Dove",
                    "buying_price": 190.00,
                    "selling_price": 340.00,
                    "quantity": 12,
                    "category": "Shampoo",
                    "product_type": "SELLING",
                    "min_threshold": 4,
                },
            )
        ).json()["data"]

        p3 = (
            await client.post(
                f"/api/v1/inventory/purchase?salon_id={salon_id}",
                json={
                    "custom_product_name": "Color Cream",
                    "custom_brand_name": "Igora",
                    "buying_price": 280.00,
                    "selling_price": 450.00,
                    "quantity": 9,
                    "category": "Color",
                    "product_type": "SERVICE",
                    "min_threshold": 3,
                },
            )
        ).json()["data"]

        # Edit Selling product p1: rename product + change brand + update prices/category/threshold
        edit_sell = await client.put(
            f"/api/v1/inventory/stocks/{p1['id']}?salon_id={salon_id}",
            json={
                "product_name": "Repair Shampoo",
                "custom_brand_name": "Loreal Pro",
                "category": "Treatment",
                "product_type": "SELLING",
                "buying_price": 225.75,
                "selling_price": 425.50,
                "min_threshold": 8,
            },
        )
        assert edit_sell.status_code == 200, edit_sell.text
        edited_p1 = edit_sell.json()["data"]
        assert edited_p1["id"] == p1["id"]
        assert edited_p1["product_name"] == "Repair Shampoo"
        assert edited_p1["brand_name"] == "Loreal Pro"
        assert edited_p1["category"] == "Treatment"
        assert edited_p1["buying_price"] == 225.75
        assert edited_p1["selling_price"] == 425.50
        assert edited_p1["min_threshold"] == 8
        # Stock quantity must NOT change on edit!
        assert edited_p1["stock_quantity"] == 25
        assert edited_p1["total_value"] == 5643.75  # 25 * 225.75

        # Edit Service product p3
        edit_svc = await client.put(
            f"/api/v1/inventory/stocks/{p3['id']}?salon_id={salon_id}",
            json={
                "product_name": "Royal Color Cream",
                "brand_id": p3["brand_id"],
                "category": "Color",
                "product_type": "SERVICE",
                "buying_price": 300.00,
                "selling_price": 0.00,
                "min_threshold": 5,
            },
        )
        assert edit_svc.status_code == 200, edit_svc.text
        edited_p3 = edit_svc.json()["data"]
        assert edited_p3["product_name"] == "Royal Color Cream"
        assert edited_p3["buying_price"] == 300.00
        assert edited_p3["selling_price"] == 0.0
        assert edited_p3["stock_quantity"] == 9

        # Verify p2 (another product with original name) was NOT touched!
        sell_list = (
            await client.get(
                f"/api/v1/inventory/stocks?salon_id={salon_id}&product_type=SELLING"
            )
        ).json()["data"]
        by_id = {row["id"]: row for row in sell_list}
        assert len(by_id) == 2
        assert by_id[p2["id"]]["product_name"] == "Volume Shampoo"
        assert by_id[p2["id"]]["brand_name"] == "Dove"
        assert by_id[p2["id"]]["buying_price"] == 190.00
        assert by_id[p2["id"]]["selling_price"] == 340.00
        assert by_id[p2["id"]]["stock_quantity"] == 12
        assert by_id[p1["id"]]["product_name"] == "Repair Shampoo"
        assert by_id[p1["id"]]["buying_price"] == 225.75
        assert by_id[p1["id"]]["selling_price"] == 425.50
        assert by_id[p1["id"]]["stock_quantity"] == 25

        # Verify subsequent stock deduction on edited p1 works cleanly using migrated ledger
        deduct = await client.post(
            f"/api/v1/inventory/use?salon_id={salon_id}",
            json={"inventory_id": p1["id"], "quantity": 2, "type": "SALE"},
        )
        assert deduct.status_code == 200
        assert deduct.json()["data"]["stock_quantity"] == 23

        # Verify historical purchase transaction for p1 preserved original price=200.00
        txs = await InventoryTransaction.find(
            {"salon_id": salon_id, "reference_id": p1["id"], "type": "PURCHASE"}
        ).to_list()
        assert len(txs) == 1
        assert txs[0].price == 200.00
        assert txs[0].unit_cost == 200.00

        # Verify duplicate product+brand collision is rejected with 409
        dup_resp = await client.put(
            f"/api/v1/inventory/stocks/{p1['id']}?salon_id={salon_id}",
            json={
                "product_name": "Volume Shampoo",
                "brand_id": p2["brand_id"],
                "category": "Shampoo",
                "product_type": "SELLING",
                "buying_price": 195.00,
                "selling_price": 350.00,
                "min_threshold": 5,
            },
        )
        assert dup_resp.status_code == 409

        # Verify selling product validation rejects selling_price <= 0
        bad_price = await client.put(
            f"/api/v1/inventory/stocks/{p1['id']}?salon_id={salon_id}",
            json={
                "product_name": "Repair Shampoo",
                "custom_brand_name": "Loreal Pro",
                "category": "Treatment",
                "product_type": "SELLING",
                "buying_price": 225.75,
                "selling_price": 0,
                "min_threshold": 8,
            },
        )
        assert bad_price.status_code == 422


@pytest.mark.asyncio
async def test_edit_and_inventory_rbac_and_tenant_isolation(inventory_db, mock_plan_feature):
    salon, other_salon = inventory_db
    salon_id = str(salon.id)
    other_salon_id = str(other_salon.id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Seed item as salon_owner
        _as_actor("salon_owner", salon_id)
        tenant_context.set_tenant_id(salon_id)
        created = (
            await client.post(
                f"/api/v1/inventory/purchase?salon_id={salon_id}",
                json={
                    "custom_product_name": "Conditioner",
                    "buying_price": 150.0,
                    "selling_price": 300.0,
                    "quantity": 5,
                    "category": "Conditioner",
                    "product_type": "SELLING",
                    "min_threshold": 2,
                },
            )
        ).json()["data"]

        # salon_manager of same salon CAN edit
        _as_actor("salon_manager", salon_id)
        mgr_edit = await client.put(
            f"/api/v1/inventory/stocks/{created['id']}?salon_id={salon_id}",
            json={
                "product_name": "Conditioner",
                "category": "Conditioner",
                "product_type": "SELLING",
                "buying_price": 160.0,
                "selling_price": 320.0,
                "min_threshold": 2,
            },
        )
        assert mgr_edit.status_code == 200

        # employee CANNOT access/edit inventory
        _as_actor("employee", salon_id)
        emp_edit = await client.put(
            f"/api/v1/inventory/stocks/{created['id']}?salon_id={salon_id}",
            json={
                "product_name": "Conditioner",
                "category": "Conditioner",
                "product_type": "SELLING",
                "buying_price": 160.0,
                "selling_price": 320.0,
                "min_threshold": 2,
            },
        )
        assert emp_edit.status_code == 403

        # Cross-tenant access blocked for salon_manager
        _as_actor("salon_manager", other_salon_id)
        cross_edit = await client.put(
            f"/api/v1/inventory/stocks/{created['id']}?salon_id={salon_id}",
            json={
                "product_name": "Conditioner",
                "category": "Conditioner",
                "product_type": "SELLING",
                "buying_price": 160.0,
                "selling_price": 320.0,
                "min_threshold": 2,
            },
        )
        assert cross_edit.status_code == 403

        # super_admin CAN edit with valid salon_id
        _as_actor("super_admin", None)
        tenant_context.set_tenant_id("system")
        sa_edit = await client.put(
            f"/api/v1/inventory/stocks/{created['id']}?salon_id={salon_id}",
            json={
                "product_name": "Conditioner Pro",
                "category": "Conditioner",
                "product_type": "SELLING",
                "buying_price": 175.0,
                "selling_price": 350.0,
                "min_threshold": 3,
            },
        )
        assert sa_edit.status_code == 200
        assert sa_edit.json()["data"]["buying_price"] == 175.0
        assert sa_edit.json()["data"]["selling_price"] == 350.0


@pytest.mark.asyncio
async def test_deduct_and_restore_sold_product_workflow_intact(inventory_db):
    salon, _ = inventory_db
    salon_id = str(salon.id)
    actor = _as_actor("salon_owner", salon_id)
    tenant_context.set_tenant_id(salon_id)

    service = InventoryService()
    item = await service.record_purchase(
        actor=actor,
        salon_id=salon_id,
        product_id=None,
        custom_product_name="Daily Face Wash",
        brand_id=None,
        custom_brand_name="Cetaphil",
        buying_price=240.0,
        selling_price=420.0,
        quantity=10,
        category="Retail",
        min_threshold=3,
        product_type="SELLING",
    )
    assert item.stock_quantity == 10

    await service.deduct_sold_product(
        salon_id=salon_id,
        product_id=item.product_id,
        brand_id=item.brand_id,
        quantity=3,
        reference_id="appt-001",
    )
    stocks_after_sale = await service.list_stocks(salon_id, product_type="SELLING")
    assert stocks_after_sale[0].stock_quantity == 7
    assert stocks_after_sale[0].buying_price == 240.0
    assert stocks_after_sale[0].selling_price == 420.0

    await service.restore_sold_product(
        salon_id=salon_id,
        product_id=item.product_id,
        brand_id=item.brand_id,
        quantity=3,
        reference_id="appt-001",
        notes="Stock restored from cancelled appointment appt-001",
    )
    # Duplicate restore is idempotent
    await service.restore_sold_product(
        salon_id=salon_id,
        product_id=item.product_id,
        brand_id=item.brand_id,
        quantity=3,
        reference_id="appt-001",
        notes="Stock restored from cancelled appointment appt-001",
    )
    stocks_after_restore = await service.list_stocks(salon_id, product_type="SELLING")
    assert stocks_after_restore[0].stock_quantity == 10


@pytest.mark.asyncio
async def test_zero_buying_price_decimal_precision_type_conversion_and_unbranding(inventory_db, mock_plan_feature):
    salon, _ = inventory_db
    salon_id = str(salon.id)
    _as_actor("salon_owner", salon_id)
    tenant_context.set_tenant_id(salon_id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Zero buying price (promotional stock) with decimal selling price
        free_sell = await client.post(
            f"/api/v1/inventory/purchase?salon_id={salon_id}",
            json={
                "custom_product_name": "Promo Travel Serum",
                "custom_brand_name": "Olaplex",
                "buying_price": 0.0,
                "selling_price": 199.95,
                "quantity": 5,
                "category": "Retail",
                "product_type": "SELLING",
                "min_threshold": 1,
            },
        )
        assert free_sell.status_code == 201, free_sell.text
        assert free_sell.json()["data"]["buying_price"] == 0.0
        assert free_sell.json()["data"]["selling_price"] == 199.95

        # 2. Decimal precision: 19.99 * 3 = 59.97 (no IEEE 754 drift)
        dec_item = await client.post(
            f"/api/v1/inventory/purchase?salon_id={salon_id}",
            json={
                "custom_product_name": "Mini Comb",
                "custom_brand_name": "Vega",
                "buying_price": 19.99,
                "selling_price": 49.99,
                "quantity": 3,
                "category": "General",
                "product_type": "SELLING",
                "min_threshold": 1,
            },
        )
        assert dec_item.status_code == 201, dec_item.text
        dec_data = dec_item.json()["data"]
        assert dec_data["total_value"] == 59.97

        # 3. Convert SELLING -> SERVICE and clear brand to unbranded via Edit
        conv = await client.put(
            f"/api/v1/inventory/stocks/{dec_data['id']}?salon_id={salon_id}",
            json={
                "product_name": "Mini Comb",
                "brand_id": None,
                "custom_brand_name": None,
                "category": "General",
                "product_type": "SERVICE",
                "buying_price": 19.99,
                "selling_price": 0.0,
                "min_threshold": 1,
            },
        )
        assert conv.status_code == 200, conv.text
        conv_data = conv.json()["data"]
        assert conv_data["product_type"] == "SERVICE"
        assert conv_data["brand_id"] is None
        assert conv_data["brand_name"] is None
        assert conv_data["stock_quantity"] == 3

        # Verify it now appears ONLY under SERVICE stocks and NOT under SELLING stocks
        sell_rows = (
            await client.get(
                f"/api/v1/inventory/stocks?salon_id={salon_id}&product_type=SELLING"
            )
        ).json()["data"]
        assert all(row["id"] != dec_data["id"] for row in sell_rows)

        svc_rows = (
            await client.get(
                f"/api/v1/inventory/stocks?salon_id={salon_id}&product_type=SERVICE"
            )
        ).json()["data"]
        assert any(row["id"] == dec_data["id"] and row["stock_quantity"] == 3 for row in svc_rows)


@pytest.mark.asyncio
async def test_legacy_record_missing_product_type_and_empty_brand_id_compatibility(inventory_db, mock_plan_feature):
    salon, _ = inventory_db
    salon_id = str(salon.id)
    _as_actor("salon_owner", salon_id)
    tenant_context.set_tenant_id(salon_id)

    # Insert legacy SalonProduct + Product + ProductInventory + Transaction with brand_id=""
    prod = Product(tenant_id=salon_id, name="Legacy Toner", price=310.0)
    await prod.insert()
    sp = SalonProduct(
        tenant_id=salon_id,
        salon_id=salon_id,
        product_id=str(prod.id),
        brand_id="",
        price=310.0,
        status="ACTIVE",
        product_type="SELLING",
    )
    await sp.insert()
    inv = ProductInventory(
        tenant_id=salon_id,
        salon_id=salon_id,
        product_id=str(prod.id),
        brand_id="",
        product_name_snapshot="Legacy Toner",
        brand_name_snapshot=None,
        category="General",
        product_type="SELLING",
        stock_quantity=4,
        min_threshold=2,
        buying_price=145.0,
        selling_price=None,
        total_value=580.0,
    )
    await inv.insert()
    tx = InventoryTransaction(
        tenant_id=salon_id,
        salon_id=salon_id,
        product_id=str(prod.id),
        brand_id="",
        type="PURCHASE",
        transaction_type="PURCHASE",
        quantity=4,
        quantity_change=4,
        price=145.0,
        unit_cost=145.0,
    )
    await tx.insert()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        stocks = (
            await client.get(
                f"/api/v1/inventory/stocks?salon_id={salon_id}&product_type=SELLING"
            )
        ).json()["data"]
        assert len(stocks) == 1
        assert stocks[0]["buying_price"] == 145.0
        assert stocks[0]["selling_price"] == 310.0
        assert stocks[0]["stock_quantity"] == 4

