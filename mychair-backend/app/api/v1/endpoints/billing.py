from datetime import datetime, time, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Query, status
from typing import Any, Dict, List, Optional
from beanie import PydanticObjectId
from app.api.dependencies.auth import PermissionChecker
from app.api.dependencies.feature_lock import require_feature_unlocked
from app.core import tenant_context
from app.core.branch_scope import (
    assert_resource_branch_access,
    is_branch_restricted_user,
    resolve_branch_scope_or_raise,
)
from app.models.user import User
from app.models.appointment import Appointment
from app.models.billing import Invoice, Payment
from app.models.customer import Customer
from app.models.salon import Salon
from app.models.tenant import Tenant
from app.auth.rbac_config import (
    ROLE_SALON_ADMIN,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
    normalize_role,
)
from app.core.exceptions import PermissionDeniedException, ResourceNotFoundException
from app.schemas.billing import (
    InvoiceCancelRequest,
    InvoiceCreate,
    InvoiceUpdate,
    PaymentCreate,
    PaymentRecordResponse,
    RefundCreate,
)
from app.schemas.tip import (
    InvoiceTipsUpdate,
    TipAdjustmentSettleRequest,
    TipPayoutCreate,
)
from app.services.billing import BillingService
from app.services.notifications import notification_service
from app.services.payment_summary import (
    collected_amount_for_filter,
    fetch_payments_by_invoice_ids,
    invoice_has_additive_tax,
    matches_payment_method_filter,
    resolve_payment_breakdown,
    resolve_salon_timezone,
)
from app.services.tip import tip_service
from app.services.whatsapp import WhatsAppService
from app.utils.api_response import success_response
from app.utils.timezone import KOLKATA_TZ
from app.api.v1.endpoints.bulk_billing import router as bulk_billing_router

router = APIRouter(dependencies=[Depends(require_feature_unlocked("billing_bills"))])
router.include_router(bulk_billing_router)
billing_service = BillingService()
whatsapp_service = WhatsAppService()


def _invoice_to_dict(
    invoice: Invoice,
    payments: Optional[List[Payment]] = None,
) -> Dict[str, Any]:
    """Serializes an Invoice document to a dict for API response."""
    services_summary = ", ".join(
        item.name for item in invoice.items if item.item_type == "SERVICE"
    )
    products_summary = ", ".join(
        item.name for item in invoice.items if item.item_type == "PRODUCT"
    )
    staff_names = list({
        item.staff_name for item in invoice.items if item.staff_name
    })
    tips_list = list(getattr(invoice, "tips", None) or [])
    tip_amount = round(float(getattr(invoice, "tip_amount", 0.0) or 0.0), 2)
    tips_summary = ", ".join(
        f"{t.staff_name}: ₹{float(t.amount):g}" for t in tips_list
    )
    payment_info = resolve_payment_breakdown(
        payments,
        payment_breakdown=getattr(invoice, "payment_breakdown", None),
        fallback_method=invoice.payment_method,
        fallback_paid=float(invoice.paid_amount or 0.0),
        payment_status=invoice.payment_status,
    )
    from app.services.payment_summary import invoice_has_additive_tax

    has_additive_tax = invoice_has_additive_tax(invoice)
    eff_tax_amount = float(invoice.tax_amount or 0.0) if has_additive_tax else 0.0

    return {
        "id": str(invoice.id),
        "invoice_number": invoice.invoice_number,
        "appointment_id": invoice.appointment_id,
        "salon_id": invoice.salon_id,
        "salon_name": invoice.salon_name,
        "salon_phone": invoice.salon_phone,
        "salon_address": invoice.salon_address,
        "customer_id": invoice.customer_id,
        "customer_name": invoice.customer_name,
        "customer_phone": invoice.customer_phone,
        "payment_method": invoice.payment_method,
        "payment_methods": payment_info["payment_methods"],
        "payment_breakdown": payment_info["payment_breakdown"],
        "is_split_payment": payment_info["is_split_payment"],
        "refunded_amount": payment_info["refunded_amount"],
        "payment_status": invoice.payment_status,
        "notes": getattr(invoice, "notes", None),
        "status": invoice.status,
        "subtotal": invoice.subtotal,
        "tax_amount": eff_tax_amount,
        "discount_amount": invoice.discount_amount,
        "tip_amount": tip_amount,
        "total_amount": invoice.total_amount,
        "paid_amount": invoice.paid_amount,
        "remaining_amount": invoice.remaining_amount,
        "services_summary": services_summary,
        "products_summary": products_summary,
        "tips_summary": tips_summary,
        "items_summary": ", ".join(filter(None, [services_summary, products_summary])),
        "staff_summary": ", ".join(staff_names),
        "tips": [
            {
                "tip_id": getattr(t, "tip_id", None),
                "staff_id": t.staff_id,
                "staff_name": t.staff_name,
                "amount": round(float(t.amount or 0.0), 2),
            }
            for t in tips_list
        ],
        "items": [
            {
                "item_type": item.item_type,
                "item_id": item.item_id,
                "name": item.name,
                "quantity": item.quantity,
                "unit_price": item.unit_price,
                "tax_rate": item.tax_rate if has_additive_tax else 0.0,
                "discount": item.discount,
                "staff_id": item.staff_id,
                "staff_name": item.staff_name,
            }
            for item in invoice.items
        ],
        "created_at": invoice.created_at.isoformat() if invoice.created_at else None,
        "finalized_at": invoice.finalized_at.isoformat() if invoice.finalized_at else None,
        "whatsapp_status": "pending",
    }


def _parse_date_yyyy_mm_dd(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
        return parsed.replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid date format '{value}'. Expected YYYY-MM-DD.",
        ) from exc


async def _find_cancelled_or_deleted_appointment_ids(
    appointment_ids: List[str],
) -> set[str]:
    """Return appointment_ids whose Appointment is soft-deleted or CANCELLED."""
    oids: List[PydanticObjectId] = []
    seen: set[str] = set()
    for raw_id in appointment_ids:
        cleaned = str(raw_id or "").strip()
        if not cleaned or cleaned in seen:
            continue
        try:
            oids.append(PydanticObjectId(cleaned))
            seen.add(cleaned)
        except Exception:
            continue
    if not oids:
        return set()
    try:
        cancelled_appts = await Appointment.find(
            {
                "_id": {"$in": oids},
                "$or": [{"is_deleted": True}, {"status": "CANCELLED"}],
            }
        ).to_list()
        return {str(a.id) for a in cancelled_appts if getattr(a, "id", None)}
    except Exception:
        return set()


@router.get("/bills")
@router.get("/history")
async def list_bills(
    salon_id: Optional[str] = Query(default=None, description="Salon branch ID"),
    salon_id_camel: Optional[str] = Query(default=None, alias="salonId", description="Salon branch ID alias"),
    branch_id: Optional[str] = Query(default=None, description="Optional branch override"),
    branch_id_camel: Optional[str] = Query(default=None, alias="branchId", description="Optional branch override alias"),
    appointment_id: Optional[str] = Query(default=None, description="Filter by appointment ID"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    payment_status: Optional[str] = Query(default=None, description="PAID, PENDING, PARTIALLY_PAID"),
    bill_status: Optional[str] = Query(default=None, description="FINALIZED, VOIDED, DRAFT"),
    payment_method: Optional[str] = Query(default=None, description="CASH, UPI, CARD, SPLIT"),
    staff_id: Optional[str] = Query(default=None),
    staff_name: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(
        default=None, description="YYYY-MM-DD", alias="startDate"
    ),
    end_date: Optional[str] = Query(
        default=None, description="YYYY-MM-DD", alias="endDate"
    ),
    month: Optional[int] = Query(
        default=None, ge=1, le=12, description="Month (1-12) for monthly data display"
    ),
    year: Optional[int] = Query(
        default=None, ge=2000, le=2100, description="Year (e.g. 2026)"
    ),
    search: Optional[str] = Query(default=None),
    current_user: User = Depends(PermissionChecker("billing.view")),
):
    """Returns paginated bills (invoices) for a salon/branch with branch-enforced authorization."""
    req_salon = (
        salon_id if isinstance(salon_id, str) and salon_id.strip()
        else (salon_id_camel if isinstance(salon_id_camel, str) and salon_id_camel.strip() else None)
    )
    req_branch = (
        branch_id if isinstance(branch_id, str) and branch_id.strip()
        else (branch_id_camel if isinstance(branch_id_camel, str) and branch_id_camel.strip() else None)
    )
    scope_tenant, effective_salon_id, tz_scope_id = await resolve_branch_scope_or_raise(
        current_user,
        salon_id=req_salon,
        branch_id=req_branch,
        allow_consolidated_owner=True,
    )
    query: Dict[str, Any] = {"is_deleted": False}
    if effective_salon_id:
        query["salon_id"] = effective_salon_id
    ctx_tenant = tenant_context.get_tenant_id()
    effective_tenant = scope_tenant or (
        ctx_tenant if isinstance(ctx_tenant, str) and ctx_tenant and ctx_tenant != "system" else None
    )
    if effective_tenant:
        query["tenant_id"] = effective_tenant
    tz_target_id = tz_scope_id or effective_salon_id or effective_tenant or ""

    if isinstance(appointment_id, str) and appointment_id.strip():
        query["appointment_id"] = appointment_id.strip()
    if isinstance(payment_status, str) and payment_status:
        query["payment_status"] = payment_status.upper()
    if isinstance(bill_status, str) and bill_status:
        query["status"] = bill_status.upper()
    payment_method_filter = (
        payment_method.strip().upper()
        if isinstance(payment_method, str) and payment_method.strip()
        else None
    )
    if isinstance(staff_id, str) and staff_id:
        query["items.staff_id"] = staff_id
    if isinstance(staff_name, str) and staff_name.strip():
        query["items.staff_name"] = {"$regex": staff_name.strip(), "$options": "i"}

    # Sanitize month & year
    filter_month = month if isinstance(month, int) else None
    filter_year = year if isinstance(year, int) else None
    start_date_str = start_date if isinstance(start_date, str) else None
    end_date_str = end_date if isinstance(end_date, str) else None
    search_str = search if isinstance(search, str) else None
    page_num = page if isinstance(page, int) and page >= 1 else 1
    limit_num = limit if isinstance(limit, int) and limit >= 1 else 20

    # Month & Year filtering takes precedence when provided
    if filter_month is not None or filter_year is not None:
        if filter_month is not None and not (1 <= filter_month <= 12):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid month '{filter_month}'. Expected month between 1 and 12.",
            )
        if filter_year is not None and not (2000 <= filter_year <= 2100):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid year '{filter_year}'. Expected year between 2000 and 2100.",
            )
        now_local = datetime.now(KOLKATA_TZ)
        resolved_year = filter_year if filter_year is not None else now_local.year
        if filter_month is not None:
            # start_date = first day of selected month at 00:00:00 local time
            start_dt = datetime(resolved_year, filter_month, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            # end_date = first day of next month at 00:00:00 local time
            if filter_month == 12:
                end_dt = datetime(resolved_year + 1, 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            else:
                end_dt = datetime(resolved_year, filter_month + 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            query["created_at"] = {
                "$gte": start_dt,
                "$lt": end_dt,
            }
        else:
            start_dt = datetime(resolved_year, 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            end_dt = datetime(resolved_year + 1, 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            query["created_at"] = {
                "$gte": start_dt,
                "$lt": end_dt,
            }
    else:
        start_dt = _parse_date_yyyy_mm_dd(start_date_str)
        end_dt = _parse_date_yyyy_mm_dd(end_date_str)
        if start_dt or end_dt:
            salon_tz = await resolve_salon_timezone(tz_target_id)
            query["created_at"] = {}
            if start_dt:
                query["created_at"]["$gte"] = datetime.combine(
                    start_dt.date(), time.min, tzinfo=salon_tz
                )
            if end_dt:
                end_exclusive = datetime.combine(
                    end_dt.date(), time.min, tzinfo=salon_tz
                ) + timedelta(days=1)
                query["created_at"]["$lt"] = end_exclusive
            if (
                query["created_at"].get("$gte")
                and query["created_at"].get("$lt")
                and query["created_at"]["$gte"] >= query["created_at"]["$lt"]
            ):
                s_date = start_dt.date() if start_dt else None
                e_date = end_dt.date() if end_dt else None
                if s_date and e_date and s_date > e_date:
                    query["created_at"]["$gte"] = datetime.combine(e_date, time.min, tzinfo=salon_tz)
                    query["created_at"]["$lt"] = datetime.combine(s_date, time.min, tzinfo=salon_tz) + timedelta(days=1)

    if search_str and search_str.strip():
        term = search_str.strip()
        query["$or"] = [
            {"customer_name": {"$regex": term, "$options": "i"}},
            {"invoice_number": {"$regex": term, "$options": "i"}},
            {"customer_phone": {"$regex": term, "$options": "i"}},
        ]

    # Latest billing entry MUST appear first, deterministic tie-breaker with _id DESC
    invoices_query = Invoice.find(query).sort("-created_at", "-_id")

    # Calculate month-wide / query-wide aggregate statistics
    total_amount = 0.0
    total_paid = 0.0
    total_pending = 0.0
    total_tax = 0.0
    total_discount = 0.0
    total_tips = 0.0
    skip = (page_num - 1) * limit_num

    if payment_method_filter:
        all_candidates = await invoices_query.to_list()
        candidate_ids = [str(inv.id) for inv in all_candidates if getattr(inv, "id", None)]
        all_payments_by_inv = await fetch_payments_by_invoice_ids(candidate_ids)

        matched_pairs: List[tuple[Invoice, Optional[List[Payment]], Dict[str, Any]]] = []
        for inv in all_candidates:
            inv_id = str(inv.id) if getattr(inv, "id", None) else ""
            inv_payments = all_payments_by_inv.get(inv_id, [])
            payment_info = resolve_payment_breakdown(
                inv_payments,
                payment_breakdown=getattr(inv, "payment_breakdown", None),
                fallback_method=inv.payment_method,
                fallback_paid=float(inv.paid_amount or 0.0),
                payment_status=inv.payment_status,
            )
            if matches_payment_method_filter(payment_info, payment_method_filter):
                matched_pairs.append((inv, inv_payments, payment_info))

        include_inactive_in_totals = isinstance(bill_status, str) and bool(bill_status.strip())
        cancelled_appt_ids: set[str] = set()
        if not include_inactive_in_totals:
            cancelled_appt_ids = await _find_cancelled_or_deleted_appointment_ids(
                [
                    str(inv.appointment_id)
                    for inv, _, _ in matched_pairs
                    if getattr(inv, "appointment_id", None)
                ]
            )
        eligible_pairs = [
            (inv, inv_pmts, payment_info)
            for inv, inv_pmts, payment_info in matched_pairs
            if include_inactive_in_totals
            or (
                (getattr(inv, "status", "") or "").upper() not in {"VOIDED", "DRAFT"}
                and str(getattr(inv, "appointment_id", "") or "") not in cancelled_appt_ids
            )
        ]
        total = len(matched_pairs)
        total_bills_in_totals = len(eligible_pairs)
        for inv, _, payment_info in eligible_pairs:
            total_amount = round(total_amount + float(inv.total_amount or 0.0), 2)
            total_paid = round(
                total_paid + collected_amount_for_filter(payment_info, payment_method_filter), 2
            )
            total_pending = round(total_pending + float(inv.remaining_amount or 0.0), 2)
            inv_eff_tax = float(inv.tax_amount or 0.0) if invoice_has_additive_tax(inv) else 0.0
            total_tax = round(total_tax + inv_eff_tax, 2)
            total_discount = round(total_discount + float(inv.discount_amount or 0.0), 2)
            total_tips = round(total_tips + float(getattr(inv, "tip_amount", 0.0) or 0.0), 2)

        page_pairs = matched_pairs[skip : skip + limit_num]
        raw_invoices = [pair[0] for pair in page_pairs]
        page_payments_by_inv = {
            str(pair[0].id): pair[1] or []
            for pair in page_pairs
            if getattr(pair[0], "id", None)
        }
    else:
        total = await Invoice.find(query).count()
        total_bills_in_totals = total
        include_inactive_in_totals = isinstance(bill_status, str) and bool(bill_status.strip())
        totals_query = (
            dict(query)
            if include_inactive_in_totals
            else {**query, "status": {"$nin": ["VOIDED", "DRAFT"]}}
        )
        if not include_inactive_in_totals and total > 0:
            try:
                appt_rows = await Invoice.get_pymongo_collection().find(
                    {**totals_query, "appointment_id": {"$ne": None}},
                    {"appointment_id": 1},
                ).to_list(length=None)
                cancelled_appt_ids = await _find_cancelled_or_deleted_appointment_ids(
                    [str(r.get("appointment_id")) for r in appt_rows if r.get("appointment_id")]
                )
                if cancelled_appt_ids:
                    totals_query["appointment_id"] = {"$nin": list(cancelled_appt_ids)}
            except Exception:
                pass
        if total > 0:
            try:
                effective_tax_expr = {
                    "$cond": [
                        {
                            "$and": [
                                {"$gt": [{"$ifNull": ["$tax_amount", 0]}, 0.005]},
                                {
                                    "$gt": [
                                        {
                                            "$abs": {
                                                "$subtract": [
                                                    {"$ifNull": ["$total_amount", 0]},
                                                    {
                                                        "$add": [
                                                            {
                                                                "$max": [
                                                                    {
                                                                        "$subtract": [
                                                                            {"$ifNull": ["$subtotal", 0]},
                                                                            {"$ifNull": ["$discount_amount", 0]},
                                                                        ]
                                                                    },
                                                                    0,
                                                                ]
                                                            },
                                                            {"$ifNull": ["$tip_amount", 0]},
                                                        ]
                                                    },
                                                ]
                                            }
                                        },
                                        0.01,
                                    ]
                                },
                            ]
                        },
                        {"$ifNull": ["$tax_amount", 0]},
                        0,
                    ]
                }
                pipeline = [
                    {"$match": totals_query},
                    {
                        "$group": {
                            "_id": None,
                            "total_bills": {"$sum": 1},
                            "total_amount": {"$sum": "$total_amount"},
                            "total_paid": {"$sum": "$paid_amount"},
                            "total_pending": {"$sum": "$remaining_amount"},
                            "total_tax": {"$sum": effective_tax_expr},
                            "total_discount": {"$sum": "$discount_amount"},
                            "total_tips": {"$sum": {"$ifNull": ["$tip_amount", 0]}},
                        }
                    },
                ]
                agg_result = await Invoice.aggregate(pipeline).to_list()
                if agg_result:
                    agg_data = agg_result[0]
                    if agg_data.get("total_bills") is not None:
                        total_bills_in_totals = int(agg_data["total_bills"])
                    total_amount = round(float(agg_data.get("total_amount") or 0.0), 2)
                    total_paid = round(float(agg_data.get("total_paid") or 0.0), 2)
                    total_pending = round(float(agg_data.get("total_pending") or 0.0), 2)
                    total_tax = round(float(agg_data.get("total_tax") or 0.0), 2)
                    total_discount = round(float(agg_data.get("total_discount") or 0.0), 2)
                    total_tips = round(float(agg_data.get("total_tips") or 0.0), 2)
            except Exception:
                fallback_invoices = await Invoice.find(totals_query).to_list()
                total_bills_in_totals = len(fallback_invoices)
                total_amount = round(
                    sum(float(getattr(inv, "total_amount", 0.0) or 0.0) for inv in fallback_invoices), 2
                )
                total_paid = round(
                    sum(float(getattr(inv, "paid_amount", 0.0) or 0.0) for inv in fallback_invoices), 2
                )
                total_pending = round(
                    sum(float(getattr(inv, "remaining_amount", 0.0) or 0.0) for inv in fallback_invoices), 2
                )
                total_tax = round(
                    sum(
                        float(getattr(inv, "tax_amount", 0.0) or 0.0)
                        if invoice_has_additive_tax(inv)
                        else 0.0
                        for inv in fallback_invoices
                    ),
                    2,
                )
                total_discount = round(
                    sum(float(getattr(inv, "discount_amount", 0.0) or 0.0) for inv in fallback_invoices), 2
                )
                total_tips = round(
                    sum(float(getattr(inv, "tip_amount", 0.0) or 0.0) for inv in fallback_invoices), 2
                )

        raw_invoices = await invoices_query.skip(skip).limit(limit_num).to_list()
        inv_ids_page = [str(inv.id) for inv in raw_invoices if getattr(inv, "id", None)]
        page_payments_by_inv = await fetch_payments_by_invoice_ids(inv_ids_page)

    inv_ids = [str(inv.id) for inv in raw_invoices if inv.id]
    whatsapp_statuses = await whatsapp_service.latest_statuses_for_invoices(inv_ids)

    items = []
    for inv in raw_invoices:
        inv_id_str = str(inv.id) if getattr(inv, "id", None) else ""
        item = _invoice_to_dict(inv, payments=page_payments_by_inv.get(inv_id_str))
        item["whatsapp_status"] = whatsapp_statuses.get(str(inv.id), "pending")
        items.append(item)

    pages = max(1, (total + limit_num - 1) // limit_num) if total > 0 else 1
    return success_response(
        "Bills retrieved successfully",
        data={
            "items": items,
            "total": total,
            "page": page_num,
            "limit": limit_num,
            "pages": pages,
            "totals": {
                "total_bills": total_bills_in_totals,
                "total_amount": total_amount,
                "total_paid": total_paid,
                "total_pending": total_pending,
                "total_tax": total_tax,
                "total_discount": total_discount,
                "total_tips": total_tips,
            },
            "month": filter_month,
            "year": filter_year,
        },
    )


@router.get("/bills/{bill_id}")
async def get_bill_detail(
    bill_id: str,
    current_user: User = Depends(PermissionChecker("billing.view")),
):
    """Returns full bill detail for PDF/print with customer, salon, and payment breakdown."""
    try:
        bill_obj_id = PydanticObjectId(bill_id)
    except Exception as exc:
        raise ResourceNotFoundException("Invoice not found") from exc

    invoice_query: Dict[str, Any] = {"_id": bill_obj_id, "is_deleted": False}
    effective_tenant = tenant_context.get_tenant_id()
    if effective_tenant:
        invoice_query["tenant_id"] = effective_tenant
    invoice = await Invoice.find_one(invoice_query)
    if not invoice:
        raise ResourceNotFoundException("Invoice not found")
    _assert_salon_scope(current_user, invoice.salon_id, getattr(invoice, "tenant_id", None))

    invoice_data = _invoice_to_dict(invoice)
    invoice_data["whatsapp_status"] = await whatsapp_service.latest_status_for_invoice(str(invoice.id))

    customer = None
    salon = None
    try:
        customer = await Customer.find_one(
            {
                "_id": PydanticObjectId(invoice.customer_id),
                "is_deleted": False,
                **({"tenant_id": effective_tenant} if effective_tenant else {}),
            }
        )
    except Exception:
        customer = None
    try:
        salon = await Salon.find_one(
            {
                "_id": PydanticObjectId(invoice.salon_id),
                "is_deleted": False,
                **({"tenant_id": effective_tenant} if effective_tenant else {}),
            }
        )
    except Exception:
        salon = None
    # salon_id on invoices is sometimes the tenant/org id — fall back to branch by tenant
    if salon is None:
        tenant_for_salon = effective_tenant or invoice.tenant_id
        if tenant_for_salon:
            salon = await Salon.find_one(
                {"tenant_id": tenant_for_salon, "is_deleted": False}
            )

    tenant = None
    tenant_id = effective_tenant or invoice.tenant_id
    if tenant_id:
        try:
            tenant = await Tenant.get(PydanticObjectId(tenant_id))
        except Exception:
            tenant = None

    owner = None
    if tenant_id:
        owner = await User.find_one(
            {
                "tenant_id": tenant_id,
                "role": ROLE_SALON_OWNER,
                "is_deleted": False,
            }
        )

    snap_name = (invoice.salon_name or "").strip()
    if snap_name.lower() in {"", "salon", "-"}:
        snap_name = ""
    salon_name = (
        (salon.name if salon and salon.name else None)
        or snap_name
        or (tenant.name if tenant else None)
        or "Salon"
    )
    salon_phone = (
        (salon.phone if salon and salon.phone else None)
        or (invoice.salon_phone or None)
        or (owner.salon_phone_number if owner else None)
        or (owner.phone if owner else None)
    )
    salon_email = (salon.email if salon else None) or (owner.email if owner else None)
    salon_address = (salon.address if salon else None) or invoice.salon_address
    if not salon_address and owner and owner.address:
        salon_address = owner.address

    payments = await Payment.find(
        {"invoice_id": str(invoice.id), "is_deleted": False}
    ).sort("+payment_date").to_list()
    payment_info = resolve_payment_breakdown(
        payments,
        payment_breakdown=getattr(invoice, "payment_breakdown", None),
        fallback_method=invoice.payment_method,
        fallback_paid=float(invoice.paid_amount or 0.0),
        payment_status=invoice.payment_status,
    )
    invoice_data["payment_methods"] = payment_info["payment_methods"]
    invoice_data["payment_breakdown"] = payment_info["payment_breakdown"]
    invoice_data["is_split_payment"] = payment_info["is_split_payment"]
    invoice_data["refunded_amount"] = payment_info["refunded_amount"]

    # Prefer bill-embedded payment history when present (clearest end-to-end trail).
    bill_doc = None
    if invoice.appointment_id:
        from app.models.bill import Bill

        bill_doc = await Bill.find_one(
            {"appointment_id": invoice.appointment_id, "is_deleted": False}
        )

    payment_history_payload: List[Dict[str, Any]] = []
    if bill_doc and bill_doc.payment_history:
        payment_history_payload = [
            {
                "installment_number": entry.installment_number,
                "amount": entry.amount,
                "method": entry.payment_method,
                "status_before": entry.status_before,
                "status_after": entry.status_after,
                "paid_amount_after": entry.paid_amount_after,
                "remaining_amount_after": entry.remaining_amount_after,
                "note": entry.note,
                "payment_date": entry.paid_at.isoformat() if entry.paid_at else None,
            }
            for entry in bill_doc.payment_history
        ]
    elif payments:
        running_paid = 0.0
        for idx, p in enumerate(payments, start=1):
            running_paid = float(p.paid_amount_after) if p.paid_amount_after is not None else round(running_paid + p.amount, 2)
            remaining_after = (
                float(p.remaining_amount_after)
                if p.remaining_amount_after is not None
                else round(max(float(invoice.total_amount or 0) - running_paid, 0.0), 2)
            )
            payment_history_payload.append(
                {
                    "installment_number": p.installment_number or idx,
                    "amount": p.amount,
                    "method": p.payment_method,
                    "status_before": None,
                    "status_after": p.status_after or invoice.payment_status,
                    "paid_amount_after": running_paid,
                    "remaining_amount_after": remaining_after,
                    "note": p.note,
                    "payment_date": p.payment_date.isoformat() if p.payment_date else None,
                }
            )

    from app.services.payment_summary import invoice_has_additive_tax

    has_additive_tax = invoice_has_additive_tax(invoice)
    if not has_additive_tax and float(invoice_data.get("tax_amount") or 0.0) > 0:
        invoice_data["tax_amount"] = 0.0

    tax_buckets: Dict[str, float] = {}
    services: List[Dict[str, Any]] = []
    products: List[Dict[str, Any]] = []
    for item in invoice.items:
        taxable = (item.unit_price * item.quantity) - item.discount
        item_tax = round(taxable * (item.tax_rate / 100.0), 2) if has_additive_tax else 0.0
        eff_tax_rate = item.tax_rate if has_additive_tax else 0.0
        if has_additive_tax:
            tax_key = f"{item.tax_rate:.2f}%"
            tax_buckets[tax_key] = round(tax_buckets.get(tax_key, 0.0) + item_tax, 2)

        item_payload = {
            "item_id": item.item_id,
            "name": item.name,
            "quantity": item.quantity,
            "unit_price": item.unit_price,
            "discount": item.discount,
            "tax_rate": eff_tax_rate,
            "tax_amount": item_tax,
            "staff_id": item.staff_id,
            "staff_name": item.staff_name,
            "line_total": round(taxable + item_tax, 2),
        }
        if item.item_type == "SERVICE":
            services.append(item_payload)
        else:
            products.append(item_payload)

    return success_response(
        "Bill detail retrieved successfully",
        data={
            **invoice_data,
            "salon_name": salon_name,
            "salon_phone": salon_phone,
            "salon_address": (
                ", ".join(str(v) for v in salon_address.values() if v)
                if isinstance(salon_address, dict)
                else salon_address
            ),
            "customer": {
                "id": str(customer.id) if customer else invoice.customer_id,
                "name": customer.full_name if customer else invoice.customer_name,
                "phone": customer.phone if customer else invoice.customer_phone,
                "email": customer.email if customer else None,
                "notes": customer.notes if customer else None,
            },
            "salon": {
                "id": str(salon.id) if salon else invoice.salon_id,
                "name": salon_name,
                "phone": salon_phone,
                "address": salon_address,
                "email": salon_email,
                "gst_number": None,
                "logo_url": None,
            },
            "services": services,
            "products": products,
            "tax_breakdown": [
                {"rate": rate, "amount": amount}
                for rate, amount in sorted(tax_buckets.items(), key=lambda x: x[0])
            ],
            "payments": [
                {
                    "id": str(p.id),
                    "amount": p.amount,
                    "method": p.payment_method,
                    "status": p.status,
                    "transaction_reference": p.transaction_reference,
                    "note": p.note,
                    "installment_number": p.installment_number,
                    "status_after": p.status_after,
                    "paid_amount_after": p.paid_amount_after,
                    "remaining_amount_after": p.remaining_amount_after,
                    "payment_date": p.payment_date.isoformat() if p.payment_date else None,
                }
                for p in payments
            ],
            "payment_history": payment_history_payload,
        },
    )

@router.post("/invoices", response_model=Invoice, status_code=status.HTTP_201_CREATED)
async def create_draft_invoice(
    payload: InvoiceCreate,
    current_user: User = Depends(PermissionChecker("billing.create"))
) -> Invoice:
    """Creates a fresh billing Invoice in DRAFT status, allowing subsequent modifications."""
    _, resolved_salon, _ = await resolve_branch_scope_or_raise(
        current_user, salon_id=payload.salon_id, allow_consolidated_owner=False
    )
    return await billing_service.create_draft_invoice(
        salon_id=resolved_salon or payload.salon_id,
        customer_id=payload.customer_id,
        appointment_id=payload.appointment_id,
        items_payload=[item.model_dump() for item in payload.items],
        tips_payload=[t.model_dump() for t in payload.tips],
    )


@router.put("/invoices/{id}", response_model=Invoice)
async def update_draft_invoice(
    id: str,
    payload: InvoiceUpdate,
    current_user: User = Depends(PermissionChecker("billing.create")),
) -> Invoice:
    """Updates items and/or tips on a DRAFT invoice before finalization."""
    invoice = await billing_service.invoice_repo.get(id)
    _assert_salon_scope(current_user, invoice.salon_id, getattr(invoice, "tenant_id", None))
    return await billing_service.update_draft_invoice(
        invoice_id=id,
        items_payload=[item.model_dump() for item in payload.items] if payload.items is not None else None,
        tips_payload=[t.model_dump() for t in payload.tips] if payload.tips is not None else None,
    )


@router.post("/invoices/{id}/cancel", response_model=Invoice)
async def cancel_invoice(
    id: str,
    payload: Optional[InvoiceCancelRequest] = None,
    current_user: User = Depends(PermissionChecker("billing.create")),
) -> Invoice:
    """Cancels/voids an invoice and reverses/adjusts associated staff tips."""
    invoice = await billing_service.invoice_repo.get(id)
    _assert_salon_scope(current_user, invoice.salon_id, getattr(invoice, "tenant_id", None))
    return await billing_service.cancel_invoice(
        invoice_id=id,
        reason=payload.reason if payload else None,
        actor_id=str(current_user.id),
    )


@router.delete("/invoices/{id}")
async def delete_invoice(
    id: str,
    current_user: User = Depends(PermissionChecker("billing.create")),
):
    """Deletes a DRAFT or unpaid invoice (blocked if paid or tips already paid out)."""
    invoice = await billing_service.invoice_repo.get(id)
    _assert_salon_scope(current_user, invoice.salon_id, getattr(invoice, "tenant_id", None))
    deleted = await billing_service.delete_invoice(
        invoice_id=id,
        actor_id=str(current_user.id),
    )
    return success_response("Invoice deleted successfully", data={"id": str(deleted.id)})


@router.get("/invoices/{id}/tips")
async def get_invoice_tips(
    id: str,
    current_user: User = Depends(PermissionChecker("billing.view")),
):
    """Retrieves persistent StaffTip ledger entries and adjustments for an invoice."""
    invoice = await billing_service.invoice_repo.get(id)
    _assert_salon_scope(current_user, invoice.salon_id, getattr(invoice, "tenant_id", None))
    tenant_id = await _resolve_tips_tenant_scope(current_user, invoice.salon_id)
    data = await tip_service.get_invoice_tips(invoice_id=id, tenant_id=tenant_id)
    return success_response("Invoice tips retrieved successfully", data=data)


@router.put("/invoices/{id}/tips")
async def update_invoice_tips(
    id: str,
    payload: InvoiceTipsUpdate,
    current_user: User = Depends(PermissionChecker("billing.create")),
):
    """Updates tips on a DRAFT invoice before finalization."""
    invoice = await billing_service.invoice_repo.get(id)
    _assert_salon_scope(current_user, invoice.salon_id, getattr(invoice, "tenant_id", None))
    updated = await billing_service.update_draft_invoice(
        invoice_id=id,
        tips_payload=[t.model_dump() for t in payload.tips],
    )
    return success_response("Invoice tips updated successfully", data=_invoice_to_dict(updated))


@router.post("/invoices/{id}/finalize", response_model=Invoice)
async def finalize_invoice(
    id: str,
    current_user: User = Depends(PermissionChecker("billing.create"))
) -> Invoice:
    """Finalizes invoice details, making prices, line items, and totals immutable."""
    invoice = await billing_service.invoice_repo.get(id)
    _assert_salon_scope(current_user, invoice.salon_id, getattr(invoice, "tenant_id", None))
    return await billing_service.finalize_invoice(invoice_id=id)


@router.post("/invoices/{id}/payments", response_model=PaymentRecordResponse, status_code=status.HTTP_201_CREATED)
async def record_invoice_payment(
    id: str,
    payload: PaymentCreate,
    current_user: User = Depends(PermissionChecker("billing.create"))
) -> PaymentRecordResponse:
    """
    Applies single or split payments (Cash, Card, UPI) to a finalized Invoice.
    Automatically closes invoice to PAID state on full settlement and prevents
    duplicate payment notifications on idempotent retries.
    """
    target_inv = await billing_service.invoice_repo.get(id)
    _assert_salon_scope(current_user, target_inv.salon_id, getattr(target_inv, "tenant_id", None))
    recorded_payments, invoice, was_replayed = await billing_service.record_payment_detailed(
        invoice_id=id,
        amount=payload.amount,
        payment_method=payload.payment_method,
        transaction_reference=payload.transaction_reference,
        payments=[p.model_dump() for p in payload.payments] if payload.payments is not None else None,
        idempotency_key=payload.idempotency_key,
    )
    primary = recorded_payments[0]
    total_recorded = round(sum(float(p.amount or 0.0) for p in recorded_payments), 2)

    if invoice and not was_replayed:
        tenant_id = tenant_context.get_tenant_id() or current_user.tenant_id
        recipients = await notification_service._tenant_users_for_roles(
            tenant_id,
            invoice.salon_id,
            ["salon_owner", "salon_admin", "salon_manager"],
        )
        await notification_service.create_event_notifications(
            tenant_id=tenant_id,
            salon_id=invoice.salon_id,
            recipients=recipients,
            title="Payment successful",
            body=f"Payment of {total_recorded:.2f} received for invoice {invoice.invoice_number}.",
            category="PAYMENT",
            notification_type="PAYMENT_SUCCESS",
            priority="HIGH",
            source_event="PAYMENT_SUCCESS",
            metadata={"invoice_id": id, "payment_id": str(primary.id)},
        )

    breakdown = list(getattr(invoice, "payment_breakdown", None) or [])
    return PaymentRecordResponse(
        id=str(primary.id),
        invoice_id=primary.invoice_id,
        salon_id=primary.salon_id,
        tenant_id=getattr(primary, "tenant_id", None),
        amount=primary.amount,
        payment_method=primary.payment_method,
        status=primary.status,
        transaction_reference=primary.transaction_reference,
        note=primary.note,
        installment_number=primary.installment_number,
        status_after=primary.status_after,
        paid_amount_after=primary.paid_amount_after,
        remaining_amount_after=primary.remaining_amount_after,
        refunded_amount=float(getattr(primary, "refunded_amount", 0.0) or 0.0),
        refund_reason=getattr(primary, "refund_reason", None),
        idempotency_key=getattr(primary, "idempotency_key", None),
        payment_date=primary.payment_date,
        created_at=getattr(primary, "created_at", None),
        updated_at=getattr(primary, "updated_at", None),
        payments=recorded_payments,
        payment_breakdown=breakdown,
        is_split_payment=len(breakdown) > 1 or (invoice.payment_method or "").upper() == "SPLIT",
        total_paid_in_request=total_recorded,
        invoice_paid_amount=round(float(invoice.paid_amount or 0.0), 2),
        invoice_remaining_amount=round(float(invoice.remaining_amount or 0.0), 2),
        invoice_payment_status=invoice.payment_status or "PENDING",
        idempotent_replay=was_replayed,
    )


@router.post("/payments/{id}/refund", response_model=Payment)
async def process_refund(
    id: str,
    payload: RefundCreate,
    current_user: User = Depends(PermissionChecker("billing.refund"))
) -> Payment:
    """Processes full or partial transaction refunds, balancing outstanding invoice aggregates."""
    payment = await billing_service.payment_repo.get(id)
    _assert_salon_scope(current_user, payment.salon_id, getattr(payment, "tenant_id", None))
    return await billing_service.record_refund(
        payment_id=id,
        amount=payload.amount,
        reason=payload.reason,
        idempotency_key=payload.idempotency_key,
    )


# ------------------------------------------------------------------ #
# Staff Tips Ledger, Payouts & Reporting Endpoints
# ------------------------------------------------------------------ #
async def _resolve_tips_tenant_scope(
    current_user: User, salon_id: Optional[str] = None
) -> str:
    norm_role = normalize_role(current_user.role)
    if norm_role == ROLE_SUPER_ADMIN:
        resolved = (salon_id or tenant_context.get_tenant_id() or "").strip()
        if not resolved or resolved == "system":
            raise HTTPException(status_code=400, detail="salon_id is required")
        return resolved
    restricted, user_tenant, user_branch = is_branch_restricted_user(current_user)
    cleaned_salon = (salon_id or "").strip()
    if restricted and cleaned_salon and cleaned_salon != user_branch and cleaned_salon != user_tenant:
        raise PermissionDeniedException(detail="Cross-branch access is not allowed")
    if cleaned_salon and user_tenant and cleaned_salon != user_tenant:
        branch_ok = False
        try:
            branch_doc = await Salon.find_one(
                {
                    "_id": PydanticObjectId(cleaned_salon),
                    "tenant_id": user_tenant,
                    "is_deleted": False,
                }
            )
            branch_ok = branch_doc is not None
        except Exception:
            branch_ok = False
        if not branch_ok:
            raise PermissionDeniedException(detail="Cross-salon access is not allowed")
    return user_tenant or cleaned_salon


def _assert_salon_scope(
    current_user: User,
    resource_salon_id: Optional[str],
    resource_tenant_id: Optional[str],
) -> None:
    assert_resource_branch_access(current_user, resource_salon_id, resource_tenant_id)


def _assert_can_payout_tips(current_user: User) -> None:
    norm_role = normalize_role(current_user.role)
    if norm_role not in {
        ROLE_SUPER_ADMIN,
        ROLE_SALON_OWNER,
        ROLE_SALON_ADMIN,
        ROLE_SALON_MANAGER,
    }:
        raise PermissionDeniedException(
            detail="You do not have permission to perform staff tip payouts"
        )


@router.get("/tips/summary")
async def get_tips_summary(
    salon_id: Optional[str] = Query(default=None),
    staff_id: Optional[str] = Query(default=None),
    period: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=2100),
    current_user: User = Depends(PermissionChecker("billing.view")),
):
    """Salon-level tip summary metrics with date and staff filters."""
    tenant_id = await _resolve_tips_tenant_scope(current_user, salon_id)
    data = await tip_service.get_summary(
        tenant_id=tenant_id,
        salon_id=salon_id or tenant_id,
        staff_id=staff_id,
        period=period,
        start_date=start_date,
        end_date=end_date,
        month=month,
        year=year,
    )
    return success_response("Tip summary retrieved successfully", data=data)


@router.get("/tips/staff-summary")
async def get_staff_tips_summary(
    salon_id: Optional[str] = Query(default=None),
    staff_id: Optional[str] = Query(default=None),
    period: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=2100),
    current_user: User = Depends(PermissionChecker("billing.view")),
):
    """Staff-wise aggregated tip balances (earned, collected, paid, pending, recovery due)."""
    tenant_id = await _resolve_tips_tenant_scope(current_user, salon_id)
    rows = await tip_service.get_staff_summary(
        tenant_id=tenant_id,
        salon_id=salon_id or tenant_id,
        staff_id=staff_id,
        period=period,
        start_date=start_date,
        end_date=end_date,
        month=month,
        year=year,
    )
    return success_response("Staff tip summary retrieved successfully", data=rows)


@router.get("/tips/ledger")
async def list_tips_ledger(
    salon_id: Optional[str] = Query(default=None),
    staff_id: Optional[str] = Query(default=None),
    collection_status: Optional[str] = Query(default=None),
    payout_status: Optional[str] = Query(default=None),
    period: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=2100),
    search: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(PermissionChecker("billing.view")),
):
    """Paginated staff-wise / invoice-wise tip ledger."""
    tenant_id = await _resolve_tips_tenant_scope(current_user, salon_id)
    data = await tip_service.list_ledger(
        tenant_id=tenant_id,
        salon_id=salon_id or tenant_id,
        staff_id=staff_id,
        collection_status=collection_status,
        payout_status=payout_status,
        period=period,
        start_date=start_date,
        end_date=end_date,
        month=month,
        year=year,
        search=search,
        page=page,
        limit=limit,
    )
    return success_response("Tip ledger retrieved successfully", data=data)


@router.get("/tips/invoices/{invoice_id}")
async def get_tips_by_invoice(
    invoice_id: str,
    current_user: User = Depends(PermissionChecker("billing.view")),
):
    """Retrieve persistent tip ledger records and adjustments for a given invoice."""
    invoice = await billing_service.invoice_repo.get(invoice_id)
    _assert_salon_scope(current_user, invoice.salon_id, getattr(invoice, "tenant_id", None))
    tenant_id = await _resolve_tips_tenant_scope(current_user, invoice.salon_id)
    data = await tip_service.get_invoice_tips(invoice_id=invoice_id, tenant_id=tenant_id)
    return success_response("Invoice tips retrieved successfully", data=data)


@router.post("/tips/payouts", status_code=status.HTTP_201_CREATED)
async def record_tip_payout(
    payload: TipPayoutCreate,
    current_user: User = Depends(PermissionChecker("billing.create")),
):
    """Records a full or partial tip payout to a staff member with strict safeguards."""
    _assert_can_payout_tips(current_user)
    tenant_id = await _resolve_tips_tenant_scope(current_user, payload.salon_id)
    effective_salon_id = (payload.salon_id or tenant_id).strip()
    payout = await tip_service.record_payout(
        salon_id=effective_salon_id,
        tenant_id=tenant_id,
        staff_id=payload.staff_id,
        payout_amount=payload.payout_amount,
        payment_method=payload.payment_method,
        payment_date=payload.payment_date,
        transaction_reference=payload.transaction_reference,
        notes=payload.notes,
        idempotency_key=payload.idempotency_key,
        tip_ids=payload.tip_ids,
        actor=current_user,
    )
    return success_response(
        "Tip payout recorded successfully",
        data=tip_service._payout_to_dict(payout),
        status_code=201,
    )


@router.get("/tips/payouts")
async def list_tip_payouts(
    salon_id: Optional[str] = Query(default=None),
    staff_id: Optional[str] = Query(default=None),
    period: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2000, le=2100),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(PermissionChecker("billing.view")),
):
    """Retrieve completed tip payout history."""
    tenant_id = await _resolve_tips_tenant_scope(current_user, salon_id)
    data = await tip_service.list_payouts(
        tenant_id=tenant_id,
        salon_id=salon_id or tenant_id,
        staff_id=staff_id,
        period=period,
        start_date=start_date,
        end_date=end_date,
        month=month,
        year=year,
        page=page,
        limit=limit,
    )
    return success_response("Tip payouts retrieved successfully", data=data)


@router.get("/tips/adjustments")
async def list_tip_adjustments(
    salon_id: Optional[str] = Query(default=None),
    staff_id: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(PermissionChecker("billing.view")),
):
    """Retrieve tip recovery/adjustment records generated by refunds or cancellations after payout."""
    tenant_id = await _resolve_tips_tenant_scope(current_user, salon_id)
    data = await tip_service.list_adjustments(
        tenant_id=tenant_id,
        salon_id=salon_id or tenant_id,
        staff_id=staff_id,
        status=status_filter,
        page=page,
        limit=limit,
    )
    return success_response("Tip adjustments retrieved successfully", data=data)


@router.post("/tips/adjustments/{adjustment_id}/settle")
async def settle_tip_adjustment(
    adjustment_id: str,
    payload: Optional[TipAdjustmentSettleRequest] = None,
    current_user: User = Depends(PermissionChecker("billing.create")),
):
    """Marks an open tip recovery adjustment as settled."""
    _assert_can_payout_tips(current_user)
    tenant_id = await _resolve_tips_tenant_scope(current_user, None)
    adj = await tip_service.settle_adjustment(
        adjustment_id=adjustment_id,
        tenant_id=tenant_id,
        actor=current_user,
        settlement_note=payload.settlement_note if payload else None,
    )
    return success_response(
        "Tip adjustment settled successfully",
        data=tip_service._adjustment_to_dict(adj),
    )
