import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1.router import api_router
from app.core.config import Settings, settings
from app.core.exceptions import (
    FeatureLockedException,
    FeatureLockRateLimitException,
    SalonERPException,
)
from app.core.logging_config import setup_logging
from app.db.connection import close_db, init_db, ping_db
from app.db.seed_super_admin import ensure_super_admin
from app.db.redis import redis_client
from app.middleware.request_logging import RequestLoggingMiddleware
from app.middleware.tenant import TenantMiddleware
from app.services.salon_product import SalonProductService
from app.services.salon_service import SalonServiceService
from app.services.subscription_expiry_service import run_subscription_reminder_loop
from app.services.subscription_service import SubscriptionService
from app.services.system_settings_service import SystemSettingsService

setup_logging()
logger = logging.getLogger("main")
salon_service_service = SalonServiceService()
salon_product_service = SalonProductService()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Asynchronous Startup and Shutdown lifecycles hooks.
    Registers databases and cache pools safely.
    """
    logger.info("=====================================")
    logger.info("BACKEND STARTUP")
    logger.info("=====================================")
    logger.info("Backend starting...")
    logger.info("Environment: %s", settings.ENV)
    logger.info("JWT fingerprint: %s", Settings.secret_fingerprint(settings.SECRET_KEY))
    logger.info("Refresh fingerprint: %s", Settings.secret_fingerprint(settings.REFRESH_SECRET_KEY))
    wa_mode = (settings.WHATSAPP_SENDER_MODE or "platform").lower().strip()
    logger.info("WhatsApp sender mode: %s", wa_mode)
    wa_diag = settings.get_whatsapp_runtime_diagnostics()
    logger.info(
        "WhatsApp runtime config:\n"
        "sender_mode=%s\n"
        "billing_template=%s\n"
        "billing_pdf_template=%s\n"
        "template_language=%s\n"
        "phone_number_id=%s\n"
        "waba_id=%s\n"
        "access_token=%s\n"
        "test_recipient=%s",
        wa_diag["WHATSAPP_SENDER_MODE"],
        wa_diag["WHATSAPP_BILLING_TEMPLATE"],
        wa_diag["WHATSAPP_BILLING_PDF_TEMPLATE"],
        wa_diag["WHATSAPP_TEMPLATE_LANGUAGE"],
        wa_diag["WHATSAPP_PHONE_NUMBER_ID"],
        wa_diag["WHATSAPP_BUSINESS_ACCOUNT_ID"],
        wa_diag["WHATSAPP_ACCESS_TOKEN"],
        wa_diag["WHATSAPP_TEST_RECIPIENT_PHONE"],
    )
    for warning in settings.validate_whatsapp_platform_config():
        logger.warning("[WhatsApp Config] %s", warning)

    logger.info("Connecting to MongoDB...")
    await init_db()
    await ensure_super_admin()

    await salon_service_service.seed_master_services()
    await salon_product_service.seed_master_products()
    await SystemSettingsService().get_or_create()
    await SubscriptionService().ensure_salon_link_for_legacy_records()
    from app.services.plan_service import PlanService
    await PlanService().seed_default_plans()

    logger.info("Connecting to Redis...")
    await redis_client.init_redis()

    reminder_task = asyncio.create_task(run_subscription_reminder_loop())
    listen_port = os.environ.get("PORT", str(settings.PORT))
    logger.info("Backend ready on port %s", listen_port)

    yield

    logger.info("=====================================")
    logger.info("BACKEND SHUTDOWN")
    logger.info("=====================================")
    reminder_task.cancel()
    try:
        await reminder_task
    except asyncio.CancelledError:
        pass

    logger.info("Closing persistent database/cache links...")
    await redis_client.close_redis()
    await close_db()
    logger.info("Backend shutdown complete")


app = FastAPI(
    title=settings.PROJECT_NAME,
    lifespan=lifespan,
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Feature-Lock-Token"],
)

app.add_middleware(TenantMiddleware)
app.add_middleware(RequestLoggingMiddleware)

Path(settings.PUBLIC_ASSET_DIR).mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=settings.PUBLIC_ASSET_DIR), name="static")


@app.exception_handler(FeatureLockedException)
async def feature_locked_exception_handler(
    request: Request, exc: FeatureLockedException
) -> JSONResponse:
    """Returns 403 with machine-readable feature lock metadata without leaking secrets."""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "message": exc.detail if isinstance(exc.detail, str) else str(exc.detail),
            "data": {
                "error_code": "FEATURE_LOCKED",
                "feature_key": exc.feature_key,
            },
            "errors": None,
        },
    )


@app.exception_handler(FeatureLockRateLimitException)
async def feature_lock_rate_limit_exception_handler(
    request: Request, exc: FeatureLockRateLimitException
) -> JSONResponse:
    """Returns 429 with Retry-After metadata when PIN verification is temporarily locked out."""
    return JSONResponse(
        status_code=exc.status_code,
        headers=exc.headers,
        content={
            "success": False,
            "message": exc.detail if isinstance(exc.detail, str) else str(exc.detail),
            "data": {
                "error_code": "FEATURE_LOCK_RATE_LIMITED",
                "retry_after_seconds": exc.retry_after_seconds,
            },
            "errors": None,
        },
    )


@app.exception_handler(SalonERPException)
async def salon_erp_exception_handler(request: Request, exc: SalonERPException) -> JSONResponse:
    """Standardizes error response payloads across the entire API."""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "message": exc.detail if isinstance(exc.detail, str) else str(exc.detail),
            "data": None,
            "errors": None,
        },
    )


from app.api.v1.endpoints import auth

app.include_router(api_router, prefix=settings.API_V1_STR)
app.include_router(auth.router, prefix="/api/auth", tags=["Auth Direct"])


@app.get("/health")
async def health() -> dict:
    """Lightweight liveness probe — process is up (used by Render)."""
    return {"status": "ok"}


@app.get("/health/deep")
async def health_deep() -> JSONResponse:
    """
    Deep readiness probe — verifies MongoDB and Redis connectivity.
    Returns 503 when any dependency is unreachable.
    """
    mongo_ok = await ping_db()
    redis_ok = await redis_client.ping_redis()
    all_ok = mongo_ok and redis_ok

    return JSONResponse(
        status_code=200 if all_ok else 503,
        content={
            "status": "ok" if all_ok else "degraded",
            "checks": {
                "mongodb": "ok" if mongo_ok else "fail",
                "redis": "ok" if redis_ok else "fail",
            },
        },
    )


@app.get("/")
async def root() -> dict:
    """Root landing with service metadata."""
    return {
        "app": settings.PROJECT_NAME,
        "status": "healthy",
        "documentation": "/docs",
    }


def _frontend_redirect(path: str) -> RedirectResponse:
    """Send browser traffic on the API host to the SPA login routes."""
    base = settings.FRONTEND_URL.rstrip("/")
    return RedirectResponse(url=f"{base}{path}", status_code=307)


@app.get("/auth/login")
async def redirect_auth_login() -> RedirectResponse:
    return _frontend_redirect("/auth/login")


@app.get("/login")
async def redirect_login() -> RedirectResponse:
    return _frontend_redirect("/auth/login")


@app.get("/auth/salon-owner/login")
async def redirect_salon_owner_login() -> RedirectResponse:
    return _frontend_redirect("/salon-owner/login")
