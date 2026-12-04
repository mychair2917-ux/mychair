import asyncio
import base64
import hashlib
import importlib.util
import sys
import types
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from beanie import init_beanie
from cryptography.fernet import Fernet
from fastapi import FastAPI
from mongomock_motor import AsyncMongoMockClient
from pymongo.errors import DuplicateKeyError

# Stub redis.asyncio and feature_lock only if running in minimal local Python 3.9 without redis
if importlib.util.find_spec("redis") is None:
    redis_mod = types.ModuleType("redis")
    redis_async_mod = types.ModuleType("redis.asyncio")
    redis_async_mod.Redis = MagicMock
    redis_async_mod.from_url = MagicMock()
    redis_mod.asyncio = redis_async_mod
    sys.modules.setdefault("redis", redis_mod)
    sys.modules.setdefault("redis.asyncio", redis_async_mod)

if sys.version_info < (3, 10):
    fl_mod = types.ModuleType("app.api.dependencies.feature_lock")
    fl_mod.require_feature_unlocked = lambda *args, **kwargs: (lambda: None)
    sys.modules.setdefault("app.api.dependencies.feature_lock", fl_mod)

from app.api.dependencies.auth import get_current_user  # noqa: E402
from app.api.v1.endpoints.whatsapp import router as whatsapp_router  # noqa: E402
from app.api.v1.endpoints.whatsapp_webhook import router as webhook_router  # noqa: E402
from app.core.config import Settings, settings  # noqa: E402
from app.models.customer import Customer  # noqa: E402
from app.models.salon import Salon  # noqa: E402
from app.models.salon_whatsapp_account import SalonWhatsAppAccount  # noqa: E402
from app.models.tenant import Tenant  # noqa: E402
from app.models.user import User  # noqa: E402
from app.models.whatsapp_message import WhatsAppMessageLog  # noqa: E402
from app.models.whatsapp_platform import (  # noqa: E402
    SalonWhatsAppTemplateConfig,
    WhatsAppConversationThread,
    WhatsAppMessageAttempt,
    WhatsAppNumberRegistration,
    WhatsAppProviderConfig,
    WhatsAppTemplate,
    WhatsAppUsageLedger,
    WhatsAppWebhookEvent,
)
from app.services.billing import BillingService  # noqa: E402
from app.services.whatsapp import WhatsAppService, whatsapp_service  # noqa: E402
from app.services.whatsapp.service import decrypt_provider_secret, encrypt_provider_secret  # noqa: E402
from app.utils.timezone import now_utc  # noqa: E402
from app.workers.tasks import process_whatsapp_message_job  # noqa: E402
from scripts.migrate_whatsapp_fast2sms import migrate_whatsapp_collections  # noqa: E402


TEST_MODELS = [
    Salon,
    Tenant,
    Customer,
    User,
    SalonWhatsAppAccount,
    WhatsAppMessageLog,
    WhatsAppProviderConfig,
    WhatsAppNumberRegistration,
    WhatsAppTemplate,
    SalonWhatsAppTemplateConfig,
    WhatsAppUsageLedger,
    WhatsAppWebhookEvent,
    WhatsAppMessageAttempt,
    WhatsAppConversationThread,
]


def _make_actor(role: str, tenant_id: str, user_id: str = "507f1f77bcf86cd799439099") -> User:
    u = MagicMock(spec=User)
    u.id = user_id
    u.role = role
    u.tenant_id = tenant_id
    u.is_active = True
    u.branch_id = None
    del u.salon_id
    return u


@pytest.fixture
async def db_env(monkeypatch):
    client = AsyncMongoMockClient()
    db = client["mychair_whatsapp_test"]
    await init_beanie(database=db, document_models=TEST_MODELS)

    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "fast2sms")
    monkeypatch.setattr(settings, "WHATSAPP_SENDER_MODE", "hybrid")
    monkeypatch.setattr(settings, "FAST2SMS_API_KEY", "test-fast2sms-secret-key")
    monkeypatch.setattr(settings, "FAST2SMS_WEBHOOK_SECRET", "whsec_fast2sms_test_123")
    monkeypatch.setattr(settings, "FAST2SMS_CENTRAL_PHONE_NUMBER", "919000000000")
    monkeypatch.setattr(settings, "FAST2SMS_CENTRAL_PHONE_NUMBER_ID", "central-phone-id-000")
    monkeypatch.setattr(settings, "FAST2SMS_CENTRAL_WABA_ID", "central-waba-000")
    monkeypatch.setattr(settings, "WHATSAPP_TEST_RECIPIENT_PHONE", "")

    prev_provider = whatsapp_service.provider
    whatsapp_service.provider = whatsapp_service.fast2sms_provider
    try:
        yield db
    finally:
        whatsapp_service.provider = prev_provider
        for m in TEST_MODELS:
            m._document_settings = None


def _build_test_app(actor_holder: dict) -> FastAPI:
    app = FastAPI()
    app.include_router(whatsapp_router, prefix="/api/v1/whatsapp")
    app.include_router(webhook_router, prefix="/api/v1/webhooks")

    async def _override_user():
        return actor_holder["user"]

    app.dependency_overrides[get_current_user] = _override_user
    # Bypass feature-lock PIN check in unit API tests
    for route in app.routes:
        for dep in getattr(route, "dependant", MagicMock(dependencies=[])).dependencies:
            if getattr(dep.call, "__name__", "") == "dependency" and "feature_lock" in str(getattr(dep.call, "__module__", "")):
                app.dependency_overrides[dep.call] = lambda: None
    return app


@pytest.mark.asyncio
async def test_multi_salon_connection_modes_sending_and_ledger_isolation(db_env):
    """
    Verifies Requirements 1, 2, 3, 4, 5, 6:
      - Salon A connects own API-only number
      - Salon B connects own Coexistence number (verified via Fast2SMS response)
      - Salon C and Salon D share MyChair's central number
      - All salons select correct sender, log separate usage ledger rows, and isolate data
    """
    salon_a = "salon-a-001"
    salon_b = "salon-b-002"
    salon_c = "salon-c-003"
    salon_d = "salon-d-004"

    # Seed central provider config & approved templates
    cfg = await whatsapp_service.get_or_create_provider_config()
    assert cfg is not None

    tpl_central = WhatsAppTemplate(
        tenant_id="platform",
        owner_scope="CENTRAL_PLATFORM",
        provider="fast2sms",
        waba_id="central-waba-000",
        phone_number_id="central-phone-id-000",
        provider_template_id="9001",
        template_name="central_bill_receipt",
        language="en",
        category="UTILITY",
        approval_status="APPROVED",
        var_count=2,
    )
    await tpl_central.insert()

    tpl_salon_a = WhatsAppTemplate(
        tenant_id=salon_a,
        salon_id=salon_a,
        owner_scope="SALON",
        provider="fast2sms",
        waba_id="waba-a",
        phone_number_id="phone-id-a",
        provider_template_id="1001",
        template_name="salon_a_bill",
        language="en",
        category="UTILITY",
        approval_status="APPROVED",
        var_count=2,
    )
    await tpl_salon_a.insert()

    tpl_salon_b = WhatsAppTemplate(
        tenant_id=salon_b,
        salon_id=salon_b,
        owner_scope="SALON",
        provider="fast2sms",
        waba_id="waba-b",
        phone_number_id="phone-id-b",
        provider_template_id="2001",
        template_name="salon_b_offer",
        language="en",
        category="MARKETING",
        approval_status="APPROVED",
        var_count=1,
    )
    await tpl_salon_b.insert()

    # Mock Fast2SMS number verification for Salon A (API_ONLY) and Salon B (COEXISTENCE)
    async def mock_fetch_numbers(api_key, phone_number_id=None):
        return {
            "success": True,
            "numbers": [
                {
                    "waba_id": "waba-a",
                    "phone_number_id": "phone-id-a",
                    "phone_number": "919111111111",
                    "verified_name": "Salon A Studio",
                    "name_status": "APPROVED",
                    "quality_rating": "GREEN",
                    "messaging_limit": "TIER_10K",
                    "platform_type": "CLOUD_API",
                    "connection_status": "CONNECTED",
                    "fast2sms_sender_id": "f2s-sender-a",
                    "raw": {},
                },
                {
                    "waba_id": "waba-b",
                    "phone_number_id": "phone-id-b",
                    "phone_number": "919222222222",
                    "verified_name": "Salon B Luxe",
                    "name_status": "APPROVED",
                    "quality_rating": "GREEN",
                    "messaging_limit": "TIER_10K",
                    "platform_type": "COEXISTENCE_SMB",
                    "connection_status": "CONNECTED",
                    "fast2sms_sender_id": "f2s-sender-b",
                    "raw": {},
                },
            ],
        }

    with patch.object(whatsapp_service.fast2sms_provider, "fetch_numbers", side_effect=mock_fetch_numbers):
        acc_a = await whatsapp_service.configure_salon_connection(
            salon_id=salon_a,
            tenant_id=salon_a,
            connection_mode="OWN_NUMBER",
            connection_type="API_ONLY",
            phone_number="+919111111111",
            phone_number_id="phone-id-a",
        )
        assert acc_a.status == "CONNECTED"
        assert acc_a.connection_mode == "OWN_NUMBER"
        assert acc_a.connection_type == "API_ONLY"
        assert acc_a.fast2sms_sender_id == "f2s-sender-a"

        acc_b = await whatsapp_service.configure_salon_connection(
            salon_id=salon_b,
            tenant_id=salon_b,
            connection_mode="OWN_NUMBER",
            connection_type="COEXISTENCE",
            phone_number="+919222222222",
            phone_number_id="phone-id-b",
        )
        assert acc_b.status == "CONNECTED"
        assert acc_b.connection_mode == "OWN_NUMBER"
        assert acc_b.connection_type == "COEXISTENCE"
        assert acc_b.coexistence_eligible is True
        assert acc_b.coexistence_status == "CONNECTED"

        # Prevent Salon C from claiming Salon A's phone_number_id
        with pytest.raises(ValueError, match="already connected to another salon"):
            await whatsapp_service.configure_salon_connection(
                salon_id=salon_c,
                tenant_id=salon_c,
                connection_mode="OWN_NUMBER",
                connection_type="API_ONLY",
                phone_number="+919111111111",
                phone_number_id="phone-id-a",
            )

    acc_c = await whatsapp_service.configure_salon_connection(
        salon_id=salon_c,
        tenant_id=salon_c,
        connection_mode="MYCHAIR_NUMBER",
    )
    assert acc_c.connection_mode == "MYCHAIR_NUMBER"
    assert acc_c.connection_type == "SHARED_CENTRAL"
    assert acc_c.status == "CONNECTED"

    acc_d = await whatsapp_service.configure_salon_connection(
        salon_id=salon_d,
        tenant_id=salon_d,
        connection_mode="MYCHAIR_NUMBER",
    )
    assert acc_d.connection_mode == "MYCHAIR_NUMBER"

    # Send messages from A, B, C, and D and capture exact Fast2SMS payloads
    sent_payloads = []
    req_counter = {"n": 0}

    async def fake_post(url, json=None, headers=None, params=None):
        req_counter["n"] += 1
        sent_payloads.append({"url": url, "json": json, "headers": headers})
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "status": True,
            "message": "Message sent successfully",
            "request_id": f"req-{req_counter['n']}",
        }
        return resp

    with patch("httpx.AsyncClient.post", side_effect=fake_post):
        log_a = await whatsapp_service.send_template_message(
            salon_id=salon_a,
            customer_id="cust-a",
            recipient_phone="9876500001",
            message_type="BILL_RECEIPT",
            template_name="salon_a_bill",
            template_variables={"1": "Aarav", "2": "500"},
            reference_type="BILL",
            reference_id="bill-a-1",
        )
        log_b = await whatsapp_service.send_template_message(
            salon_id=salon_b,
            customer_id="cust-b",
            recipient_phone="9876500002",
            message_type="OFFER_MARKETING",
            template_name="salon_b_offer",
            template_variables={"1": "20% OFF"},
            reference_type="CAMPAIGN",
            reference_id="camp-b-1",
        )
        log_c = await whatsapp_service.send_template_message(
            salon_id=salon_c,
            customer_id="cust-c",
            recipient_phone="9876500003",
            message_type="BILL_RECEIPT",
            template_name="central_bill_receipt",
            template_variables={"1": "Meera", "2": "900"},
            reference_type="BILL",
            reference_id="bill-c-1",
        )
        log_d = await whatsapp_service.send_template_message(
            salon_id=salon_d,
            customer_id="cust-d",
            recipient_phone="9876500004",
            message_type="BILL_RECEIPT",
            template_name="central_bill_receipt",
            template_variables={"1": "Kiran", "2": "1200"},
            reference_type="BILL",
            reference_id="bill-d-1",
        )

    assert len(sent_payloads) == 4
    assert sent_payloads[0]["json"]["phone_number_id"] == "phone-id-a"
    assert sent_payloads[0]["json"]["message_id"] == "1001"
    assert sent_payloads[1]["json"]["phone_number_id"] == "phone-id-b"
    assert sent_payloads[1]["json"]["message_id"] == "2001"
    assert sent_payloads[2]["json"]["phone_number_id"] == "central-phone-id-000"
    assert sent_payloads[2]["json"]["message_id"] == "9001"
    assert sent_payloads[3]["json"]["phone_number_id"] == "central-phone-id-000"
    assert sent_payloads[3]["json"]["message_id"] == "9001"

    assert log_a.sender_type == "SALON"
    assert log_a.connection_mode == "OWN_NUMBER"
    assert log_b.sender_type == "SALON"
    assert log_c.sender_type == "PLATFORM"
    assert log_c.connection_mode == "MYCHAIR_NUMBER"
    assert log_d.sender_type == "PLATFORM"

    # Verify separate usage ledger summaries
    sum_a = await whatsapp_service.get_salon_usage_summary(salon_a)
    sum_b = await whatsapp_service.get_salon_usage_summary(salon_b)
    sum_c = await whatsapp_service.get_salon_usage_summary(salon_c)
    sum_d = await whatsapp_service.get_salon_usage_summary(salon_d)

    assert sum_a["sent_messages"] == 1
    assert sum_a["by_connection_mode"]["OWN_NUMBER"]["count"] == 1
    assert sum_a["estimated_cost"] == pytest.approx(0.12)

    assert sum_b["sent_messages"] == 1
    assert sum_b["by_category"]["MARKETING"]["count"] == 1
    assert sum_b["estimated_cost"] == pytest.approx(0.80)

    assert sum_c["sent_messages"] == 1
    assert sum_c["by_connection_mode"]["MYCHAIR_NUMBER"]["count"] == 1
    assert sum_c["estimated_cost"] == pytest.approx(0.12)

    assert sum_d["sent_messages"] == 1
    assert sum_d["by_connection_mode"]["MYCHAIR_NUMBER"]["count"] == 1

    # Admin platform overview reflects all 4 salons distinctly
    admin_overview = await whatsapp_service.get_admin_usage_overview()
    assert admin_overview["overall"]["sent_messages"] == 4
    assert len(admin_overview["salons"]) == 4


@pytest.mark.asyncio
async def test_coexistence_honesty_never_claims_connected_unverified(db_env):
    """Coexistence must NOT be marked CONNECTED unless Fast2SMS actually confirms coexistence pairing."""
    async def mock_cloud_only(api_key, phone_number_id=None):
        return {
            "success": True,
            "numbers": [
                {
                    "waba_id": "waba-x",
                    "phone_number_id": "phone-id-x",
                    "phone_number": "919333333333",
                    "verified_name": "Salon X",
                    "name_status": "APPROVED",
                    "platform_type": "CLOUD_API",
                    "connection_status": "CONNECTED",
                    "raw": {},
                }
            ],
        }

    with patch.object(whatsapp_service.fast2sms_provider, "fetch_numbers", side_effect=mock_cloud_only):
        acc = await whatsapp_service.configure_salon_connection(
            salon_id="salon-x",
            tenant_id="salon-x",
            connection_mode="OWN_NUMBER",
            connection_type="COEXISTENCE",
            phone_number="+919333333333",
            phone_number_id="phone-id-x",
        )
    assert acc.status != "CONNECTED"
    assert acc.coexistence_eligible is False
    assert acc.coexistence_status == "VERIFICATION_REQUIRED"


@pytest.mark.asyncio
async def test_incoming_reply_routing_and_duplicate_webhooks(db_env):
    """
    Verifies Requirements 7, 8 (duplicate webhooks & safe routing):
      - Duplicate delivery webhooks do NOT duplicate WhatsAppUsageLedger entries
      - Own-number incoming reply routes by phone_number_id
      - Shared-number incoming reply with unique thread routes to Salon C
      - Shared-number incoming reply when Salon C & Salon D both messaged same customer is quarantined as UNASSIGNED
      - Super Admin can manually resolve UNASSIGNED message
    """
    salon_a = "salon-route-a"
    salon_c = "salon-route-c"
    salon_d = "salon-route-d"

    await whatsapp_service.connect_salon_waba(
        salon_id=salon_a,
        tenant_id=salon_a,
        waba_id="waba-ra",
        phone_number_id="phone-ra",
        business_phone_number="919444444444",
        display_name="Salon RA",
        access_token="test-fast2sms-secret-key",
        provider="fast2sms",
    )
    await whatsapp_service.configure_salon_connection(salon_c, salon_c, "MYCHAIR_NUMBER")
    await whatsapp_service.configure_salon_connection(salon_d, salon_d, "MYCHAIR_NUMBER")

    async def fake_post(url, json=None, headers=None, params=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"status": True, "request_id": f"req-{json.get('udf2')}-{json.get('numbers')}"}
        return resp

    with patch("httpx.AsyncClient.post", side_effect=fake_post):
        log_c = await whatsapp_service.send_template_message(
            salon_id=salon_c,
            customer_id="cust-rc",
            recipient_phone="9876511111",
            message_type="BILL_RECEIPT",
            template_name="9001",
        )
        # Send from both C and D to shared customer 9876522222
        await whatsapp_service.send_template_message(
            salon_id=salon_c,
            customer_id="cust-shared-1",
            recipient_phone="9876522222",
            message_type="BILL_RECEIPT",
            template_name="9001",
        )
        await whatsapp_service.send_template_message(
            salon_id=salon_d,
            customer_id="cust-shared-2",
            recipient_phone="9876522222",
            message_type="BILL_RECEIPT",
            template_name="9001",
        )

    # 1. Duplicate delivery webhook for log_c
    delivered_wh = {
        "webhook_type": "status_update",
        "event": "delivered",
        "request_id": log_c.provider_request_id,
        "message_id": "wamid.fast2sms.c1",
        "recipient": "919876511111",
        "phone_number_id": "central-phone-id-000",
        "actual_cost": 0.11,
        "timestamp": "1770000100",
    }
    u1 = await whatsapp_service.process_webhook_payload(delivered_wh)
    u2 = await whatsapp_service.process_webhook_payload(delivered_wh)  # Duplicate!
    assert u1 == 1
    assert u2 == 0

    ledger_rows = await WhatsAppUsageLedger.find({"salon_id": salon_c, "message_id": str(log_c.id)}).to_list()
    assert len(ledger_rows) == 1
    assert ledger_rows[0].provider_status == "DELIVERED"
    assert ledger_rows[0].actual_cost == pytest.approx(0.11)

    # 2. Own-number inbound reply -> Salon A
    await whatsapp_service.process_webhook_payload(
        {
            "webhook_type": "incoming_message",
            "from": "919876599999",
            "message_type": "text",
            "body": "Hi Salon A",
            "message_id": "wamid.in.own.1",
            "phone_number_id": "phone-ra",
            "timestamp": "1770000200",
        }
    )
    own_in = await WhatsAppMessageLog.find_one({"wamid": "wamid.in.own.1"})
    assert own_in is not None
    assert own_in.salon_id == salon_a
    assert own_in.routing_status == "ASSIGNED"

    # 3. Shared-number inbound reply with unique outbound thread -> Salon C
    await whatsapp_service.process_webhook_payload(
        {
            "webhook_type": "incoming_message",
            "from": "919876511111",
            "message_type": "text",
            "body": "Thanks for the bill!",
            "message_id": "wamid.in.shared.unique",
            "phone_number_id": "central-phone-id-000",
            "timestamp": "1770000300",
        }
    )
    shared_unique_in = await WhatsAppMessageLog.find_one({"wamid": "wamid.in.shared.unique"})
    assert shared_unique_in is not None
    assert shared_unique_in.salon_id == salon_c
    assert shared_unique_in.routing_status == "ASSIGNED"

    # 4. Shared-number ambiguous inbound reply (customer contacted by both C and D) -> UNASSIGNED
    await whatsapp_service.process_webhook_payload(
        {
            "webhook_type": "incoming_message",
            "from": "919876522222",
            "message_type": "text",
            "body": "What are your timings?",
            "message_id": "wamid.in.shared.ambig",
            "phone_number_id": "central-phone-id-000",
            "timestamp": "1770000400",
        }
    )
    ambig_in = await WhatsAppMessageLog.find_one({"wamid": "wamid.in.shared.ambig"})
    assert ambig_in is not None
    assert ambig_in.salon_id == "UNASSIGNED"
    assert ambig_in.routing_status == "UNASSIGNED"
    assert ambig_in.routing_reason == "AMBIGUOUS_MULTI_SALON_THREAD"

    # Manual Super Admin resolution assigns to Salon D safely
    resolved = await whatsapp_service.assign_unassigned_incoming_message(str(ambig_in.id), target_salon_id=salon_d)
    assert resolved.salon_id == salon_d
    assert resolved.routing_status == "MANUALLY_ASSIGNED"


@pytest.mark.asyncio
async def test_failure_handling_and_controlled_retries(db_env):
    """
    Verifies Requirement 9:
      - Unapproved template blocked before API call
      - Disconnected OWN_NUMBER fails safely without falling back to central number
      - Insufficient wallet balance marked non-billable and non-retryable
      - Transient timeout retries cleanly using SAME log & SAME ledger (no duplicates!)
      - Failed status webhook marks ledger non-billable
    """
    salon_id = "salon-fail-001"
    await whatsapp_service.configure_salon_connection(salon_id, salon_id, "MYCHAIR_NUMBER")

    pending_tpl = WhatsAppTemplate(
        tenant_id="platform",
        owner_scope="CENTRAL_PLATFORM",
        provider="fast2sms",
        provider_template_id="9991",
        template_name="unapproved_promo",
        category="MARKETING",
        approval_status="PENDING",
    )
    await pending_tpl.insert()

    approved_tpl = WhatsAppTemplate(
        tenant_id="platform",
        owner_scope="CENTRAL_PLATFORM",
        provider="fast2sms",
        provider_template_id="9992",
        template_name="approved_receipt",
        category="UTILITY",
        approval_status="APPROVED",
    )
    await approved_tpl.insert()

    # 1. Unapproved template blocked before HTTP call
    with patch("httpx.AsyncClient.post") as mock_post:
        bad_tpl_log = await whatsapp_service.send_template_message(
            salon_id=salon_id,
            customer_id="c1",
            recipient_phone="9876543210",
            message_type="OFFER_MARKETING",
            template_name="unapproved_promo",
        )
        mock_post.assert_not_called()
        assert bad_tpl_log.status == "FAILED"
        assert bad_tpl_log.error_code == "UNAPPROVED_TEMPLATE"

    # 2. Insufficient wallet balance
    async def low_bal_post(url, json=None, headers=None, params=None):
        r = MagicMock()
        r.status_code = 400
        r.json.return_value = {"return": False, "message": "You don't have sufficient wallet balance"}
        return r

    with patch("httpx.AsyncClient.post", side_effect=low_bal_post):
        bal_log = await whatsapp_service.send_template_message(
            salon_id=salon_id,
            customer_id="c2",
            recipient_phone="9876543211",
            message_type="BILL_RECEIPT",
            template_name="approved_receipt",
        )
        assert bal_log.status == "FAILED"
        assert bal_log.error_code == "INSUFFICIENT_BALANCE"

    # 3. Transient timeout followed by success -> controlled retry creates 1 log + 1 ledger + 2 attempts
    call_count = {"n": 0}

    async def flaky_post(url, json=None, headers=None, params=None):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise httpx.ReadTimeout("timed out")
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = {"status": True, "request_id": "req-retry-ok"}
        return r

    with patch("httpx.AsyncClient.post", side_effect=flaky_post):
        retry_log = await whatsapp_service.send_template_message(
            salon_id=salon_id,
            customer_id="c3",
            recipient_phone="9876543212",
            message_type="BILL_RECEIPT",
            template_name="approved_receipt",
            idempotency_key="idem-retry-1",
            max_retries=2,
        )
    assert call_count["n"] == 2
    assert retry_log.status == "SENT"
    assert retry_log.retry_count == 1
    assert await WhatsAppUsageLedger.find({"message_id": str(retry_log.id)}).count() == 1
    assert await WhatsAppMessageAttempt.find({"message_id": str(retry_log.id)}).count() == 2

    # Failed delivery webhook marks ledger failed & non-billable
    await whatsapp_service.process_webhook_payload(
        {
            "webhook_type": "status_update",
            "event": "failed",
            "request_id": "req-retry-ok",
            "error_code": "131026",
            "error_message": "Recipient unavailable",
            "timestamp": "1770000500",
        }
    )
    summary = await whatsapp_service.get_salon_usage_summary(salon_id)
    assert summary["delivered_messages"] == 0
    assert summary["failed_messages"] == 3
    assert summary["estimated_cost"] == 0.0

    # 4. Disconnected OWN_NUMBER never falls back to central number
    acc = await whatsapp_service.get_salon_account(salon_id)
    acc.connection_mode = "OWN_NUMBER"
    acc.status = "DISCONNECTED"
    await acc.save()

    with patch("httpx.AsyncClient.post") as mock_post:
        disc_log = await whatsapp_service.send_template_message(
            salon_id=salon_id,
            customer_id="c4",
            recipient_phone="9876543213",
            message_type="BILL_RECEIPT",
            template_name="approved_receipt",
        )
        mock_post.assert_not_called()
        assert disc_log.status == "FAILED"
        assert disc_log.error_code == "DISCONNECTED_NUMBER"


@pytest.mark.asyncio
async def test_api_security_tenant_isolation_and_webhook_secret(db_env):
    """
    Verifies Requirements 8, 10, 11:
      - Salon A owner cannot access Salon B's status, messages, usage, or templates (403)
      - Employee role cannot access salon WhatsApp settings (403)
      - Salon owner cannot access /whatsapp/admin/* endpoints (403)
      - Secrets (API key, webhook secret) are NEVER returned in API responses
      - Webhook rejects missing/wrong webhook_secret_key (403)
    """
    holder = {"user": _make_actor("super_admin", "system")}
    app = _build_test_app(holder)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Super Admin sets encrypted Fast2SMS credentials
        put_cfg = await client.put(
            "/api/v1/whatsapp/admin/provider-config",
            json={
                "provider": "fast2sms",
                "central_phone_number": "+919000000000",
                "central_phone_number_id": "central-phone-id-000",
                "api_key": "SUPER_SECRET_F2S_KEY",
                "webhook_secret": "SUPER_SECRET_WH_KEY",
            },
        )
        assert put_cfg.status_code == 200
        assert "SUPER_SECRET_F2S_KEY" not in put_cfg.text
        assert "SUPER_SECRET_WH_KEY" not in put_cfg.text

        get_cfg = await client.get("/api/v1/whatsapp/admin/provider-config")
        assert get_cfg.status_code == 200
        assert get_cfg.json()["data"]["has_api_key"] is True
        assert "SUPER_SECRET_F2S_KEY" not in get_cfg.text
        assert "SUPER_SECRET_WH_KEY" not in get_cfg.text

        # Switch actor to Salon A Owner
        holder["user"] = _make_actor("salon_owner", "salon-sec-a")

        # Cross-salon access to Salon B -> 403
        for method, path in [
            ("GET", "/api/v1/whatsapp/status?salon_id=salon-sec-b"),
            ("GET", "/api/v1/whatsapp/messages?salon_id=salon-sec-b"),
            ("GET", "/api/v1/whatsapp/usage/summary?salon_id=salon-sec-b"),
            ("GET", "/api/v1/whatsapp/templates?salon_id=salon-sec-b"),
            ("GET", "/api/v1/whatsapp/conversations?salon_id=salon-sec-b"),
        ]:
            resp = await client.request(method, path)
            assert resp.status_code == 403, f"Expected 403 for {method} {path}, got {resp.status_code}"

        # Non-super-admin hitting admin endpoint -> 403
        admin_resp = await client.get("/api/v1/whatsapp/admin/usage/overview")
        assert admin_resp.status_code == 403

        # Employee hitting own salon WhatsApp settings -> 403
        holder["user"] = _make_actor("employee", "salon-sec-a")
        emp_resp = await client.get("/api/v1/whatsapp/status?salon_id=salon-sec-a")
        assert emp_resp.status_code == 403

        # Webhook secret enforcement
        bad_wh = await client.post(
            "/api/v1/webhooks/fast2sms",
            json={"webhook_type": "status_update", "event": "delivered", "request_id": "x"},
            headers={"webhook_secret_key": "WRONG_SECRET"},
        )
        assert bad_wh.status_code == 403

        ok_wh = await client.post(
            "/api/v1/webhooks/fast2sms",
            json={"webhook_type": "status_update", "event": "delivered", "request_id": "unknown-id"},
            headers={"webhook_secret_key": "SUPER_SECRET_WH_KEY"},
        )
        assert ok_wh.status_code == 200


@pytest.mark.asyncio
async def test_idempotent_migration_preserves_legacy_records(db_env):
    """Verifies migration script preserves existing data and backfills new fields idempotently."""
    legacy_acc = SalonWhatsAppAccount(
        tenant_id="legacy-t1",
        salon_id="legacy-s1",
        waba_id="legacy-waba",
        phone_number_id="legacy-pid",
        business_phone_number="919888888888",
        status="CONNECTED",
        connection_status="ACTIVE",
    )
    await legacy_acc.insert()
    # Remove new field to simulate pre-migration document in MongoDB
    await SalonWhatsAppAccount.get_pymongo_collection().update_one(
        {"_id": legacy_acc.id},
        {"$unset": {"connection_mode": "", "connection_type": "", "provider": ""}},
    )

    summary1 = await migrate_whatsapp_collections()
    summary2 = await migrate_whatsapp_collections()

    assert summary1["accounts_own_backfilled"] == 1
    assert summary1["number_registrations_created"] == 1
    assert summary2["accounts_own_backfilled"] == 0
    assert summary2["number_registrations_created"] == 0

    reloaded = await SalonWhatsAppAccount.find_one({"salon_id": "legacy-s1"})
    assert reloaded is not None
    assert reloaded.connection_mode == "OWN_NUMBER"
    assert reloaded.waba_id == "legacy-waba"


@pytest.mark.asyncio
async def test_webhook_fail_closed_in_production_and_unknown_payload_handling(db_env, monkeypatch):
    """
    Priority 1 & 2:
      - Missing Fast2SMS webhook secret in production fails closed (403)
      - Invalid webhook secret fails (403)
      - Unknown Fast2SMS webhook payload returns 200 without fake status updates and records IGNORED_UNKNOWN
    """
    holder = {"user": _make_actor("salon_owner", "salon-wh-1")}
    app = _build_test_app(holder)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Missing webhook secret in production -> 403
        monkeypatch.setattr(settings, "ENV", "production")
        monkeypatch.setattr(settings, "WHATSAPP_CREDENTIALS_KEY", Fernet.generate_key().decode("ascii"))
        monkeypatch.setattr(settings, "FAST2SMS_WEBHOOK_SECRET", "")
        cfg = await whatsapp_service.get_or_create_provider_config()
        cfg.credentials_encrypted = {"api_key": encrypt_provider_secret("k")}
        await cfg.save()

        resp_missing = await client.post(
            "/api/v1/webhooks/fast2sms",
            json={"event": "delivered", "request_id": "req-1"},
        )
        assert resp_missing.status_code == 403

        # Restore webhook secret, wrong secret -> 403
        monkeypatch.setattr(settings, "FAST2SMS_WEBHOOK_SECRET", "prod-wh-secret")
        resp_invalid = await client.post(
            "/api/v1/webhooks/fast2sms",
            json={"event": "delivered", "request_id": "req-1"},
            headers={"webhook_secret_key": "wrong-secret"},
        )
        assert resp_invalid.status_code == 403

        # Unknown payload with valid secret -> 200, updated=0, IGNORED_UNKNOWN
        resp_unknown = await client.post(
            "/api/v1/webhooks/fast2sms",
            json={"some_unrecognized_field": "xyz", "event": "heartbeat_ping"},
            headers={"webhook_secret_key": "prod-wh-secret"},
        )
        assert resp_unknown.status_code == 200
        assert resp_unknown.json()["updated"] == 0

        events = await WhatsAppWebhookEvent.find({"processing_status": "IGNORED_UNKNOWN"}).to_list()
        assert len(events) == 1


@pytest.mark.asyncio
async def test_fast2sms_organic_received_event_and_recipient_phone_number_id(db_env):
    """
    Priority 2:
      - Fast2SMS webhook with event="received" (no webhook_type) and recipient_phone_number_id (no UDFs)
        routes cleanly when one salon has messaged the customer, and quarantines UNASSIGNED when ambiguous.
    """
    salon_c = "salon-org-c"
    salon_d = "salon-org-d"
    await whatsapp_service.configure_salon_connection(salon_c, salon_c, "MYCHAIR_NUMBER")
    await whatsapp_service.configure_salon_connection(salon_d, salon_d, "MYCHAIR_NUMBER")

    tpl = WhatsAppTemplate(
        tenant_id="platform",
        owner_scope="CENTRAL_PLATFORM",
        provider="fast2sms",
        phone_number_id="central-phone-id-000",
        provider_template_id="9100",
        template_name="central_tpl",
        category="UTILITY",
        approval_status="APPROVED",
    )
    await tpl.insert()

    async def fake_post(url, json=None, headers=None, params=None):
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = {"status": True, "request_id": f"req-{json.get('numbers')}-{json.get('udf2')}"}
        return r

    with patch("httpx.AsyncClient.post", side_effect=fake_post):
        await whatsapp_service.send_template_message(
            salon_id=salon_c,
            customer_id="cust-c-uniq",
            recipient_phone="9811111111",
            message_type="BILL_RECEIPT",
            template_name="central_tpl",
        )
        # Ambiguous customer contacted by both C and D
        await whatsapp_service.send_template_message(
            salon_id=salon_c,
            customer_id="cust-c-ambig",
            recipient_phone="9822222222",
            message_type="BILL_RECEIPT",
            template_name="central_tpl",
        )
        await whatsapp_service.send_template_message(
            salon_id=salon_d,
            customer_id="cust-d-ambig",
            recipient_phone="9822222222",
            message_type="BILL_RECEIPT",
            template_name="central_tpl",
        )

    # Organic reply with event="received" + recipient_phone_number_id and NO UDF fields -> Salon C
    updated_u = await whatsapp_service.process_webhook_payload(
        {
            "event": "received",
            "from": "919811111111",
            "recipient_phone_number_id": "central-phone-id-000",
            "message_id": "wamid.fast2sms.received.1",
            "text": "Yes confirmed",
            "timestamp": "1770001000",
        }
    )
    assert updated_u == 1
    in_uniq = await WhatsAppMessageLog.find_one({"wamid": "wamid.fast2sms.received.1"})
    assert in_uniq is not None
    assert in_uniq.direction == "INBOUND"
    assert in_uniq.salon_id == salon_c
    assert in_uniq.routing_status == "ASSIGNED"

    # Organic reply from ambiguous customer without UDF -> UNASSIGNED
    updated_a = await whatsapp_service.process_webhook_payload(
        {
            "event": "received",
            "from": "919822222222",
            "recipient_phone_number_id": "central-phone-id-000",
            "message_id": "wamid.fast2sms.received.2",
            "text": "See you at 5",
            "timestamp": "1770001001",
        }
    )
    assert updated_a == 1
    in_ambig = await WhatsAppMessageLog.find_one({"wamid": "wamid.fast2sms.received.2"})
    assert in_ambig is not None
    assert in_ambig.salon_id == "UNASSIGNED"
    assert in_ambig.routing_status == "UNASSIGNED"


@pytest.mark.asyncio
async def test_branch_manager_cross_branch_isolation_and_trusted_context_resolution(db_env):
    """
    Priority 1:
      - Branch manager (role='salon_manager', branch_id='branch-1', tenant_id='tenant-org')
        cannot access another branch or parent tenant WhatsApp resources (403)
      - Omitting salon_id resolves from trusted authenticated user context -> 200
    """
    manager = _make_actor("salon_manager", "tenant-org", user_id="507f1f77bcf86cd799439101")
    manager.branch_id = "branch-1"
    holder = {"user": manager}
    app = _build_test_app(holder)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Cross-branch or parent tenant override -> 403
        for target in ("branch-2", "tenant-org"):
            r1 = await client.get(f"/api/v1/whatsapp/status?salon_id={target}")
            r2 = await client.get(f"/api/v1/whatsapp/messages?salon_id={target}")
            r3 = await client.get(f"/api/v1/whatsapp/usage/summary?salon_id={target}")
            assert r1.status_code == 403
            assert r2.status_code == 403
            assert r3.status_code == 403

        # Assigned branch-1 succeeds AND omitted salon_id resolves to branch-1
        ok_explicit = await client.get("/api/v1/whatsapp/status?salon_id=branch-1")
        assert ok_explicit.status_code == 200
        assert ok_explicit.json()["data"]["salon_id"] == "branch-1"

        ok_inferred = await client.get("/api/v1/whatsapp/status")
        assert ok_inferred.status_code == 200
        assert ok_inferred.json()["data"]["salon_id"] == "branch-1"

        ok_usage = await client.get("/api/v1/whatsapp/usage/summary")
        assert ok_usage.status_code == 200


@pytest.mark.asyncio
async def test_duplicate_phone_number_id_connections_and_unique_indexes(db_env):
    """
    Priority 3:
      - Duplicate phone_number_id rejected with 409 on both PUT /connection and POST /connect
      - WhatsAppNumberRegistration unique index rejects second active OWN registration
      - WhatsAppUsageLedger unique index rejects duplicate message_id
      - Concurrent duplicate webhooks process exactly once
    """
    salon_a = "salon-dup-a"
    salon_b = "salon-dup-b"

    async def mock_fetch_numbers(api_key, phone_number_id=None):
        return {
            "success": True,
            "numbers": [
                {
                    "waba_id": "waba-dup",
                    "phone_number_id": "pid-shared-own",
                    "phone_number": "919555555555",
                    "verified_name": "Salon Dup",
                    "name_status": "APPROVED",
                    "platform_type": "CLOUD_API",
                    "connection_status": "CONNECTED",
                    "raw": {},
                }
            ],
        }

    holder = {"user": _make_actor("salon_owner", salon_a)}
    app = _build_test_app(holder)

    with patch.object(whatsapp_service.fast2sms_provider, "fetch_numbers", side_effect=mock_fetch_numbers):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            ok = await client.put(
                "/api/v1/whatsapp/connection",
                json={
                    "connection_mode": "OWN_NUMBER",
                    "connection_type": "API_ONLY",
                    "phone_number": "+919555555555",
                    "phone_number_id": "pid-shared-own",
                    "waba_id": "waba-dup",
                },
            )
            assert ok.status_code == 200

            holder["user"] = _make_actor("salon_owner", salon_b)
            conflict_put = await client.put(
                "/api/v1/whatsapp/connection",
                json={
                    "connection_mode": "OWN_NUMBER",
                    "connection_type": "API_ONLY",
                    "phone_number": "+919555555555",
                    "phone_number_id": "pid-shared-own",
                },
            )
            assert conflict_put.status_code == 409

            conflict_legacy = await client.post(
                "/api/v1/whatsapp/connect",
                json={
                    "waba_id": "waba-dup",
                    "phone_number_id": "pid-shared-own",
                    "business_phone_number": "+919555555555",
                    "display_name": "Salon B Hijack",
                    "access_token": "tok",
                },
            )
            assert conflict_legacy.status_code == 409

    # DB-level unique index enforcement
    with pytest.raises(DuplicateKeyError):
        dup_reg = WhatsAppNumberRegistration(
            tenant_id=salon_b,
            salon_id=salon_b,
            owner_scope="SALON",
            connection_type="API_ONLY",
            phone_number="919555555555",
            phone_number_id="pid-shared-own",
            active_own_number_key="OWN:pid-shared-own",
        )
        await dup_reg.insert()

    # Usage ledger unique index + concurrent webhook safety
    await WhatsAppUsageLedger(
        tenant_id=salon_a,
        salon_id=salon_a,
        message_id="msg-uniq-1",
        provider_message_id="wamid-conc-1",
        recipient_number="919876543210",
        provider_status="SENT",
        billable=True,
    ).insert()

    with pytest.raises(DuplicateKeyError):
        await WhatsAppUsageLedger(
            tenant_id=salon_a,
            salon_id=salon_a,
            message_id="msg-uniq-1",
            recipient_number="919876543210",
            provider_status="DELIVERED",
            billable=True,
        ).insert()

    log = WhatsAppMessageLog(
        tenant_id=salon_a,
        salon_id=salon_a,
        customer_id="c-conc",
        phone_number="919876543210",
        provider="fast2sms",
        connection_mode="OWN_NUMBER",
        message_type="BILL_RECEIPT",
        status="SENT",
        provider_request_id="req-conc-1",
    )
    await log.insert()

    concurrent_wh = {
        "webhook_type": "status_update",
        "event": "delivered",
        "request_id": "req-conc-1",
        "message_id": "wamid.conc.delivered",
        "timestamp": "1770002000",
    }
    res = await asyncio.gather(
        whatsapp_service.process_webhook_payload(concurrent_wh),
        whatsapp_service.process_webhook_payload(concurrent_wh),
    )
    assert sorted(res) == [0, 1]
    assert await WhatsAppWebhookEvent.find({"processing_status": "PROCESSED"}).count() == 1


@pytest.mark.asyncio
async def test_three_salons_shared_central_mode_b_billing_toggle_and_appointment_sender(db_env, monkeypatch):
    """
    Priority 4 & Sender Selection:
      - Three salons (C, D, E) share MyChair central number cleanly
      - Mode B billing feature toggle (features.billing_enabled=False) blocks billing dispatch
      - Appointment notification selection respects salon's OWN_NUMBER even if WHATSAPP_SENDER_MODE='platform'
    """
    monkeypatch.setattr(settings, "WHATSAPP_SENDER_MODE", "platform")

    # Seed central & own templates + accounts
    central_tpl = WhatsAppTemplate(
        tenant_id="platform",
        owner_scope="CENTRAL_PLATFORM",
        provider="fast2sms",
        phone_number_id="central-phone-id-000",
        provider_template_id="9300",
        template_name="central_utility",
        category="UTILITY",
        approval_status="APPROVED",
    )
    await central_tpl.insert()

    own_tpl = WhatsAppTemplate(
        tenant_id="salon-own-appt",
        salon_id="salon-own-appt",
        owner_scope="SALON",
        provider="fast2sms",
        phone_number_id="pid-own-appt",
        provider_template_id="9301",
        template_name="appt_submit_salon",
        category="UTILITY",
        approval_status="APPROVED",
    )
    await own_tpl.insert()

    await whatsapp_service.connect_salon_waba(
        salon_id="salon-own-appt",
        tenant_id="salon-own-appt",
        waba_id="waba-own-appt",
        phone_number_id="pid-own-appt",
        business_phone_number="919666666666",
        display_name="Own Appt Salon",
        access_token="test-fast2sms-secret-key",
        provider="fast2sms",
    )

    central_salons = ["salon-c-3", "salon-d-3", "salon-e-3"]
    for sid in central_salons:
        await whatsapp_service.configure_salon_connection(sid, sid, "MYCHAIR_NUMBER")

    # Configure Mode B billing toggle disabled on salon-c-3
    acc_c = await whatsapp_service.get_salon_account("salon-c-3")
    acc_c.features["billing_enabled"] = False
    await acc_c.save()

    captured_posts = []

    async def fake_post(url, json=None, headers=None, params=None):
        captured_posts.append(json)
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = {"status": True, "request_id": f"req-{len(captured_posts)}"}
        return r

    with patch("httpx.AsyncClient.post", side_effect=fake_post):
        for idx, sid in enumerate(central_salons):
            await whatsapp_service.send_template_message(
                salon_id=sid,
                customer_id=f"cust-{idx}",
                recipient_phone=f"987654000{idx}",
                message_type="BILL_RECEIPT",
                template_name="central_utility",
            )
        assert len(captured_posts) == 3
        assert all(p["phone_number_id"] == "central-phone-id-000" for p in captured_posts)

        # Billing toggle disabled -> _dispatch_billing_whatsapp returns None & skips send
        captured_posts.clear()
        cust = MagicMock()
        cust.id = "cust-toggle-1"
        cust.first_name = "Riya"
        cust.last_name = ""
        cust.phone = "9876543299"
        cust.whatsapp_opt_in = True
        cust.whatsapp_opt_out = False

        salon_obj = MagicMock()
        salon_obj.id = "salon-c-3"
        salon_obj.name = "Salon C"

        inv = MagicMock()
        inv.id = "inv-toggle-1"
        inv.tenant_id = "salon-c-3"
        inv.salon_id = "salon-c-3"
        inv.invoice_number = "INV-101"

        res_disabled = await BillingService()._dispatch_billing_whatsapp(
            salon_id="salon-c-3",
            invoice=inv,
            customer_id="cust-toggle-1",
            customer_name="Riya",
            customer_phone="9876543299",
            salon_name="Salon C",
            send_whatsapp=True,
            send_bill_pdf=False,
        )
        assert res_disabled is None
        assert len(captured_posts) == 0

        # Appointment notification on OWN_NUMBER uses pid-own-appt even when WHATSAPP_SENDER_MODE='platform'
        from app.models.appointment import Appointment

        appt = MagicMock()
        appt.id = "507f1f77bcf86cd799439201"
        appt.tenant_id = "salon-own-appt"
        appt.salon_id = "salon-own-appt"
        appt.customer_id = "cust-own-1"
        appt.customer_phone = "9876548888"
        appt.customer_name = "Ananya"
        appt.start_datetime = now_utc()

        with patch.object(settings, "WHATSAPP_APPOINTMENT_TEMPLATE", "appt_submit_salon"):
            with patch.object(Appointment, "find_one", AsyncMock(return_value=appt)):
                appt_log = await whatsapp_service.send_on_appointment_submit("507f1f77bcf86cd799439201")
                assert appt_log is not None
                assert appt_log.connection_mode == "OWN_NUMBER"
                assert captured_posts[-1]["phone_number_id"] == "pid-own-appt"


@pytest.mark.asyncio
async def test_failed_refund_nuance_and_arq_retry_idempotency(db_env):
    """
    Priority 4:
      - Unconfirmed FAILED webhook does NOT mark refunded_at and preserves estimated_cost while billable=False
      - Explicit REFUNDED webhook sets provider_status='REFUNDED', refunded_at, actual_cost=0.0
      - ARQ worker retry reuses SAME WhatsAppMessageLog and WhatsAppUsageLedger (no duplicate charges)
    """
    salon_id = "salon-refund-arq"
    await whatsapp_service.configure_salon_connection(salon_id, salon_id, "MYCHAIR_NUMBER")
    await WhatsAppTemplate(
        tenant_id="platform",
        owner_scope="CENTRAL_PLATFORM",
        provider="fast2sms",
        phone_number_id="central-phone-id-000",
        provider_template_id="9400",
        template_name="arq_tpl",
        category="UTILITY",
        approval_status="APPROVED",
    ).insert()

    attempts = {"n": 0}

    async def arq_flaky_post(url, json=None, headers=None, params=None):
        attempts["n"] += 1
        if attempts["n"] == 1:
            r = MagicMock()
            r.status_code = 504
            r.json.return_value = {"status": False, "message": "Gateway timeout"}
            return r
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = {"status": True, "request_id": "req-arq-ok"}
        return r

    class _FakeRetry(Exception):
        def __init__(self, defer=0):
            self.defer = defer

    fake_arq = types.ModuleType("arq")
    fake_arq.Retry = _FakeRetry

    with patch.dict(sys.modules, {"arq": fake_arq}):
        with patch("httpx.AsyncClient.post", side_effect=arq_flaky_post):
            with patch("app.db.connection.init_db", AsyncMock(return_value=None)):
                with pytest.raises(_FakeRetry):
                    await process_whatsapp_message_job(
                        {"job_try": 1},
                        salon_id=salon_id,
                        customer_id="cust-arq",
                        recipient_phone="9876543210",
                        message_type="BILL_RECEIPT",
                        template_name="arq_tpl",
                        reference_type="BILL",
                        reference_id="bill-arq-1",
                        idempotency_key="idem-arq-1",
                    )

                ok = await process_whatsapp_message_job(
                    {"job_try": 2},
                    salon_id=salon_id,
                    customer_id="cust-arq",
                    recipient_phone="9876543210",
                    message_type="BILL_RECEIPT",
                    template_name="arq_tpl",
                    reference_type="BILL",
                    reference_id="bill-arq-1",
                    idempotency_key="idem-arq-1",
                )
                assert ok is True

    logs = await WhatsAppMessageLog.find({"salon_id": salon_id}).to_list()
    assert len(logs) == 1
    assert logs[0].status == "SENT"
    assert logs[0].retry_count >= 1
    ledgers = await WhatsAppUsageLedger.find({"salon_id": salon_id}).to_list()
    assert len(ledgers) == 1
    assert ledgers[0].estimated_cost == pytest.approx(0.12)

    # Unconfirmed failed webhook: billable=False, estimated_cost preserved, refunded_at still None
    await whatsapp_service.process_webhook_payload(
        {
            "webhook_type": "status_update",
            "event": "failed",
            "request_id": "req-arq-ok",
            "error_code": "131026",
            "error_message": "Handset off",
            "timestamp": "1770003000",
        }
    )
    led_after_fail = await WhatsAppUsageLedger.find_one({"message_id": str(logs[0].id)})
    assert led_after_fail.billable is False
    assert led_after_fail.estimated_cost == pytest.approx(0.12)
    assert led_after_fail.refunded_at is None

    # Confirmed refund webhook -> provider_status=REFUNDED, refunded_at set, actual_cost=0.0
    await whatsapp_service.process_webhook_payload(
        {
            "webhook_type": "status_update",
            "event": "refunded",
            "request_id": "req-arq-ok",
            "refunded": True,
            "timestamp": "1770003050",
        }
    )
    led_after_refund = await WhatsAppUsageLedger.find_one({"message_id": str(logs[0].id)})
    assert led_after_refund.provider_status == "REFUNDED"
    assert led_after_refund.actual_cost == 0.0
    assert led_after_refund.refunded_at is not None


@pytest.mark.asyncio
async def test_credentials_key_migration_prod_validation_and_duplicate_precheck(db_env, monkeypatch):
    """
    Priority 3 & 5:
      - Legacy credentials encrypted with SECRET_KEY remain readable and safely migrate to WHATSAPP_CREDENTIALS_KEY
      - Production Settings validation rejects missing FAST2SMS_API_KEY / FAST2SMS_WEBHOOK_SECRET / WHATSAPP_CREDENTIALS_KEY
      - Migration duplicate pre-check skips unique index creation without deleting rows
    """
    # Legacy SECRET_KEY encryption -> decrypt & re-encrypt under WHATSAPP_CREDENTIALS_KEY
    monkeypatch.setattr(settings, "WHATSAPP_CREDENTIALS_KEY", "")
    legacy_cipher = encrypt_provider_secret("legacy-fast2sms-api-key")

    cfg = await whatsapp_service.get_or_create_provider_config()
    cfg.credentials_encrypted = {"api_key": legacy_cipher}
    await cfg.save()

    new_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "WHATSAPP_CREDENTIALS_KEY", new_key)

    assert decrypt_provider_secret(legacy_cipher) == "legacy-fast2sms-api-key"
    migrated = await whatsapp_service.migrate_legacy_provider_credentials()
    assert migrated == 1

    reloaded_cfg = await WhatsAppProviderConfig.find_one({"provider": "fast2sms"})
    new_cipher = reloaded_cfg.credentials_encrypted["api_key"]
    assert new_cipher != legacy_cipher
    assert decrypt_provider_secret(new_cipher) == "legacy-fast2sms-api-key"

    # Production startup validation requires Fast2SMS credentials & WHATSAPP_CREDENTIALS_KEY
    with pytest.raises(ValueError, match="WHATSAPP_CREDENTIALS_KEY"):
        Settings(
            ENV="production",
            SECRET_KEY="prod-jwt-secret-value-long-enough",
            REFRESH_SECRET_KEY="prod-refresh-secret-value-long-enough",
            BACKEND_CORS_ORIGINS=["https://app.mychair.in"],
            FRONTEND_URL="https://app.mychair.in",
            MONGODB_URI="mongodb+srv://user:pass@cluster.mongodb.net/mychair",
            REDIS_URI="redis://:pass@redis.example.com:6379/0",
            WHATSAPP_PROVIDER="fast2sms",
            FAST2SMS_API_KEY="live-f2s-key",
            FAST2SMS_WEBHOOK_SECRET="live-wh-secret",
            WHATSAPP_CREDENTIALS_KEY="",
        )

    # Migration duplicate pre-check preserves records and skips index when duplicate exists
    ledger_coll = WhatsAppUsageLedger.get_pymongo_collection()
    await ledger_coll.drop_index("uq_whatsapp_usage_ledger_message_id")
    await ledger_coll.insert_many(
        [
            {"tenant_id": "t1", "salon_id": "s1", "message_id": "dup-msg-99", "provider": "fast2sms"},
            {"tenant_id": "t1", "salon_id": "s1", "message_id": "dup-msg-99", "provider": "fast2sms"},
        ]
    )
    mig_res = await migrate_whatsapp_collections()
    assert mig_res["unique_indexes"]["whatsapp_usage_ledger.message_id"].startswith("SKIPPED_DUPLICATES")
    assert await ledger_coll.count_documents({"message_id": "dup-msg-99"}) == 2


@pytest.mark.asyncio
async def test_shared_number_usage_metrics_message_filters_and_conversation_history(db_env):
    """
    Tests the 4 final backend integration endpoints & contracts:
      - Safe exposure of central_phone_number & sender_number (no credentials)
      - Usage summary sent_today, pending_messages, start_date & end_date
      - Server-side message history filters (start_date, end_date, template_name, connection_mode, customer_phone) + customer_name
      - GET /whatsapp/conversations/{id}/messages chronological history + strict cross-salon & branch isolation
    """
    from datetime import datetime, timezone

    salon_a = "salon-int-a"
    salon_b = "salon-int-b"
    await whatsapp_service.configure_salon_connection(salon_a, salon_a, "MYCHAIR_NUMBER")
    await whatsapp_service.configure_salon_connection(salon_b, salon_b, "MYCHAIR_NUMBER")

    cfg = await whatsapp_service.get_or_create_provider_config()
    cfg.central_phone_number = "+919000000000"
    cfg.credentials_encrypted = {
        "api_key": encrypt_provider_secret("SECRET_SHOULD_NOT_LEAK"),
        "webhook_secret": encrypt_provider_secret("WH_SECRET_NOT_LEAK"),
    }
    await cfg.save()

    cust_a = Customer(
        tenant_id=salon_a,
        first_name="Meera",
        last_name="Nair",
        phone="919876501111",
    )
    await cust_a.insert()
    cust_b = Customer(
        tenant_id=salon_b,
        first_name="Other",
        last_name="SalonClient",
        phone="919876502222",
    )
    await cust_b.insert()

    # Seed logs across dates and statuses for Salon A + 1 pending log + 1 inbound reply + 1 UNASSIGNED log
    today_dt = now_utc()
    old_dt = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)

    out_old = WhatsAppMessageLog(
        tenant_id=salon_a,
        salon_id=salon_a,
        customer_id=str(cust_a.id),
        phone_number="919876501111",
        provider="fast2sms",
        connection_mode="MYCHAIR_NUMBER",
        direction="OUTBOUND",
        sender_type="PLATFORM",
        sender_number="919000000000",
        message_type="BILL_RECEIPT",
        template_name="central_bill_old",
        status="DELIVERED",
        sent_at=old_dt,
        created_at=old_dt,
        estimated_cost=0.12,
    )
    await out_old.insert()
    await WhatsAppMessageLog.get_pymongo_collection().update_one(
        {"_id": out_old.id}, {"$set": {"created_at": old_dt, "sent_at": old_dt}}
    )

    out_today = WhatsAppMessageLog(
        tenant_id=salon_a,
        salon_id=salon_a,
        customer_id=str(cust_a.id),
        phone_number="919876501111",
        provider="fast2sms",
        connection_mode="MYCHAIR_NUMBER",
        direction="OUTBOUND",
        sender_type="PLATFORM",
        sender_number="919000000000",
        message_type="APPOINTMENT_BOOKING",
        template_name="central_appt_today",
        status="SENT",
        sent_at=today_dt,
        created_at=today_dt,
        estimated_cost=0.12,
    )
    await out_today.insert()

    queued_today = WhatsAppMessageLog(
        tenant_id=salon_a,
        salon_id=salon_a,
        customer_id=str(cust_a.id),
        phone_number="919876501111",
        provider="fast2sms",
        connection_mode="MYCHAIR_NUMBER",
        direction="OUTBOUND",
        sender_type="PLATFORM",
        sender_number="919000000000",
        message_type="BILL_RECEIPT",
        template_name="central_pending_tpl",
        status="QUEUED",
        created_at=today_dt,
        estimated_cost=0.12,
    )
    await queued_today.insert()

    inbound_today = WhatsAppMessageLog(
        tenant_id=salon_a,
        salon_id=salon_a,
        customer_id=str(cust_a.id),
        phone_number="919876501111",
        provider="fast2sms",
        connection_mode="MYCHAIR_NUMBER",
        direction="INBOUND",
        sender_type="PLATFORM",
        sender_phone_number_id="central-phone-id-000",
        message_type="INBOUND_REPLY",
        status="DELIVERED",
        routing_status="ASSIGNED",
        message_payload={"body": "Yes, see you at 4 PM!"},
        sent_at=today_dt + timedelta(minutes=2),
        created_at=today_dt + timedelta(minutes=2),
    )
    await inbound_today.insert()

    # Corresponding usage ledger rows for Salon A
    led_old = WhatsAppUsageLedger(
        tenant_id=salon_a,
        salon_id=salon_a,
        message_id=str(out_old.id),
        recipient_number="919876501111",
        connection_mode="MYCHAIR_NUMBER",
        provider_status="DELIVERED",
        billable=True,
        estimated_cost=0.12,
        billing_period="2026-01",
        created_at=old_dt,
    )
    await led_old.insert()
    await WhatsAppUsageLedger.get_pymongo_collection().update_one(
        {"_id": led_old.id}, {"$set": {"created_at": old_dt}}
    )
    await WhatsAppUsageLedger(
        tenant_id=salon_a,
        salon_id=salon_a,
        message_id=str(out_today.id),
        recipient_number="919876501111",
        connection_mode="MYCHAIR_NUMBER",
        provider_status="SENT",
        billable=True,
        estimated_cost=0.12,
        billing_period=today_dt.strftime("%Y-%m"),
        created_at=today_dt,
    ).insert()

    thread_a = WhatsAppConversationThread(
        tenant_id=salon_a,
        salon_id=salon_a,
        customer_id=str(cust_a.id),
        customer_phone="919876501111",
        sender_phone_number_id="central-phone-id-000",
        sender_number="919000000000",
        connection_mode="MYCHAIR_NUMBER",
        last_outbound_at=today_dt,
        last_inbound_at=today_dt + timedelta(minutes=2),
        session_window_expires_at=today_dt + timedelta(hours=24),
    )
    await thread_a.insert()

    # Salon B log referencing cust_b (must never bleed into Salon A)
    thread_b = WhatsAppConversationThread(
        tenant_id=salon_b,
        salon_id=salon_b,
        customer_id=str(cust_b.id),
        customer_phone="919876502222",
        sender_phone_number_id="central-phone-id-000",
        sender_number="919000000000",
        connection_mode="MYCHAIR_NUMBER",
    )
    await thread_b.insert()

    holder = {"user": _make_actor("salon_owner", salon_a)}
    app = _build_test_app(holder)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Shared MyChair Number safely exposed on /config and /status (zero secrets)
        cfg_res = await client.get("/api/v1/whatsapp/config")
        assert cfg_res.status_code == 200
        assert cfg_res.json()["data"]["central_phone_number"] == "919000000000"
        assert "SECRET_SHOULD_NOT_LEAK" not in cfg_res.text

        st_res = await client.get("/api/v1/whatsapp/status")
        assert st_res.status_code == 200
        st_data = st_res.json()["data"]
        assert st_data["sender_number"] == "919000000000"
        assert st_data["central_phone_number"] == "919000000000"
        assert "SECRET_SHOULD_NOT_LEAK" not in st_res.text

        # 2. Usage summary: sent_today, pending_messages, start_date & end_date
        sum_all = await client.get("/api/v1/whatsapp/usage/summary")
        assert sum_all.status_code == 200
        s_data = sum_all.json()["data"]
        assert s_data["sent_today"] == 1
        assert s_data["pending_messages"] == 1
        assert s_data["sent_messages"] == 2
        assert s_data["sender_number"] == "919000000000"

        sum_jan = await client.get("/api/v1/whatsapp/usage/summary?start_date=2026-01-01&end_date=2026-01-31")
        assert sum_jan.status_code == 200
        assert sum_jan.json()["data"]["sent_messages"] == 1
        assert sum_jan.json()["data"]["pending_messages"] == 0

        # 3. Server-side message history filters & resolved customer_name
        msg_tpl = await client.get("/api/v1/whatsapp/messages?template_name=central_appt_today&connection_mode=MYCHAIR_NUMBER&customer_phone=9876501111")
        assert msg_tpl.status_code == 200
        msg_items = msg_tpl.json()["data"]["items"]
        assert len(msg_items) == 1
        assert msg_items[0]["customer_name"] == "Meera Nair"

        msg_old = await client.get("/api/v1/whatsapp/messages?start_date=2026-01-01&end_date=2026-01-31")
        assert msg_old.status_code == 200
        assert len(msg_old.json()["data"]["items"]) == 1
        assert msg_old.json()["data"]["items"][0]["template_name"] == "central_bill_old"

        # 4. Complete chronological conversation history & cross-salon isolation
        conv_res = await client.get(f"/api/v1/whatsapp/conversations/{thread_a.id}/messages")
        assert conv_res.status_code == 200
        conv_data = conv_res.json()["data"]
        assert conv_data["thread"]["customer_name"] == "Meera Nair"
        assert len(conv_data["items"]) == 4
        # Oldest to newest chronological order
        assert conv_data["items"][0]["template_name"] == "central_bill_old"
        assert conv_data["items"][-1]["direction"] == "INBOUND"
        assert conv_data["items"][-1]["message_body"] == "Yes, see you at 4 PM!"

        # Salon A owner cannot read Salon B's conversation (403)
        cross_res = await client.get(f"/api/v1/whatsapp/conversations/{thread_b.id}/messages")
        assert cross_res.status_code == 403

        # Branch manager on branch-x cannot access Salon A's conversation (403)
        bm = _make_actor("salon_manager", salon_a)
        bm.branch_id = "branch-x"
        holder["user"] = bm
        bm_res = await client.get(f"/api/v1/whatsapp/conversations/{thread_a.id}/messages?salon_id={salon_a}")
        assert bm_res.status_code == 403


@pytest.mark.asyncio
async def test_timezone_midnight_boundaries_no_double_counting_and_unassigned_security(db_env):
    """
    Pre-staging verification:
      - Unconfigured/default salon timezone falls back to Asia/Kolkata
      - Midnight boundaries in Asia/Kolkata vs UTC are respected without double counting
      - Custom configured salon timezone (e.g. America/New_York) shifts date-range filtering cleanly
      - Unassigned incoming replies stay isolated from ordinary salons and are assignable by Super Admin
    """
    from datetime import datetime, timezone

    # 1. Salon without custom timezone -> defaults to Asia/Kolkata
    salon_ist_id = "salon-tz-ist"
    await whatsapp_service.configure_salon_connection(salon_ist_id, salon_ist_id, "MYCHAIR_NUMBER")

    # Simulate current time = 2026-12-03 19:00:00Z == 2026-12-04 00:30:00 IST
    fake_now_utc = datetime(2026, 12, 3, 19, 0, 0, tzinfo=timezone.utc)
    # Sent at 2026-12-03 23:45 IST (18:15Z) -> yesterday in IST (must NOT count in sent_today)
    t_before_ist_midnight = datetime(2026, 12, 3, 18, 15, 0, tzinfo=timezone.utc)
    # Sent at 2026-12-04 00:05 IST (18:35Z) -> today in IST (MUST count in sent_today)
    t_after_ist_midnight = datetime(2026, 12, 3, 18, 35, 0, tzinfo=timezone.utc)

    l_before = WhatsAppMessageLog(
        tenant_id=salon_ist_id,
        salon_id=salon_ist_id,
        phone_number="919800000001",
        direction="OUTBOUND",
        connection_mode="MYCHAIR_NUMBER",
        message_type="BILL_RECEIPT",
        status="SENT",
        sent_at=t_before_ist_midnight,
    )
    await l_before.insert()
    await WhatsAppMessageLog.get_pymongo_collection().update_one(
        {"_id": l_before.id}, {"$set": {"created_at": t_before_ist_midnight, "sent_at": t_before_ist_midnight}}
    )
    led_before = WhatsAppUsageLedger(
        tenant_id=salon_ist_id,
        salon_id=salon_ist_id,
        message_id=str(l_before.id),
        recipient_number="919800000001",
        provider_status="SENT",
        billable=True,
        estimated_cost=0.12,
        billing_period="2026-12",
    )
    await led_before.insert()
    await WhatsAppUsageLedger.get_pymongo_collection().update_one(
        {"_id": led_before.id}, {"$set": {"created_at": t_before_ist_midnight}}
    )

    l_after = WhatsAppMessageLog(
        tenant_id=salon_ist_id,
        salon_id=salon_ist_id,
        phone_number="919800000002",
        direction="OUTBOUND",
        connection_mode="MYCHAIR_NUMBER",
        message_type="BILL_RECEIPT",
        status="DELIVERED",
        sent_at=t_after_ist_midnight,
    )
    await l_after.insert()
    await WhatsAppMessageLog.get_pymongo_collection().update_one(
        {"_id": l_after.id}, {"$set": {"created_at": t_after_ist_midnight, "sent_at": t_after_ist_midnight}}
    )
    led_after = WhatsAppUsageLedger(
        tenant_id=salon_ist_id,
        salon_id=salon_ist_id,
        message_id=str(l_after.id),
        recipient_number="919800000002",
        provider_status="DELIVERED",
        billable=True,
        estimated_cost=0.12,
        billing_period="2026-12",
    )
    await led_after.insert()
    await WhatsAppUsageLedger.get_pymongo_collection().update_one(
        {"_id": led_after.id}, {"$set": {"created_at": t_after_ist_midnight}}
    )

    with patch("app.services.whatsapp.service.now_utc", return_value=fake_now_utc):
        ist_summary = await whatsapp_service.get_salon_usage_summary(salon_ist_id)

    assert ist_summary["timezone"] == "Asia/Kolkata"
    assert ist_summary["sent_today"] == 1
    assert ist_summary["sent_messages"] == 2  # No double counting across ledger + logs

    # 2. Salon with configured custom timezone: America/New_York (-05:00 in Dec)
    ny_salon = Salon(tenant_id="tenant-ny", name="NY Studio", timezone="America/New_York")
    await ny_salon.insert()
    ny_salon_id = str(ny_salon.id)

    # 2026-12-04 02:00 UTC is 2026-12-03 21:00 EST (still Dec 3 in America/New_York!)
    ny_dec3_evening_utc = datetime(2026, 12, 4, 2, 0, 0, tzinfo=timezone.utc)
    ny_led = WhatsAppUsageLedger(
        tenant_id="tenant-ny",
        salon_id=ny_salon_id,
        message_id="msg-ny-1",
        recipient_number="12125550101",
        provider_status="DELIVERED",
        billable=True,
        estimated_cost=0.12,
        billing_period="2026-12",
    )
    await ny_led.insert()
    await WhatsAppUsageLedger.get_pymongo_collection().update_one(
        {"_id": ny_led.id}, {"$set": {"created_at": ny_dec3_evening_utc}}
    )

    # Unassigned message quarantine & Super Admin API contract check
    unassigned_in = WhatsAppMessageLog(
        tenant_id="platform",
        salon_id="UNASSIGNED",
        phone_number="919877777777",
        direction="INBOUND",
        connection_mode="MYCHAIR_NUMBER",
        sender_phone_number_id="central-phone-id-000",
        message_type="INBOUND_REPLY",
        status="DELIVERED",
        routing_status="UNASSIGNED",
        routing_reason="AMBIGUOUS_MULTI_SALON_THREAD",
        message_payload={"body": "Need reschedule"},
    )
    await unassigned_in.insert()

    holder = {"user": _make_actor("salon_owner", "tenant-ny")}
    app = _build_test_app(holder)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ny_dec3_res = await client.get(
            f"/api/v1/whatsapp/usage/summary?salon_id={ny_salon_id}&start_date=2026-12-03&end_date=2026-12-03"
        )
        assert ny_dec3_res.status_code == 200
        assert ny_dec3_res.json()["data"]["timezone"] == "America/New_York"
        assert ny_dec3_res.json()["data"]["sent_messages"] == 1

        # Salon owner cannot see UNASSIGNED messages or call /admin/unassigned-messages
        own_msgs = await client.get(f"/api/v1/whatsapp/messages?salon_id={ny_salon_id}")
        assert own_msgs.status_code == 200
        assert all(item["id"] != str(unassigned_in.id) for item in own_msgs.json()["data"]["items"])
        assert (await client.get("/api/v1/whatsapp/admin/unassigned-messages")).status_code == 403

        # Super Admin can list & assign UNASSIGNED incoming reply
        holder["user"] = _make_actor("super_admin", "system")
        admin_unassigned = await client.get("/api/v1/whatsapp/admin/unassigned-messages")
        assert admin_unassigned.status_code == 200
        assert admin_unassigned.json()["data"]["total"] >= 1

        assign_res = await client.post(
            f"/api/v1/whatsapp/admin/unassigned-messages/{unassigned_in.id}/assign",
            json={"salon_id": ny_salon_id},
        )
        assert assign_res.status_code == 200
        assert assign_res.json()["data"]["salon_id"] == ny_salon_id
        assert assign_res.json()["data"]["routing_status"] == "MANUALLY_ASSIGNED"
