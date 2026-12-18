import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from beanie import PydanticObjectId
from fastapi import APIRouter, BackgroundTasks, Depends, Query, status

from app.api.dependencies.auth import PermissionChecker, get_current_user
from app.api.dependencies.feature_lock import (
    require_any_feature_unlocked,
    require_feature_unlocked,
)
from app.auth.rbac_config import (
    ROLE_SALON_ADMIN,
    ROLE_SALON_MANAGER,
    ROLE_SALON_OWNER,
    ROLE_SUPER_ADMIN,
    normalize_role,
)
from app.core import tenant_context
from app.core.branch_scope import (
    assert_resource_branch_access,
    resolve_branch_scope_or_raise,
)
from app.core.exceptions import PermissionDeniedException, ResourceNotFoundException
from app.models.appointment import Appointment
from app.models.audit import AuditLog
from app.models.billing import Invoice
from app.models.brand import Brand
from app.models.customer import Customer
from app.models.product import Product
from app.models.salon_product import SalonProduct
from app.models.salon_service import SalonService
from app.models.service import Service
from app.models.staff import Staff
from app.models.user import User
from app.repositories.appointment import AppointmentRepository
from app.utils.user_name import user_display_name
from app.schemas.appointment import (
    AppointmentCreate,
    AppointmentPaymentUpdate,
    AppointmentResponse,
    AppointmentStatusUpdate,
    CustomerQuickCreate,
    FrontDeskAppointmentCreate,
    QuickAppointmentCreate,
)
from app.services.appointment import AppointmentService
from app.services.appointment_list_rows import (
    expand_appointment_items_to_list_rows,
    row_matches_search,
)
from app.services.payment_summary import (
    fetch_payments_by_invoice_ids,
    matches_payment_method_filter,
    resolve_payment_breakdown,
)
from app.services.customer_phone import (
    customer_display_name,
    duplicate_phone_message,
    find_client_by_phone,
    generate_client_reference_id,
)
from app.models.customer_membership import CustomerMembership
from app.services.customer_membership import (
    calculate_membership_dates_v2,
    get_salon_membership_settings,
)
from app.services.notifications import notification_service
from app.services.websocket import manager
from app.services.whatsapp import WhatsAppService
from app.utils.api_response import error_response, success_response
from app.utils.phone import PHONE_INVALID, PHONE_MISSING, normalize_mobile, phone_lookup_variants
from app.utils.timezone import (
    make_aware,
    now_utc,
    to_utc_iso,
    optional_to_utc_iso,
    format_ist_datetime,
    ist_day_range_utc,
    timezone,
    KOLKATA_TZ,
    to_ist,
    now_ist,
    combine_ist_datetime,
)

router = APIRouter()
appointment_service = AppointmentService()
appointment_repo = AppointmentRepository()
whatsapp_service = WhatsAppService()


def _normalize_client_phone(raw: str):
    normalized, err = normalize_mobile(raw)
    if err == PHONE_MISSING:
        return None, "Mobile number is required."
    if err == PHONE_INVALID or not normalized:
        return None, "Enter a valid mobile number."
    return normalized, None


def _client_search_or_clauses(term: str) -> List[dict]:
    """Build Mongo $or clauses that match phone, name parts, full name, or email."""
    escaped = re.escape(term)
    clauses: List[dict] = [
        {"phone": {"$regex": escaped, "$options": "i"}},
        {"first_name": {"$regex": escaped, "$options": "i"}},
        {"last_name": {"$regex": escaped, "$options": "i"}},
        {"email": {"$regex": escaped, "$options": "i"}},
        {
            "$expr": {
                "$regexMatch": {
                    "input": {
                        "$trim": {
                            "input": {
                                "$concat": [
                                    {"$ifNull": ["$first_name", ""]},
                                    " ",
                                    {"$ifNull": ["$last_name", ""]},
                                ]
                            }
                        }
                    },
                    "regex": escaped,
                    "options": "i",
                }
            }
        },
    ]

    parts = [p for p in term.split() if p]
    if len(parts) >= 2:
        first = re.escape(parts[0])
        last = re.escape(" ".join(parts[1:]))
        clauses.append(
            {
                "$and": [
                    {"first_name": {"$regex": first, "$options": "i"}},
                    {"last_name": {"$regex": last, "$options": "i"}},
                ]
            }
        )

    digits = re.sub(r"\D", "", term)
    if len(digits) >= 4:
        clauses.append({"phone": {"$regex": re.escape(digits)}})
        normalized, err = normalize_mobile(term)
        if not err and normalized:
            variants = phone_lookup_variants(normalized)
            clauses.append({"phone": {"$in": variants}})
            clauses.append({"phone": {"$regex": re.escape(normalized)}})

    return clauses


def _resolve_salon_scope(current_user: User, salon_id: Optional[str]) -> str:
    if current_user.role == "super_admin":
        resolved = (salon_id or "").strip()
        if not resolved:
            raise ResourceNotFoundException("Salon is required")
        return resolved
    resolved = str(current_user.tenant_id or "").strip()
    if not resolved:
        raise ResourceNotFoundException("Salon is required")
    return resolved


def _effective_tenant_id(current_user: User) -> Optional[str]:
    if current_user.role == "super_admin":
        return tenant_context.get_tenant_id()
    return str(current_user.tenant_id or "").strip() or None


def _can_manage_membership(current_user: User) -> bool:
    return normalize_role(current_user.role) in {
        ROLE_SUPER_ADMIN,
        ROLE_SALON_OWNER,
        ROLE_SALON_ADMIN,
        ROLE_SALON_MANAGER,
    }


def _can_edit_appointment(current_user: User) -> bool:
    return normalize_role(current_user.role) in {
        ROLE_SUPER_ADMIN,
        ROLE_SALON_OWNER,
        ROLE_SALON_ADMIN,
        ROLE_SALON_MANAGER,
    }


def _customer_response(customer: Customer) -> dict:
    return {
        "id": str(customer.id),
        "name": customer.full_name.strip(),
        "phone": customer.phone,
        "email": customer.email,
        "gender": customer.gender,
        "dob": optional_to_utc_iso(customer.dob),
        "anniversary_date": optional_to_utc_iso(getattr(customer, "anniversary_date", None)),
        "is_member": bool(getattr(customer, "is_member", False)),
    }


def _format_appointment_item(
    appointment: Appointment,
    customer: Optional[Customer] = None,
    staff: Optional[User] = None,
    whatsapp_status: str = "pending",
) -> dict:
    staff_name = None
    if staff:
        staff_name = user_display_name(staff)

    customer_name = "Deleted Customer"
    customer_phone = ""
    customer_is_member = False
    customer_email = None
    customer_gender = None
    if customer:
        customer_name = customer.full_name.strip() or "Unnamed Customer"
        customer_phone = customer.phone or ""
        customer_is_member = bool(getattr(customer, "is_member", False))
        raw_email = getattr(customer, "email", None)
        customer_email = raw_email if isinstance(raw_email, str) else None
        raw_gender = getattr(customer, "gender", None)
        customer_gender = raw_gender if isinstance(raw_gender, str) else None

    return {
        "id": str(appointment.id),
        "salon_id": appointment.salon_id,
        "customer_id": appointment.customer_id,
        "customer_name": customer_name,
        "customer_phone": customer_phone,
        "customer_is_member": customer_is_member,
        "customer_email": customer_email,
        "customer_gender": customer_gender,
        "staff_id": appointment.staff_id,
        "staff_name": staff_name,
        "appointment_date": getattr(appointment, "appointment_date", None) or (to_ist(appointment.start_datetime).strftime("%Y-%m-%d") if getattr(appointment, "start_datetime", None) else None),
        "appointment_time": getattr(appointment, "appointment_time", None) or (to_ist(appointment.start_datetime).strftime("%H:%M") if getattr(appointment, "start_datetime", None) else None),
        "start_datetime": to_utc_iso(appointment.start_datetime),
        "end_datetime": to_utc_iso(appointment.end_datetime),
        "total_price": appointment.total_price,
        "status": appointment.status,
        "notes": appointment.notes,
        "booking_source": appointment.booking_source,
        "payment_type": appointment.payment_type,
        "payment_status": appointment.payment_status,
        "paid_amount": appointment.paid_amount,
        "tip_amount": round(float(getattr(appointment, "tip_amount", 0.0) or 0.0), 2),
        "tips": [
            {
                "tip_id": getattr(t, "tip_id", None),
                "staff_id": t.staff_id,
                "staff_name": t.staff_name,
                "amount": round(float(t.amount or 0.0), 2),
            }
            for t in (getattr(appointment, "tips", None) or [])
        ],
        "whatsapp_status": whatsapp_status,
        "services": [
            {
                "service_id": service.service_id,
                "name": service.name,
                "price": service.price,
                "duration_minutes": service.duration_minutes,
                "tax_rate": service.tax_rate,
                "pricing_type": getattr(service, "pricing_type", None),
                "staff_id": service.staff_id,
                "staff_name": service.staff_name,
            }
            for service in appointment.services
        ],
        "products": [
            {
                "product_id": product.product_id,
                "salon_product_id": getattr(product, "salon_product_id", None)
                if isinstance(getattr(product, "salon_product_id", None), str)
                else None,
                "brand_id": getattr(product, "brand_id", None)
                if isinstance(getattr(product, "brand_id", None), str)
                else None,
                "name": product.name,
                "price": product.price,
                "tax_rate": product.tax_rate,
                "quantity": max(int(getattr(product, "quantity", 1) or 1), 1),
                "staff_id": product.staff_id,
                "staff_name": product.staff_name,
            }
            for product in appointment.products
        ],
    }


async def _resolve_staff_user_map(raw_staff_ids: set[str]) -> Dict[str, User]:
    """Resolve both User IDs and Staff document IDs to active User records."""
    staff_user_map: Dict[str, User] = {}
    oids: List[PydanticObjectId] = []
    for sid in raw_staff_ids:
        if not sid:
            continue
        try:
            oids.append(PydanticObjectId(sid))
        except Exception:
            continue
    if not oids:
        return staff_user_map

    users = await User.find({"_id": {"$in": oids}, "is_deleted": False}).to_list()
    for user_doc in users:
        staff_user_map[str(user_doc.id)] = user_doc

    unresolved_oids = [oid for oid in oids if str(oid) not in staff_user_map]
    if unresolved_oids:
        staff_docs = await Staff.find({"_id": {"$in": unresolved_oids}, "is_deleted": False}).to_list()
        linked_user_oids: List[PydanticObjectId] = []
        staff_to_user_id: Dict[str, str] = {}
        for staff_doc in staff_docs:
            if staff_doc.user_id:
                try:
                    linked_user_oids.append(PydanticObjectId(staff_doc.user_id))
                    staff_to_user_id[str(staff_doc.id)] = str(staff_doc.user_id)
                except Exception:
                    continue
        if linked_user_oids:
            linked_users = await User.find({"_id": {"$in": linked_user_oids}, "is_deleted": False}).to_list()
            user_by_id = {str(u.id): u for u in linked_users}
            for staff_doc_id, user_id_str in staff_to_user_id.items():
                user_doc = user_by_id.get(user_id_str)
                if user_doc:
                    staff_user_map[staff_doc_id] = user_doc
    return staff_user_map


async def _build_salon_service_lookup(salon_ids: set[str]) -> Dict[tuple[str, str], str]:
    """Map (salon_id, service_id_or_salon_service_id) -> salon_service_id for active catalog rows."""
    cleaned_salon_ids = [sid for sid in salon_ids if sid]
    if not cleaned_salon_ids:
        return {}
    salon_services = await SalonService.find(
        {
            "salon_id": {"$in": cleaned_salon_ids},
            "is_deleted": False,
            "status": "ACTIVE",
        }
    ).to_list()
    lookup: Dict[tuple[str, str], str] = {}
    for ss in salon_services:
        ss_id = str(ss.id)
        lookup[(ss.salon_id, ss_id)] = ss_id
        if ss.service_id:
            lookup[(ss.salon_id, ss.service_id)] = ss_id
    return lookup


def _enrich_appointment_payload(
    item_dict: dict,
    appointment: Appointment,
    staff_user_map: Dict[str, User],
    salon_service_map: Dict[tuple[str, str], str],
) -> dict:
    """Attach resolved User staff IDs and salon_service_ids for billing prefill."""
    appt_staff_user = staff_user_map.get(str(appointment.staff_id)) if appointment.staff_id else None
    item_dict["staff_user_id"] = str(appt_staff_user.id) if appt_staff_user else None
    if not item_dict.get("staff_name") and appt_staff_user:
        item_dict["staff_name"] = user_display_name(appt_staff_user)

    for svc in item_dict.get("services") or []:
        raw_staff_id = svc.get("staff_id") or appointment.staff_id
        svc_user = staff_user_map.get(str(raw_staff_id)) if raw_staff_id else None
        svc["staff_id"] = raw_staff_id
        svc["staff_user_id"] = str(svc_user.id) if svc_user else None
        if not svc.get("staff_name") and svc_user:
            svc["staff_name"] = user_display_name(svc_user)
        svc_id = str(svc.get("service_id") or "")
        svc["salon_service_id"] = salon_service_map.get((appointment.salon_id, svc_id))

    for prod in item_dict.get("products") or []:
        raw_staff_id = prod.get("staff_id") or appointment.staff_id
        prod_user = staff_user_map.get(str(raw_staff_id)) if raw_staff_id else None
        prod["staff_id"] = raw_staff_id
        prod["staff_user_id"] = str(prod_user.id) if prod_user else None
        if not prod.get("staff_name") and prod_user:
            prod["staff_name"] = user_display_name(prod_user)

    return item_dict


async def _appointment_response(appointment: Appointment) -> dict:
    customer = None
    if appointment.customer_id:
        try:
            customer = await Customer.find_one(
                {"_id": PydanticObjectId(appointment.customer_id), "is_deleted": False}
            )
        except Exception:
            customer = None

    raw_staff_ids: set[str] = set()
    if appointment.staff_id:
        raw_staff_ids.add(str(appointment.staff_id))
    for svc in appointment.services or []:
        if svc.staff_id:
            raw_staff_ids.add(str(svc.staff_id))
    for prod in appointment.products or []:
        if prod.staff_id:
            raw_staff_ids.add(str(prod.staff_id))

    staff_user_map = await _resolve_staff_user_map(raw_staff_ids)
    staff = staff_user_map.get(str(appointment.staff_id)) if appointment.staff_id else None
    salon_service_map = await _build_salon_service_lookup(
        {appointment.salon_id} if appointment.salon_id else set()
    )

    whatsapp_status = await whatsapp_service.latest_status_for_appointment(str(appointment.id))
    item_dict = _format_appointment_item(appointment, customer, staff, whatsapp_status)
    item_dict = _enrich_appointment_payload(item_dict, appointment, staff_user_map, salon_service_map)

    inv_obj = None
    inv_payments: list = []
    try:
        from app.models.billing import Invoice, Payment

        inv_obj = await Invoice.find_one({"appointment_id": str(appointment.id), "is_deleted": False})
        if inv_obj is not None and getattr(inv_obj, "id", None):
            inv_payments = await Payment.find(
                {"invoice_id": str(inv_obj.id), "is_deleted": False}
            ).sort("+payment_date").to_list()
    except Exception:
        inv_obj = None
        inv_payments = []

    payment_info = resolve_payment_breakdown(
        inv_payments,
        payment_history=getattr(appointment, "payment_history", None),
        payment_breakdown=getattr(inv_obj, "payment_breakdown", None) or getattr(appointment, "payment_breakdown", None),
        fallback_method=(inv_obj.payment_method if inv_obj else None) or item_dict.get("payment_type"),
        fallback_paid=float(
            inv_obj.paid_amount
            if inv_obj is not None and getattr(inv_obj, "paid_amount", None) is not None
            else (item_dict.get("paid_amount") or 0.0)
        ),
        payment_status=(inv_obj.payment_status if inv_obj else None) or item_dict.get("payment_status"),
    )
    item_dict["payment_methods"] = payment_info["payment_methods"]
    item_dict["payment_breakdown"] = payment_info["payment_breakdown"]
    item_dict["is_split_payment"] = payment_info["is_split_payment"]
    item_dict["refunded_amount"] = payment_info["refunded_amount"]
    return item_dict


async def _batch_appointment_responses(appointments: List[Appointment]) -> List[dict]:
    if not appointments:
        return []

    # 1. Batch fetch Customers
    customer_oids = set()
    for appt in appointments:
        if appt.customer_id:
            try:
                customer_oids.add(PydanticObjectId(appt.customer_id))
            except Exception:
                pass
    customer_map: Dict[str, Customer] = {}
    if customer_oids:
        customers = await Customer.find(
            {"_id": {"$in": list(customer_oids)}, "is_deleted": False}
        ).to_list()
        for c in customers:
            customer_map[str(c.id)] = c

    # 2. Batch fetch Staff
    staff_oids = set()
    for appt in appointments:
        if appt.staff_id:
            try:
                staff_oids.add(PydanticObjectId(appt.staff_id))
            except Exception:
                pass
    staff_map: Dict[str, User] = {}
    if staff_oids:
        users = await User.find(
            {"_id": {"$in": list(staff_oids)}, "is_deleted": False}
        ).to_list()
        for u in users:
            staff_map[str(u.id)] = u

    # 3. Batch fetch WhatsApp statuses
    appt_ids = [str(appt.id) for appt in appointments if appt.id]
    whatsapp_statuses = await whatsapp_service.latest_statuses_for_appointments(appt_ids)

    # 4. Construct formatted responses in exact original order
    results = []
    for appt in appointments:
        cust = customer_map.get(str(appt.customer_id)) if appt.customer_id else None
        stf = staff_map.get(str(appt.staff_id)) if appt.staff_id else None
        ws = whatsapp_statuses.get(str(appt.id), "pending")
        results.append(_format_appointment_item(appt, cust, stf, ws))
    return results


@router.get("/clients", dependencies=[Depends(require_any_feature_unlocked("billing", "appointments"))])
async def search_clients(
    search: str = Query(default="", min_length=1),
    current_user: User = Depends(PermissionChecker("appointments.view")),
):
    term = search.strip()
    if not term:
        return success_response("Clients retrieved successfully", data=[])

    query: dict = {
        "$or": _client_search_or_clauses(term),
        "is_deleted": False,
    }
    effective_tenant_id = _effective_tenant_id(current_user)
    if effective_tenant_id:
        query["tenant_id"] = effective_tenant_id
    
    customers = await Customer.find(query).limit(50).to_list()

    def get_relevance_score(c: Customer) -> tuple:
        term_lower = term.lower()
        full_name_lower = c.full_name.strip().lower()
        first_name_lower = (c.first_name or "").strip().lower()
        last_name_lower = (c.last_name or "").strip().lower()
        phone = c.phone or ""
        email_lower = (c.email or "").strip().lower()
        
        digits_term = re.sub(r"\D", "", term)
        
        # 1. Exact phone number match
        if digits_term and (phone == term or phone == digits_term):
            return (0, 0, len(phone))
        
        # 2. Phone number starts with search text
        if digits_term and phone.startswith(digits_term):
            return (1, 0, len(phone))
        if phone.startswith(term):
            return (1, 1, len(phone))
            
        # 3. Exact client name match
        if full_name_lower == term_lower:
            return (2, 0, len(full_name_lower))
            
        # 4. Client name starts with search text
        if full_name_lower.startswith(term_lower) or first_name_lower.startswith(term_lower):
            return (3, 0, len(full_name_lower))
        if last_name_lower.startswith(term_lower):
            return (3, 1, len(full_name_lower))
            
        # 5. Client name contains search text
        if term_lower in full_name_lower:
            idx = full_name_lower.find(term_lower)
            return (4, idx, len(full_name_lower))
            
        # 6. Other partial matches
        if term_lower in phone or (digits_term and digits_term in phone):
            return (5, 0, len(phone))
        if term_lower in email_lower:
            return (5, 1, len(email_lower))
            
        return (6, 0, len(full_name_lower))

    customers.sort(key=get_relevance_score)
    top_customers = customers[:10]

    return success_response("Clients retrieved successfully", data=[_customer_response(c) for c in top_customers])


@router.get("/clients/generate-id", dependencies=[Depends(require_any_feature_unlocked("billing", "appointments"))])
async def generate_appointment_client_id(
    current_user: User = Depends(PermissionChecker("appointments.create")),
):
    """Generate a unique alphanumeric client reference ID (CL-XXXXXX)."""
    tenant_id = _effective_tenant_id(current_user)
    client_id = await generate_client_reference_id(tenant_id)
    return success_response(
        "Client ID generated successfully",
        data={"client_id": client_id},
    )


@router.get("/clients/check-phone", dependencies=[Depends(require_any_feature_unlocked("billing", "appointments"))])
async def check_client_phone(
    phone: str = Query(..., min_length=5, max_length=20),
    current_user: User = Depends(PermissionChecker("appointments.create")),
):
    """Pre-submit duplicate phone check for Appointment Quick Add Client."""
    tenant_id = _effective_tenant_id(current_user)
    normalized, norm_err = _normalize_client_phone(phone)
    if norm_err or not normalized:
        return success_response(
            "Phone checked",
            data={"exists": False, "clientName": None, "valid": False, "message": norm_err},
        )
    existing = await find_client_by_phone(normalized, tenant_id)
    if existing:
        name = customer_display_name(existing)
        return success_response(
            "Phone already registered",
            data={
                "exists": True,
                "clientName": name,
                "valid": True,
                "message": duplicate_phone_message(name),
            },
        )
    return success_response(
        "Phone available",
        data={"exists": False, "clientName": None, "valid": True, "message": None},
    )


@router.post("/clients", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_any_feature_unlocked("billing", "appointments"))])
async def create_client(
    payload: CustomerQuickCreate,
    current_user: User = Depends(PermissionChecker("appointments.create")),
):
    if payload.is_member and not _can_manage_membership(current_user):
        raise PermissionDeniedException(
            detail="Only Salon Owner, Admin or Manager can mark a client as a member"
        )

    normalized_phone, phone_err = _normalize_client_phone(payload.phone)
    if phone_err or not normalized_phone:
        return error_response(
            phone_err or "Enter a valid mobile number.",
            errors={"phone": [phone_err or "Enter a valid mobile number."]},
            status_code=422,
        )

    tenant_id = _effective_tenant_id(current_user)
    existing = await find_client_by_phone(normalized_phone, tenant_id)
    if existing:
        name = customer_display_name(existing)
        message = duplicate_phone_message(name)
        return error_response(
            message,
            errors={"phone": [message]},
            status_code=409,
        )

    dob_dt: Optional[datetime] = None
    if payload.dob:
        try:
            dob_dt = datetime.fromisoformat(payload.dob)
        except ValueError:
            pass

    anniversary_dt: Optional[datetime] = None
    if payload.anniversary_date:
        try:
            anniversary_dt = datetime.fromisoformat(payload.anniversary_date)
        except ValueError:
            pass

    is_mem = bool(payload.is_member)
    start_date, end_date = None, None
    duration_num, duration_unit = None, None

    if is_mem:
        if payload.membership_duration_number and payload.membership_duration_unit:
            duration_num = payload.membership_duration_number
            duration_unit = payload.membership_duration_unit.strip().capitalize()
            if not duration_unit.endswith("s"):
                duration_unit += "s"
        else:
            settings = await get_salon_membership_settings(tenant_id)
            duration_num = settings.default_duration_number
            duration_unit = settings.default_duration_unit

        start_dt = None
        if payload.membership_start_date:
            try:
                start_dt = datetime.fromisoformat(payload.membership_start_date.strip())
            except ValueError:
                pass

        start_date, end_date = calculate_membership_dates_v2(
            start_date=start_dt,
            duration_number=duration_num,
            duration_unit=duration_unit,
        )

        if payload.membership_end_date and payload.membership_end_date.strip():
            try:
                raw_dt = datetime.fromisoformat(payload.membership_end_date.strip().replace("Z", "+00:00"))
                target_day = to_ist(raw_dt).date() if raw_dt.tzinfo else raw_dt.date()
                _, end_date = ist_day_range_utc(target_day, tz=KOLKATA_TZ)
            except ValueError:
                pass

    name_parts = payload.name.strip().split(maxsplit=1)
    customer = Customer(
        first_name=name_parts[0],
        last_name=name_parts[1] if len(name_parts) > 1 else "",
        phone=normalized_phone,
        email=payload.email.strip() if payload.email else None,
        gender=payload.gender,
        dob=dob_dt,
        anniversary_date=anniversary_dt,
        is_member=is_mem,
        membership_status=(
            "ACTIVE"
            if (is_mem and (end_date is None or make_aware(end_date) >= now_utc()))
            else ("EXPIRED" if is_mem else "NON_MEMBER")
        ),
        membership_start_date=start_date,
        membership_end_date=end_date,
        membership_duration=duration_num,
        membership_duration_unit=duration_unit,
        membership_type="Standard Membership" if is_mem else None,
        membership_created_by=str(current_user.id) if is_mem else None,
        membership_created_at=now_utc() if is_mem else None,
        membership_updated_at=now_utc() if is_mem else None,
        tenant_id=tenant_id,
    )
    await customer.insert()

    if is_mem:
        membership_record = CustomerMembership(
            customer_id=str(customer.id),
            membership_type="Standard Membership",
            membership_start_date=start_date,
            membership_end_date=end_date,
            duration_number=duration_num,
            duration_unit=duration_unit,
            status="ACTIVE",
            tenant_id=customer.tenant_id,
            created_by_name=user_display_name(current_user),
        )
        await membership_record.insert()

    return success_response("Client created successfully", data=_customer_response(customer), status_code=201)


@router.get("/clients/{customer_id}/history", dependencies=[Depends(require_feature_unlocked("billing"))])
async def get_client_history(
    customer_id: str,
    salon_id: Optional[str] = Query(default=None),
    current_user: User = Depends(PermissionChecker("appointments.view")),
):
    resolved_salon_id = None
    if salon_id:
        resolved_salon_id = _resolve_salon_scope(current_user, salon_id)

    customer = await appointment_service.get_customer_for_history(
        customer_id=customer_id,
        current_user=current_user,
        salon_id=resolved_salon_id,
    )
    history = await appointment_repo.get_customer_history_for_salon(
        str(customer.id),
        salon_id=resolved_salon_id,
        limit=5,
    )
    return success_response(
        "Client history retrieved successfully",
        data=await appointment_service.build_history_responses_batch(history, customer=customer),
    )


@router.get("/services", dependencies=[Depends(require_feature_unlocked("billing"))])
async def list_services(
    current_user: User = Depends(PermissionChecker("appointments.view")),
):
    query = {"is_deleted": False, "is_active": True}
    effective_tenant_id = _effective_tenant_id(current_user)
    if effective_tenant_id:
        query["tenant_id"] = effective_tenant_id
    services = await Service.find(query).sort("name").to_list()
    return success_response(
        "Services retrieved successfully",
        data=[
            {
                "id": str(service.id),
                "name": service.name,
                "category": service.category,
                "price": service.price,
                "duration_minutes": service.duration_minutes,
            }
            for service in services
        ],
    )


@router.get("/salon-services", dependencies=[Depends(require_feature_unlocked("billing"))])
async def list_salon_services_for_appointments(
    salon_id: Optional[str] = Query(default=None),
    current_user: User = Depends(PermissionChecker("appointments.view")),
):
    resolved_salon_id = _resolve_salon_scope(current_user, salon_id)
    salon_services = await SalonService.find(
        SalonService.salon_id == resolved_salon_id,
        SalonService.is_deleted == False,
        SalonService.status == "ACTIVE",
    ).sort("-created_at").to_list()

    master_service_ids = []
    for service in salon_services:
        if not service.service_id:
            continue
        try:
            master_service_ids.append(PydanticObjectId(service.service_id))
        except Exception:
            continue
    master_services = []
    if master_service_ids:
        master_services = await Service.find(
            {"_id": {"$in": master_service_ids}, "is_deleted": False}
        ).to_list()
    master_service_map = {str(item.id): item for item in master_services}

    payload = []
    for salon_service in salon_services:
        service_name = (
            master_service_map.get(salon_service.service_id).name
            if salon_service.service_id and master_service_map.get(salon_service.service_id)
            else salon_service.custom_service_name
        ) or "-"
        payload.append(
            {
                "salon_service_id": str(salon_service.id),
                "service_name": service_name,
                "price": salon_service.price,
                "member_price": getattr(salon_service, "member_price", None),
                "service_id": salon_service.service_id,
            }
        )

    return success_response("Salon services retrieved successfully", data=payload)


@router.get("/salon-products", dependencies=[Depends(require_feature_unlocked("billing"))])
async def list_salon_products_for_appointments(
    salon_id: Optional[str] = Query(default=None),
    current_user: User = Depends(PermissionChecker("appointments.view")),
):
    resolved_salon_id = _resolve_salon_scope(current_user, salon_id)
    
    # Ensure inventory is created and synchronized
    from app.services.inventory import InventoryService
    inventory_service = InventoryService()
    await inventory_service._ensure_salon_products_inventory(resolved_salon_id)

    salon_products = await SalonProduct.find(
        SalonProduct.salon_id == resolved_salon_id,
        SalonProduct.is_deleted == False,
        SalonProduct.status == "ACTIVE",
    ).sort("-created_at").to_list()

    master_product_ids = []
    for product in salon_products:
        if not product.product_id:
            continue
        try:
            master_product_ids.append(PydanticObjectId(product.product_id))
        except Exception:
            continue
    master_products = []
    if master_product_ids:
        master_products = await Product.find(
            {"_id": {"$in": master_product_ids}, "is_deleted": False}
        ).to_list()
    master_product_map = {str(item.id): item for item in master_products}
    brand_ids = []
    for product in salon_products:
        if not product.brand_id:
            continue
        try:
            brand_ids.append(PydanticObjectId(product.brand_id))
        except Exception:
            continue
    brands = []
    if brand_ids:
        brands = await Brand.find({"_id": {"$in": brand_ids}, "is_deleted": False}).to_list()
    brand_map = {str(item.id): item for item in brands}

    from app.models.inventory import ProductInventory
    inventories = await ProductInventory.find(
        {"salon_id": resolved_salon_id, "is_deleted": False}
    ).to_list()
    inventory_map = {(inv.product_id, inv.brand_id): inv.stock_quantity for inv in inventories}

    payload = []
    for salon_product in salon_products:
        base_product_name = (
            master_product_map.get(salon_product.product_id).name
            if salon_product.product_id and master_product_map.get(salon_product.product_id)
            else salon_product.custom_product_name
        ) or "-"
        brand_name = (
            brand_map.get(salon_product.brand_id).name
            if salon_product.brand_id and brand_map.get(salon_product.brand_id)
            else salon_product.custom_brand_name
        )
        product_name = (
            f"{base_product_name} ({brand_name})" if brand_name else base_product_name
        )
        stock_qty = inventory_map.get((salon_product.product_id, salon_product.brand_id), 0)
        payload.append(
            {
                "salon_product_id": str(salon_product.id),
                "product_name": product_name,
                "price": salon_product.price,
                "product_id": salon_product.product_id,
                "brand_id": salon_product.brand_id,
                "brand_name": brand_name,
                "stock_quantity": stock_qty,
            }
        )

    return success_response("Salon products retrieved successfully", data=payload)


@router.get("/staff", dependencies=[Depends(require_feature_unlocked("billing"))])
async def list_staff_users(
    current_user: User = Depends(PermissionChecker("appointments.view")),
):
    query = {
        "role": {"$in": ["salon_manager", "employee"]},
        "is_active": True,
        "is_deleted": False,
    }
    effective_tenant_id = _effective_tenant_id(current_user)
    if effective_tenant_id:
        query["tenant_id"] = effective_tenant_id
    staff = await User.find(query).sort("first_name").to_list()
    return success_response(
        "Staff retrieved successfully",
        data=[
            {
                "id": str(user.id),
                "name": user_display_name(user),
                "role": user.role,
            }
            for user in staff
        ],
    )


QUEUE_ACTIVE_STATUSES = {"BOOKED", "CHECKED_IN", "IN_PROGRESS"}
QUEUE_ALL_STATUSES = QUEUE_ACTIVE_STATUSES | {"COMPLETED", "CANCELLED", "NO_SHOW"}


@router.get("/frontdesk/today", dependencies=[Depends(require_feature_unlocked("billing"))])
async def get_frontdesk_today(
    salon_id: Optional[str] = Query(default=None),
    salon_id_camel: Optional[str] = Query(default=None, alias="salonId"),
    branch_id: Optional[str] = Query(default=None),
    branch_id_camel: Optional[str] = Query(default=None, alias="branchId"),
    status_filter: Optional[str] = Query(default=None),
    include_completed: bool = Query(default=False, description="Include COMPLETED and CANCELLED appointments"),
    current_user: User = Depends(PermissionChecker("appointments.view")),
):
    """
    Returns today's appointment queue for a salon.
    By default only returns active queue items (BOOKED, CHECKED_IN, IN_PROGRESS).
    Pass include_completed=true to also show COMPLETED/CANCELLED appointments.
    """
    req_salon = salon_id or salon_id_camel
    req_branch = branch_id or branch_id_camel
    eff_tenant, eff_salon, _ = await resolve_branch_scope_or_raise(
        current_user,
        salon_id=req_salon,
        branch_id=req_branch,
        allow_consolidated_owner=True,
    )
    now = now_ist()
    start_dt = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    end_dt = (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).astimezone(timezone.utc)
    appointments = await appointment_repo.get_branch_calendar(
        salon_id=eff_salon,
        start_range=start_dt,
        end_range=end_dt,
        tenant_id=eff_tenant,
    )

    if status_filter:
        appointments = [
            item for item in appointments if item.status == status_filter.upper()
        ]
    elif not include_completed:
        appointments = [
            item for item in appointments if item.status in QUEUE_ACTIVE_STATUSES
        ]

    # Sort by start_datetime ascending for proper queue ordering
    appointments.sort(key=lambda a: a.start_datetime)

    return success_response(
        "Appointments retrieved successfully",
        data=await _batch_appointment_responses(appointments),
    )


@router.post("/frontdesk", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_feature_unlocked("billing"))])
async def create_frontdesk_booking(
    payload: FrontDeskAppointmentCreate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(PermissionChecker("appointments.create")),
):
    _, resolved_salon, _ = await resolve_branch_scope_or_raise(
        current_user, salon_id=payload.salon_id, allow_consolidated_owner=False
    )
    target_salon_id = resolved_salon or payload.salon_id
    appt = await appointment_service.create_frontdesk_appointment(
        salon_id=target_salon_id,
        customer_id=payload.customer_id,
        start_datetime=payload.start_datetime,
        services=[item.model_dump() for item in payload.services],
        products=[item.model_dump() for item in payload.products],
        tips=[item.model_dump() for item in payload.tips],
        payment_type=payload.payment_type,
        payment_status=payload.payment_status,
        paid_amount=payload.paid_amount,
        total_amount=payload.total_amount,
        notes=payload.notes,
        booking_source=payload.booking_source,
        appointment_id=payload.appointment_id,
        send_whatsapp=payload.send_whatsapp,
        send_bill_pdf=payload.send_bill_pdf,
        payments=[p.model_dump() for p in payload.payments] if payload.payments is not None else None,
        idempotency_key=payload.idempotency_key,
    )
    await manager.broadcast_to_salon(
        tenant_id=_effective_tenant_id(current_user),
        salon_id=payload.salon_id,
        message={
            "event": "BOOKING_CREATED",
            "salon_id": payload.salon_id,
            "appointment_id": str(appt.id),
            "start_time": to_utc_iso(appt.start_datetime),
            "staff_id": appt.staff_id,
        },
    )
    recipients = await notification_service._tenant_users_for_roles(
        _effective_tenant_id(current_user),
        payload.salon_id,
        ["salon_owner", "salon_admin", "salon_manager"],
    )
    await notification_service.create_event_notifications(
        tenant_id=_effective_tenant_id(current_user),
        salon_id=payload.salon_id,
        recipients=recipients,
        title="New appointment created",
        body="A new front desk appointment has been created.",
        category="APPOINTMENT",
        notification_type="APPOINTMENT_CREATED",
        source_event="APPOINTMENT_CREATED",
        metadata={"appointment_id": str(appt.id)},
    )
    # Always send WhatsApp message immediately on POS submission
    background_tasks.add_task(whatsapp_service.send_on_appointment_submit, str(appt.id))
    return success_response("Appointment created successfully", data=await _appointment_response(appt), status_code=201)



@router.post("/quick", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_feature_unlocked("appointments"))])
async def create_quick_appointment(
    payload: QuickAppointmentCreate,
    current_user: User = Depends(get_current_user),
):
    """
    Creates a quick appointment register entry for upcoming customer appointments.
    Restricted to Super Admin, Salon Owner, and Salon Manager roles.
    Auto-links or creates Customer by mobile number.
    """
    from app.auth.rbac_config import ROLE_SUPER_ADMIN, ROLE_SALON_OWNER, ROLE_SALON_MANAGER, normalize_role
    
    role = normalize_role(current_user.role)
    if role not in {ROLE_SUPER_ADMIN, ROLE_SALON_OWNER, ROLE_SALON_MANAGER, "admin"}:
        raise PermissionDeniedException("Only Super Admin, Salon Owner, and Manager can create appointments.")
        
    phone, phone_err = _normalize_client_phone(payload.phone)
    if phone_err:
        return error_response(phone_err, status_code=400)
        
    effective_tenant = _effective_tenant_id(current_user)
    
    # Lookup or create customer
    customer = await find_client_by_phone(phone, effective_tenant)
    if not customer:
        name_parts = payload.customer_name.strip().split(" ", 1)
        first_name = name_parts[0]
        last_name = name_parts[1] if len(name_parts) > 1 else ""
        customer = Customer(
            tenant_id=effective_tenant,
            first_name=first_name,
            last_name=last_name,
            phone=phone,
            is_member=False,
            notes="Auto-created via quick appointment"
        )
        await customer.insert()
    else:
        # Update customer_name if necessary
        full_existing = customer.full_name.strip()
        if not full_existing or full_existing.lower() == "unknown":
            name_parts = payload.customer_name.strip().split(" ", 1)
            customer.first_name = name_parts[0]
            customer.last_name = name_parts[1] if len(name_parts) > 1 else ""
            await customer.save()

    # Parse date and time in Asia/Kolkata (IST) then convert to UTC
    try:
        ist_dt = combine_ist_datetime(payload.appointment_date, payload.appointment_time)
        start_dt = ist_dt.astimezone(timezone.utc)
    except Exception:
        return error_response("Invalid appointment_date (YYYY-MM-DD) or appointment_time (HH:MM).", status_code=400)
        
    end_dt = start_dt + timedelta(minutes=30)
    
    _, resolved_salon, _ = await resolve_branch_scope_or_raise(
        current_user, salon_id=payload.salon_id, allow_consolidated_owner=False
    )
    target_salon_id = resolved_salon or payload.salon_id

    appt = Appointment(
        tenant_id=effective_tenant,
        salon_id=target_salon_id,
        customer_id=str(customer.id),
        customer_name=payload.customer_name.strip(),
        customer_phone=phone,
        appointment_date=payload.appointment_date,
        appointment_time=payload.appointment_time,
        type=payload.type or "Appointment",
        start_datetime=start_dt,
        end_datetime=end_dt,
        status="SCHEDULED",
        booking_source="QUICK_REGISTER",
        notes=payload.notes,
        payment_status="PENDING",
        total_price=0.0,
        paid_amount=0.0
    )
    appt.add_status("SCHEDULED", changed_by=str(current_user.id))
    await appt.insert()
    
    await manager.broadcast_to_salon(
        tenant_id=effective_tenant,
        salon_id=payload.salon_id,
        message={
            "event": "QUICK_APPOINTMENT_CREATED",
            "salon_id": payload.salon_id,
            "appointment_id": str(appt.id),
            "customer_name": appt.customer_name,
            "start_time": to_utc_iso(appt.start_datetime),
        }
    )
    
    return success_response(
        "Quick appointment recorded successfully",
        data={
            "id": str(appt.id),
            "customer_id": str(customer.id),
            "customer_name": appt.customer_name,
            "customer_phone": appt.customer_phone,
            "appointment_date": appt.appointment_date,
            "appointment_time": appt.appointment_time,
            "type": appt.type,
            "status": appt.status,
            "start_datetime": to_utc_iso(appt.start_datetime),
            "notes": appt.notes
        }
    )


@router.get("/today", dependencies=[Depends(require_feature_unlocked("appointments"))])
async def get_today_appointments(
    salon_id: Optional[str] = Query(default=None, description="Salon Branch ID"),
    salon_id_camel: Optional[str] = Query(default=None, alias="salonId", description="Salon Branch ID alias"),
    branch_id: Optional[str] = Query(default=None),
    branch_id_camel: Optional[str] = Query(default=None, alias="branchId"),
    search: Optional[str] = Query(default=None, description="Search by name, phone or date"),
    date: Optional[str] = Query(default=None, description="Client local date in YYYY-MM-DD"),
    current_user: User = Depends(get_current_user),
):
    """
    Returns today's active appointments and summary metrics for the salon dashboard register.
    """
    from datetime import timezone
    req_salon = (
        salon_id if isinstance(salon_id, str) and salon_id.strip()
        else (salon_id_camel if isinstance(salon_id_camel, str) and salon_id_camel.strip() else None)
    )
    req_branch = (
        branch_id if isinstance(branch_id, str) and branch_id.strip()
        else (branch_id_camel if isinstance(branch_id_camel, str) and branch_id_camel.strip() else None)
    )
    eff_tenant, eff_salon, _ = await resolve_branch_scope_or_raise(
        current_user,
        salon_id=req_salon,
        branch_id=req_branch,
        allow_consolidated_owner=True,
    )
    effective_tenant = eff_tenant or _effective_tenant_id(current_user)
    
    if date:
        try:
            parsed_date = datetime.strptime(date, "%Y-%m-%d").date()
            today_str = date
        except ValueError:
            parsed_date = now_ist().date()
            today_str = parsed_date.strftime("%Y-%m-%d")
    else:
        parsed_date = now_ist().date()
        today_str = parsed_date.strftime("%Y-%m-%d")
        
    # Start and end of the day in Asia/Kolkata converted to UTC
    ist_day_start = datetime.combine(parsed_date, datetime.min.time()).replace(tzinfo=KOLKATA_TZ)
    ist_day_end = datetime.combine(parsed_date, datetime.max.time()).replace(tzinfo=KOLKATA_TZ)
    utc_day_start = ist_day_start.astimezone(timezone.utc)
    utc_day_end = ist_day_end.astimezone(timezone.utc)

    # Legacy naive/UTC support for historical records
    legacy_utc_start = datetime.combine(parsed_date, datetime.min.time()).replace(tzinfo=timezone.utc)
    legacy_utc_end = datetime.combine(parsed_date, datetime.max.time()).replace(tzinfo=timezone.utc)
    
    base_query: dict = {
        "is_deleted": False,
        "$or": [
            {"appointment_date": today_str},
            {
                "start_datetime": {
                    "$gte": utc_day_start,
                    "$lte": utc_day_end
                }
            },
            {
                "start_datetime": {
                    "$gte": legacy_utc_start,
                    "$lte": legacy_utc_end
                }
            }
        ]
    }
    if eff_salon:
        base_query["salon_id"] = eff_salon
    if effective_tenant:
        base_query["tenant_id"] = effective_tenant
        
    all_today = await Appointment.find(base_query).sort("+start_datetime").to_list()
    
    today_appointments_count = sum(1 for a in all_today if a.type == "Appointment")
    today_walkins_count = sum(1 for a in all_today if a.type == "Walk-in")
    completed_today_count = sum(1 for a in all_today if a.status == "COMPLETED")
    
    current_utc = now_utc()
    # Grace period: up to 30 mins overdue appointments are considered active in queue
    cutoff_utc = current_utc - timedelta(minutes=30)

    def _appt_instant(a: Appointment) -> datetime:
        if a.appointment_date and a.appointment_time:
            try:
                return combine_ist_datetime(a.appointment_date, a.appointment_time).astimezone(timezone.utc)
            except Exception:
                pass
        if getattr(a, "start_datetime", None):
            return make_aware(a.start_datetime)
        return datetime.min.replace(tzinfo=timezone.utc)

    upcoming_items = [
        a for a in all_today 
        if a.status in {"SCHEDULED", "BOOKED", "CONFIRMED", "CHECKED_IN"} 
        and _appt_instant(a) >= cutoff_utc
    ]
    upcoming_items.sort(key=_appt_instant)
    upcoming_appointments_count = len(upcoming_items)
    
    next_upcoming = upcoming_items[0] if upcoming_items else None
    
    active_items = [a for a in all_today if a.status not in {"COMPLETED", "BILLED", "CANCELLED"}]

    # Batch-fetch Customers, Staff Users, and SalonServices so search & prefill have authoritative DB records
    customer_oids = set()
    raw_staff_ids: set[str] = set()
    for appt in active_items + ([next_upcoming] if next_upcoming else []):
        if appt.customer_id:
            try:
                customer_oids.add(PydanticObjectId(appt.customer_id))
            except Exception:
                pass
        if appt.staff_id:
            raw_staff_ids.add(str(appt.staff_id))
        for svc in appt.services or []:
            if svc.staff_id:
                raw_staff_ids.add(str(svc.staff_id))
        for prod in appt.products or []:
            if prod.staff_id:
                raw_staff_ids.add(str(prod.staff_id))

    customer_map: Dict[str, Customer] = {}
    if customer_oids:
        customers = await Customer.find(
            {"_id": {"$in": list(customer_oids)}, "is_deleted": False}
        ).to_list()
        for cust in customers:
            customer_map[str(cust.id)] = cust

    staff_user_map = await _resolve_staff_user_map(raw_staff_ids)
    salon_service_map = await _build_salon_service_lookup({salon_id})

    if search and search.strip():
        term = search.strip().lower()
        digits_term = re.sub(r"\D", "", term)
        def _item_matches(a: Appointment) -> bool:
            cust = customer_map.get(str(a.customer_id)) if a.customer_id else None
            c_name = ((cust.full_name.strip() if cust else None) or a.customer_name or "").lower()
            c_phone = ((cust.phone if cust else None) or a.customer_phone or "").lower()
            c_date = (a.appointment_date or "").lower()
            if term in c_name or term in c_phone or term in c_date:
                return True
            if len(digits_term) >= 4:
                phone_digits = re.sub(r"\D", "", c_phone)
                if phone_digits and digits_term in phone_digits:
                    return True
            return False
        active_items = [a for a in active_items if _item_matches(a)]

    res_items = []
    for appt in active_items:
        ist_dt = to_ist(appt.start_datetime) if getattr(appt, "start_datetime", None) else None
        cust = customer_map.get(str(appt.customer_id)) if appt.customer_id else None
        stf = staff_user_map.get(str(appt.staff_id)) if appt.staff_id else None
        formatted = _format_appointment_item(appt, cust, stf)
        if not cust:
            formatted["customer_name"] = appt.customer_name or "Unknown Client"
            formatted["customer_phone"] = appt.customer_phone or ""
        _enrich_appointment_payload(formatted, appt, staff_user_map, salon_service_map)
        formatted["appointment_date"] = appt.appointment_date or (ist_dt.strftime("%Y-%m-%d") if ist_dt else "")
        formatted["appointment_time"] = appt.appointment_time or (ist_dt.strftime("%H:%M") if ist_dt else "")
        formatted["type"] = appt.type or "Appointment"
        res_items.append(formatted)

    next_upcoming_payload = None
    if next_upcoming:
        next_cust = customer_map.get(str(next_upcoming.customer_id)) if next_upcoming.customer_id else None
        next_name = (next_cust.full_name.strip() if next_cust and next_cust.full_name else None) or next_upcoming.customer_name
        next_phone = (next_cust.phone if next_cust and next_cust.phone else None) or next_upcoming.customer_phone
        next_upcoming_payload = {
            "customer_name": next_name,
            "phone": next_phone,
            "time": next_upcoming.appointment_time or (to_ist(next_upcoming.start_datetime).strftime("%H:%M") if next_upcoming.start_datetime else ""),
        }

    return success_response(
        "Today's appointments retrieved successfully",
        data={
            "summary": {
                "today_appointments": today_appointments_count,
                "today_walkins": today_walkins_count,
                "upcoming_appointments": upcoming_appointments_count,
                "completed_today": completed_today_count,
                "next_upcoming": next_upcoming_payload,
            },
            "items": res_items
        }
    )






@router.put("/{id}", response_model=None, dependencies=[Depends(require_feature_unlocked("billing"))])
async def update_frontdesk_booking(
    id: str,
    payload: FrontDeskAppointmentCreate,
    current_user: User = Depends(get_current_user),
):
    """Update full appointment details (services, products, pricing, payment, notes). Restricted to Super Admin, Salon Owner, Salon Admin, and Salon Manager."""
    if not _can_edit_appointment(current_user):
        raise PermissionDeniedException(
            detail="Editing appointments is restricted to salon owners, admins, and managers"
        )

    # Capture previous appointment state before update for audit & notification tracking
    existing_appt = await appointment_repo.get(id)
    if not existing_appt:
        raise ResourceNotFoundException("Appointment not found")

    user_role = normalize_role(current_user.role)
    if user_role != ROLE_SUPER_ADMIN:
        user_tenant = str(getattr(current_user, "tenant_id", "") or "").strip()
        user_branch = getattr(current_user, "branch_id", None)
        user_branch_str = user_branch.strip() if isinstance(user_branch, str) else ""
        appt_tenant = getattr(existing_appt, "tenant_id", None)
        appt_tenant_str = appt_tenant.strip() if isinstance(appt_tenant, str) else ""
        appt_salon = getattr(existing_appt, "salon_id", None)
        appt_salon_str = appt_salon.strip() if isinstance(appt_salon, str) else ""

        if appt_tenant_str and appt_tenant_str != "system":
            if user_tenant and appt_tenant_str != user_tenant:
                raise PermissionDeniedException(
                    detail="You do not have permission to edit bills from another salon"
                )
        elif appt_salon_str and user_tenant:
            if appt_salon_str != user_tenant and (not user_branch_str or appt_salon_str != user_branch_str):
                raise PermissionDeniedException(
                    detail="You do not have permission to edit bills from another salon"
                )

        if user_role != ROLE_SUPER_ADMIN and user_branch_str and user_branch_str != user_tenant and appt_salon_str:
            if appt_salon_str != user_branch_str:
                raise PermissionDeniedException(
                    detail="You do not have permission to edit bills from another branch"
                )
        await resolve_branch_scope_or_raise(
            current_user, salon_id=payload.salon_id, allow_consolidated_owner=False
        )

    prev_total = float(existing_appt.total_price or 0.0)
    prev_payment_status = existing_appt.payment_status
    prev_payment_type = existing_appt.payment_type
    prev_payment_breakdown = [
        b.model_dump() if hasattr(b, "model_dump") else dict(b)
        for b in (getattr(existing_appt, "payment_breakdown", None) or [])
    ]
    prev_notes = existing_appt.notes or ""
    prev_tip_amount = float(getattr(existing_appt, "tip_amount", 0.0) or 0.0)
    prev_services = [
        s.model_dump() if hasattr(s, "model_dump") else (dict(s) if isinstance(s, dict) else vars(s))
        for s in (existing_appt.services or [])
    ]
    prev_products = [
        p.model_dump() if hasattr(p, "model_dump") else (dict(p) if isinstance(p, dict) else vars(p))
        for p in (existing_appt.products or [])
    ]

    appt = await appointment_service.update_frontdesk_appointment(
        appointment_id=id,
        salon_id=payload.salon_id,
        customer_id=payload.customer_id,
        start_datetime=payload.start_datetime,
        services=[item.model_dump() for item in payload.services],
        products=[item.model_dump() for item in payload.products],
        tips=[item.model_dump() for item in payload.tips],
        payment_type=payload.payment_type,
        payment_status=payload.payment_status,
        paid_amount=payload.paid_amount,
        total_amount=payload.total_amount,
        notes=payload.notes,
        booking_source=payload.booking_source,
        payments=[p.model_dump() for p in payload.payments] if payload.payments is not None else None,
        idempotency_key=payload.idempotency_key,
    )

    # If updated by a Manager, generate audit record and role-targeted notification (Manager role only)
    if user_role == ROLE_SALON_MANAGER:
        new_total = float(appt.total_price or 0.0)
        new_services = [
            s.model_dump() if hasattr(s, "model_dump") else (dict(s) if isinstance(s, dict) else vars(s))
            for s in (appt.services or [])
        ]
        new_products = [
            p.model_dump() if hasattr(p, "model_dump") else (dict(p) if isinstance(p, dict) else vars(p))
            for p in (appt.products or [])
        ]

        changed_fields = []
        if abs(prev_total - new_total) > 0.01:
            changed_fields.append(f"Total: ₹{prev_total:g} → ₹{new_total:g}")

        # Check service differences
        old_svc_map = {s.get("service_id"): s for s in prev_services if s.get("service_id")}
        for ns in new_services:
            ns_id = ns.get("service_id")
            ns_name = ns.get("name") or "Service"
            ns_price = float(ns.get("price") or 0.0)
            if ns_id in old_svc_map:
                os_price = float(old_svc_map[ns_id].get("price") or 0.0)
                if abs(os_price - ns_price) > 0.01:
                    changed_fields.append(f"{ns_name} price: ₹{os_price:g} → ₹{ns_price:g}")
            else:
                changed_fields.append(f"Added service: {ns_name} (₹{ns_price:g})")
        for os_id, os in old_svc_map.items():
            if not any(ns.get("service_id") == os_id for ns in new_services):
                changed_fields.append(f"Removed service: {os.get('name') or 'Service'}")

        # Check product differences
        old_prod_map = {p.get("product_id") or p.get("salon_product_id"): p for p in prev_products}
        for np in new_products:
            np_key = np.get("product_id") or np.get("salon_product_id")
            np_name = np.get("name") or "Product"
            np_price = float(np.get("price") or 0.0)
            np_qty = int(np.get("quantity") or 1)
            if np_key and np_key in old_prod_map:
                op = old_prod_map[np_key]
                op_price = float(op.get("price") or 0.0)
                op_qty = int(op.get("quantity") or 1)
                if abs(op_price - np_price) > 0.01:
                    changed_fields.append(f"{np_name} price: ₹{op_price:g} → ₹{np_price:g}")
                if op_qty != np_qty:
                    changed_fields.append(f"{np_name} quantity: {op_qty} → {np_qty}")
            elif np_key:
                changed_fields.append(f"Added product: {np_name} (qty {np_qty}, ₹{np_price:g})")

        if prev_payment_status != appt.payment_status:
            changed_fields.append(f"Payment status: {prev_payment_status} → {appt.payment_status}")
        new_payment_breakdown = [
            b.model_dump() if hasattr(b, "model_dump") else dict(b)
            for b in (getattr(appt, "payment_breakdown", None) or [])
        ]
        if prev_payment_type != appt.payment_type or prev_payment_breakdown != new_payment_breakdown:
            changed_fields.append(f"Payment method: {prev_payment_type} → {appt.payment_type}")
        if prev_notes != (appt.notes or ""):
            changed_fields.append("Notes updated")
        new_tip_amount = float(getattr(appt, "tip_amount", 0.0) or 0.0)
        if abs(prev_tip_amount - new_tip_amount) > 0.01:
            changed_fields.append(f"Tips: ₹{prev_tip_amount:g} → ₹{new_tip_amount:g}")

        if not changed_fields:
            changed_fields.append("Bill details updated")

        # Resolve bill reference
        invoice = await Invoice.find_one({"appointment_id": str(appt.id), "is_deleted": False})
        bill_ref = invoice.invoice_number if invoice and invoice.invoice_number else str(appt.id)[-8:].upper()

        # Resolve customer name
        customer = None
        if appt.customer_id:
            try:
                customer = await Customer.find_one({"_id": PydanticObjectId(appt.customer_id)})
            except Exception:
                pass
        customer_name = customer.full_name.strip() if customer and customer.full_name else "Customer"
        manager_name = user_display_name(current_user)
        now_dt = format_ist_datetime(now_utc())

        # Create AuditLog record
        try:
            await AuditLog(
                tenant_id=current_user.tenant_id or "system",
                user_id=str(current_user.id),
                action="UPDATE",
                entity_name="Bill",
                entity_id=str(appt.id),
                before_state={
                    "total": prev_total,
                    "payment_status": prev_payment_status,
                    "payment_type": prev_payment_type,
                    "notes": prev_notes,
                    "services": prev_services,
                    "products": prev_products,
                },
                after_state={
                    "total": new_total,
                    "payment_status": appt.payment_status,
                    "payment_type": appt.payment_type,
                    "notes": appt.notes,
                    "services": new_services,
                    "products": new_products,
                    "changed_fields": changed_fields,
                },
            ).insert()
        except Exception:
            pass

        # Build notification body and send to Manager role recipients only
        changes_bullets = "\n".join(f"• {c}" for c in changed_fields)
        notif_body = (
            f"Manager edited bill #{bill_ref}\n\n"
            f"Customer: {customer_name}\n"
            f"Previous total: ₹{prev_total:g}\n"
            f"Updated total: ₹{new_total:g}\n"
            f"Changed by: {manager_name}\n"
            f"Date/time: {now_dt}\n\n"
            f"Changes:\n{changes_bullets}"
        )

        try:
            mgr_recipients = await notification_service._tenant_users_for_roles(
                current_user.tenant_id,
                payload.salon_id,
                [ROLE_SALON_MANAGER],
            )
            mgr_dict = {str(u.id): u for u in mgr_recipients}
            if str(current_user.id) not in mgr_dict:
                mgr_dict[str(current_user.id)] = current_user
            recipients = list(mgr_dict.values())

            await notification_service.create_event_notifications(
                tenant_id=current_user.tenant_id,
                salon_id=payload.salon_id,
                recipients=recipients,
                title=f"Manager edited bill #{bill_ref}",
                body=notif_body,
                category="BILLING",
                notification_type="BILL_EDITED",
                priority="NORMAL",
                source_event="BILL_EDITED",
                role_targets=[ROLE_SALON_MANAGER],
                metadata={
                    "appointment_id": str(appt.id),
                    "bill_reference": bill_ref,
                    "customer_name": customer_name,
                    "manager_name": manager_name,
                    "manager_id": str(current_user.id),
                    "previous_total": prev_total,
                    "updated_total": new_total,
                    "changed_fields": changed_fields,
                },
            )
        except Exception:
            pass

    return success_response("Appointment updated successfully", data=await _appointment_response(appt))


@router.get("/list", dependencies=[Depends(require_feature_unlocked("billing"))])
async def list_appointments(
    salon_id: Optional[str] = Query(default=None, description="Salon branch ID"),
    salon_id_camel: Optional[str] = Query(default=None, alias="salonId", description="Salon branch ID alias"),
    branch_id: Optional[str] = Query(default=None, description="Optional branch override"),
    branch_id_camel: Optional[str] = Query(default=None, alias="branchId", description="Optional branch override alias"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    search: Optional[str] = Query(default=None, description="Search by client name or phone"),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    payment_status: Optional[str] = Query(
        default=None,
        description="Payment status filter: PAID, PENDING, or PARTIALLY_PAID",
    ),
    payment_method: Optional[str] = Query(
        default=None,
        description="Payment method filter: CASH, UPI, CARD, SPLIT, or OTHER",
    ),
    sort_by: str = Query(default="start_datetime"),
    sort_order: str = Query(default="desc"),
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    month: Optional[int] = Query(default=None, ge=1, le=12, description="Month 1-12"),
    year: Optional[int] = Query(default=None, ge=2000, le=2100, description="Year e.g. 2026"),
    current_user: User = Depends(PermissionChecker("appointments.view")),
):
    """
    Paginated appointment list for a salon/branch with search, filter, and sort support.

    Each appointment is expanded into staff-wise representation rows
    (services + products grouped by assigned staff) before pagination so
    page boundaries never split a staff group incorrectly.
    """
    req_salon = (
        salon_id if isinstance(salon_id, str) and salon_id.strip()
        else (salon_id_camel if isinstance(salon_id_camel, str) and salon_id_camel.strip() else None)
    )
    req_branch = (
        branch_id if isinstance(branch_id, str) and branch_id.strip()
        else (branch_id_camel if isinstance(branch_id_camel, str) and branch_id_camel.strip() else None)
    )
    eff_tenant, eff_salon, _ = await resolve_branch_scope_or_raise(
        current_user,
        salon_id=req_salon,
        branch_id=req_branch,
        allow_consolidated_owner=True,
    )
    if month is not None or year is not None:
        now_local = datetime.now(KOLKATA_TZ)
        filter_year = year if year is not None else now_local.year
        if month is not None:
            date_from_aware = datetime(filter_year, month, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            if month == 12:
                date_to_aware = datetime(filter_year + 1, 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            else:
                date_to_aware = datetime(filter_year, month + 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
        else:
            date_from_aware = datetime(filter_year, 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
            date_to_aware = datetime(filter_year + 1, 1, 1, 0, 0, 0, tzinfo=KOLKATA_TZ)
    else:
        date_from_aware = make_aware(date_from) if date_from else None
        date_to_aware = make_aware(date_to) if date_to else None

    appointments = await appointment_repo.list_filtered(
        salon_id=eff_salon,
        search=search,
        status=status_filter,
        payment_status=payment_status,
        sort_by=sort_by,
        sort_order=sort_order,
        date_from=date_from_aware,
        date_to=date_to_aware,
        tenant_id=eff_tenant,
    )

    # Also include billed appointments whose Invoice was finalized/created in this date window
    # (e.g. an appointment scheduled in a prior month and billed via Open in Billing today).
    norm_status_filter = status_filter.strip().upper() if isinstance(status_filter, str) and status_filter.strip() else None
    if (date_from_aware or date_to_aware) and (not norm_status_filter or norm_status_filter in {"COMPLETED", "BILLED"}):
        try:
            date_bounds: Dict[str, Any] = {}
            if date_from_aware:
                date_bounds["$gte"] = date_from_aware
            if date_to_aware:
                date_bounds["$lt" if (month is not None or year is not None) else "$lte"] = date_to_aware
            inv_window_query: Dict[str, Any] = {
                "is_deleted": False,
                "appointment_id": {"$ne": None},
                "status": {"$nin": ["DRAFT", "VOIDED"]},
                "$or": [
                    {"finalized_at": date_bounds},
                    {"finalized_at": None, "created_at": date_bounds},
                ],
            }
            if eff_salon:
                inv_window_query["salon_id"] = eff_salon
            active_tenant = eff_tenant or tenant_context.get_tenant_id()
            if active_tenant and active_tenant != "system":
                inv_window_query["tenant_id"] = active_tenant
            window_invoices = await Invoice.find(inv_window_query).to_list()
            seen_appt_ids = {str(a.id) for a in appointments if getattr(a, "id", None)}
            missing_oids: List[PydanticObjectId] = []
            for w_inv in window_invoices:
                w_aid = getattr(w_inv, "appointment_id", None)
                if w_aid and w_aid not in seen_appt_ids:
                    try:
                        missing_oids.append(PydanticObjectId(w_aid))
                        seen_appt_ids.add(w_aid)
                    except Exception:
                        continue
            if missing_oids:
                extra_query: Dict[str, Any] = {
                    "_id": {"$in": missing_oids},
                    "is_deleted": False,
                }
                if eff_salon:
                    extra_query["salon_id"] = eff_salon
                if active_tenant and active_tenant != "system":
                    extra_query["tenant_id"] = active_tenant
                if norm_status_filter:
                    extra_query["status"] = norm_status_filter
                if isinstance(payment_status, str) and payment_status.strip():
                    extra_query["payment_status"] = payment_status.strip().upper()
                extra_appts = await Appointment.find(extra_query).to_list()
                if extra_appts:
                    appointments = list(appointments) + extra_appts
                    reverse_sort = str(sort_order).lower() == "desc"
                    sort_attr = sort_by if sort_by in {"start_datetime", "created_at", "status", "total_price", "payment_status"} else "start_datetime"
                    epoch_min = datetime.min.replace(tzinfo=timezone.utc)

                    def _appt_sort_key(appt_item: Appointment) -> Any:
                        raw_val = getattr(appt_item, sort_attr, None)
                        if sort_attr in {"start_datetime", "created_at"}:
                            dt_val = make_aware(raw_val) if isinstance(raw_val, datetime) else epoch_min
                            return (dt_val, str(getattr(appt_item, "id", "") or ""))
                        if sort_attr == "total_price":
                            return (float(raw_val or 0.0), str(getattr(appt_item, "id", "") or ""))
                        return (str(raw_val or ""), str(getattr(appt_item, "id", "") or ""))

                    appointments.sort(key=_appt_sort_key, reverse=reverse_sort)
        except Exception:
            pass

    enriched = await _batch_appointment_responses(appointments)
    appt_by_id = {str(appt.id): appt for appt in appointments if getattr(appt, "id", None)}

    # Prefer invoice number as stable bill reference across multi-row expansions
    # and resolve authoritative per-method payment breakdowns from Payment records.
    bill_refs: dict = {}
    invoice_by_appt_id: Dict[str, Invoice] = {}
    appointment_ids = [item["id"] for item in enriched if item.get("id")]
    if appointment_ids:
        invoices = (
            await Invoice.find(
                {
                    "appointment_id": {"$in": appointment_ids},
                    "status": {"$nin": ["DRAFT", "VOIDED"]},
                    "is_deleted": False,
                }
            )
            .sort("-created_at")
            .to_list()
        )
        for invoice in invoices:
            appt_id = invoice.appointment_id
            if appt_id and appt_id not in invoice_by_appt_id:
                invoice_by_appt_id[appt_id] = invoice
            if appt_id and appt_id not in bill_refs and invoice.invoice_number:
                bill_refs[appt_id] = invoice.invoice_number

    invoice_ids = [
        str(inv.id)
        for inv in invoice_by_appt_id.values()
        if getattr(inv, "id", None)
    ]
    payments_by_invoice = await fetch_payments_by_invoice_ids(invoice_ids)

    for item in enriched:
        appt_id = item.get("id") or ""
        appt_obj = appt_by_id.get(appt_id)
        inv_obj = invoice_by_appt_id.get(appt_id)
        inv_payments = (
            payments_by_invoice.get(str(inv_obj.id), [])
            if inv_obj is not None and getattr(inv_obj, "id", None)
            else []
        )
        payment_info = resolve_payment_breakdown(
            inv_payments,
            payment_history=getattr(appt_obj, "payment_history", None) if appt_obj else None,
            payment_breakdown=(
                getattr(inv_obj, "payment_breakdown", None)
                or (getattr(appt_obj, "payment_breakdown", None) if appt_obj else None)
            ),
            fallback_method=(inv_obj.payment_method if inv_obj else None) or item.get("payment_type"),
            fallback_paid=float(
                inv_obj.paid_amount
                if inv_obj is not None and getattr(inv_obj, "paid_amount", None) is not None
                else (item.get("paid_amount") or 0.0)
            ),
            payment_status=(inv_obj.payment_status if inv_obj else None) or item.get("payment_status"),
        )
        item["payment_methods"] = payment_info["payment_methods"]
        item["payment_breakdown"] = payment_info["payment_breakdown"]
        item["is_split_payment"] = payment_info["is_split_payment"]
        item["refunded_amount"] = payment_info["refunded_amount"]
        inv_created = getattr(inv_obj, "created_at", None) if inv_obj is not None else None
        inv_finalized = getattr(inv_obj, "finalized_at", None) if inv_obj is not None else None
        appt_created = getattr(appt_obj, "created_at", None) if appt_obj is not None else None
        billing_ts = inv_created or inv_finalized
        if inv_obj is not None and getattr(inv_obj, "id", None):
            item["invoice_id"] = str(inv_obj.id)
        item["billing_created_at"] = optional_to_utc_iso(billing_ts)
        item["invoice_created_at"] = optional_to_utc_iso(inv_created)
        item["finalized_at"] = optional_to_utc_iso(inv_finalized)
        if not item.get("created_at"):
            item["created_at"] = optional_to_utc_iso(appt_created)

    if sort_by in {"billing_created_at", "invoice_created_at", "finalized_at"}:
        reverse_sort = str(sort_order).lower() == "desc"
        epoch_min = datetime.min.replace(tzinfo=timezone.utc)

        def _enriched_bill_sort_key(row: Dict[str, Any]) -> Any:
            raw_ts = (
                row.get(sort_by)
                or row.get("billing_created_at")
                or row.get("invoice_created_at")
                or row.get("finalized_at")
                or row.get("start_datetime")
                or row.get("created_at")
            )
            dt_val = epoch_min
            if isinstance(raw_ts, datetime):
                dt_val = make_aware(raw_ts)
            elif isinstance(raw_ts, str) and raw_ts.strip():
                try:
                    dt_val = make_aware(
                        datetime.fromisoformat(raw_ts.strip().replace("Z", "+00:00"))
                    )
                except ValueError:
                    dt_val = epoch_min
            return (dt_val, str(row.get("id") or ""))

        enriched.sort(key=_enriched_bill_sort_key, reverse=reverse_sort)

    payment_method_str = payment_method.strip() if isinstance(payment_method, str) and payment_method.strip() else None
    if payment_method_str:
        enriched = [
            item
            for item in enriched
            if matches_payment_method_filter(item, payment_method_str)
        ]

    expanded = expand_appointment_items_to_list_rows(
        enriched,
        bill_reference_by_appointment_id=bill_refs,
    )

    if search and search.strip():
        expanded = [row for row in expanded if row_matches_search(row, search)]

    total = len(expanded)
    skip = (page - 1) * limit
    items = expanded[skip : skip + limit]
    pages = max(1, (total + limit - 1) // limit) if total > 0 else 1

    return success_response(
        "Appointments retrieved successfully",
        data={
            "items": items,
            "total": total,
            "page": page,
            "limit": limit,
            "pages": pages,
        },
    )


@router.post("/", response_model=AppointmentResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_feature_unlocked("appointments"))])
async def create_booking(
    payload: AppointmentCreate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(PermissionChecker("appointments.create"))
) -> Appointment:
    """
    Creates a new Appointment booking.
    Performs conflict checks and sends live socket updates to the receptionist screen.
    """
    _, resolved_salon, _ = await resolve_branch_scope_or_raise(
        current_user, salon_id=payload.salon_id, allow_consolidated_owner=False
    )
    target_salon_id = resolved_salon or payload.salon_id
    appt = await appointment_service.create_appointment(
        salon_id=target_salon_id,
        customer_id=payload.customer_id,
        staff_id=payload.staff_id,
        start_datetime=payload.start_datetime,
        service_ids=payload.service_ids,
        notes=payload.notes,
        booking_source=payload.booking_source or "RECEPTIONIST"
    )

    # Broadcast change live to the physical salon location branch
    await manager.broadcast_to_salon(
        tenant_id=_effective_tenant_id(current_user),
        salon_id=payload.salon_id,
        message={
            "event": "BOOKING_CREATED",
            "salon_id": payload.salon_id,
            "appointment_id": str(appt.id),
            "start_time": to_utc_iso(appt.start_datetime),
            "staff_id": appt.staff_id
        }
    )
    recipients = await notification_service._tenant_users_for_roles(
        _effective_tenant_id(current_user),
        payload.salon_id,
        ["salon_owner", "salon_admin", "salon_manager"],
    )
    await notification_service.create_event_notifications(
        tenant_id=_effective_tenant_id(current_user),
        salon_id=payload.salon_id,
        recipients=recipients,
        title="New appointment created",
        body="A new appointment has been created.",
        category="APPOINTMENT",
        notification_type="APPOINTMENT_CREATED",
        source_event="APPOINTMENT_CREATED",
        metadata={"appointment_id": str(appt.id)},
    )

    # Always trigger WhatsApp notification automatically on appointment creation
    background_tasks.add_task(whatsapp_service.send_on_appointment_submit, str(appt.id))

    return appt


@router.put("/{id}/status", response_model=AppointmentResponse, dependencies=[Depends(require_feature_unlocked("appointments"))])
async def update_booking_status(
    id: str,
    payload: AppointmentStatusUpdate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user)
) -> Appointment:
    """
    Changes the status of a booking (e.g. checked-in, cancel, check-out).
    Enforces permissions: cancelling requires 'appointments.cancel'.
    """
    if payload.status == "CANCELLED":
        # Enforce cancellation permissions
        from app.auth.permissions import verify_role_has_permission
        verify_role_has_permission(current_user.role, "appointments.cancel")

    existing_appt = await appointment_repo.get(id)
    assert_resource_branch_access(
        current_user,
        getattr(existing_appt, "salon_id", None),
        getattr(existing_appt, "tenant_id", None),
    )

    appt = await appointment_service.change_status(
        appointment_id=id,
        new_status=payload.status,
        reason=payload.reason
    )

    # Broadcast state change live
    await manager.broadcast_to_salon(
        tenant_id=_effective_tenant_id(current_user),
        salon_id=appt.salon_id,
        message={
            "event": "BOOKING_STATUS_CHANGED",
            "salon_id": appt.salon_id,
            "appointment_id": str(appt.id),
            "status": appt.status
        }
    )
    event_name = "APPOINTMENT_CANCELLED" if appt.status == "CANCELLED" else "APPOINTMENT_STATUS_CHANGED"
    recipients = await notification_service._tenant_users_for_roles(
        _effective_tenant_id(current_user),
        appt.salon_id,
        ["salon_owner", "salon_admin", "salon_manager"],
    )
    await notification_service.create_event_notifications(
        tenant_id=_effective_tenant_id(current_user),
        salon_id=appt.salon_id,
        recipients=recipients,
        title="Appointment updated",
        body=f"Appointment status changed to {appt.status}.",
        category="APPOINTMENT",
        notification_type=event_name,
        source_event=event_name,
        priority="HIGH" if appt.status == "CANCELLED" else "NORMAL",
        metadata={"appointment_id": str(appt.id), "status": appt.status},
    )

    if appt.status == "COMPLETED":
        background_tasks.add_task(whatsapp_service.send_invoice_review_after_completion, str(appt.id))

    return appt


@router.put("/{id}/payment", dependencies=[Depends(require_feature_unlocked("billing"))])
async def update_appointment_payment(
    id: str,
    payload: AppointmentPaymentUpdate,
    current_user: User = Depends(PermissionChecker("appointments.create")),
):
    """
    Update payment status for unpaid or partially paid appointments.

    Allowed: PENDING → PARTIALLY_PAID | PAID, and PARTIALLY_PAID → PAID.
    Syncs appointment, bill, and invoice payment fields.
    """
    existing_appt = await appointment_repo.get(id)
    assert_resource_branch_access(
        current_user,
        getattr(existing_appt, "salon_id", None),
        getattr(existing_appt, "tenant_id", None),
    )
    appt = await appointment_service.update_payment_status(
        appointment_id=id,
        payment_status=payload.payment_status,
        paid_amount=payload.paid_amount,
        payment_type=payload.payment_type,
        payments=[p.model_dump() for p in payload.payments] if payload.payments is not None else None,
        idempotency_key=payload.idempotency_key,
    )

    await manager.broadcast_to_salon(
        tenant_id=_effective_tenant_id(current_user),
        salon_id=appt.salon_id,
        message={
            "event": "BOOKING_PAYMENT_UPDATED",
            "salon_id": appt.salon_id,
            "appointment_id": str(appt.id),
            "payment_status": appt.payment_status,
            "paid_amount": appt.paid_amount,
        },
    )

    return success_response(
        "Payment status updated successfully",
        data=await _appointment_response(appt),
    )


@router.get("/calendar", response_model=List[AppointmentResponse], dependencies=[Depends(require_feature_unlocked("appointments"))])
async def get_salon_calendar(
    start_range: datetime,
    end_range: datetime,
    salon_id: Optional[str] = Query(default=None),
    salon_id_camel: Optional[str] = Query(default=None, alias="salonId"),
    branch_id: Optional[str] = Query(default=None),
    branch_id_camel: Optional[str] = Query(default=None, alias="branchId"),
    staff_id: Optional[str] = None,
    current_user: User = Depends(PermissionChecker("appointments.view"))
) -> List[Appointment]:
    """
    Queries calendar schedules within a specified timeframe.
    Fully isolated to the logged-in tenant/branch.
    """
    eff_tenant, eff_salon, _ = await resolve_branch_scope_or_raise(
        current_user,
        salon_id=salon_id or salon_id_camel,
        branch_id=branch_id or branch_id_camel,
        allow_consolidated_owner=True,
    )
    start_dt = make_aware(start_range)
    end_dt = make_aware(end_range)

    return await appointment_repo.get_branch_calendar(
        salon_id=eff_salon,
        start_range=start_dt,
        end_range=end_dt,
        staff_id=staff_id,
        tenant_id=eff_tenant,
    )


@router.get(
    "/{id}",
    dependencies=[
        Depends(require_feature_unlocked("billing")),
        Depends(PermissionChecker("appointments.view")),
    ],
)
async def get_appointment_by_id(
    id: str,
    current_user: User = Depends(get_current_user),
):
    """Retrieve full appointment detail by ID (or through linked Invoice/Bill ID)."""
    appointment = await appointment_repo.get_optional(id)
    if not appointment:
        try:
            inv = await Invoice.get(id)
            if inv and inv.appointment_id:
                appointment = await appointment_repo.get_optional(inv.appointment_id)
        except Exception:
            pass
        if not appointment:
            try:
                from app.models.bill import Bill
                b = await Bill.get(id)
                if b and b.appointment_id:
                    appointment = await appointment_repo.get_optional(b.appointment_id)
            except Exception:
                pass
    if not appointment:
        raise ResourceNotFoundException("Appointment not found")
    assert_resource_branch_access(
        current_user,
        getattr(appointment, "salon_id", None),
        getattr(appointment, "tenant_id", None),
    )
    return success_response(
        "Appointment retrieved successfully",
        data=await _appointment_response(appointment),
    )
