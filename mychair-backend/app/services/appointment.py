from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional
from beanie import PydanticObjectId
from beanie.exceptions import CollectionWasNotInitialized
from app.models.appointment import Appointment, ProductSnapshot, ServiceSnapshot
from app.models.bill import Bill
from app.models.billing import Invoice, Payment, PaymentHistoryEntry, build_payment_history_note
from app.models.tip import TipLineItem
from app.models.product import Product
from app.models.salon import Salon
from app.models.salon_product import SalonProduct
from app.models.salon_service import SalonService
from app.models.staff import Staff, StaffSchedule
from app.models.service import Service
from app.models.customer import Customer
from app.models.user import User
from app.repositories.appointment import AppointmentRepository
from app.services.billing import BillingService
from app.services.bill import BillService
from app.services.tip import tip_service
from app.services.whatsapp import WhatsAppService
from app.utils.user_name import user_display_name
from app.core.exceptions import (
    BookingConflictException,
    ImmutableResourceException,
    ResourceNotFoundException,
)
from app.core import tenant_context
from app.db.connection import optional_mongo_transaction
from app.utils.timezone import make_aware, now_utc, to_utc_iso, to_ist
from app.services.member_pricing import resolve_applied_service_price

class AppointmentService:
    def __init__(self) -> None:
        self.appointment_repo = AppointmentRepository()
        self.billing_service = BillingService()
        self.bill_service = BillService()
        self.whatsapp_service = WhatsAppService()
        from app.services.inventory import InventoryService
        self.inventory_service = InventoryService()

    async def get_customer_for_history(
        self,
        customer_id: str,
        current_user: User,
        salon_id: Optional[str] = None,
    ) -> Customer:
        try:
            customer_object_id = PydanticObjectId(customer_id)
        except Exception as exc:
            raise ResourceNotFoundException("Customer not found") from exc

        query: Dict[str, Any] = {
            "_id": customer_object_id,
            "is_deleted": False,
        }

        if current_user.role == "super_admin":
            tenant_id = tenant_context.get_tenant_id()
            if tenant_id and tenant_id != "system":
                query["tenant_id"] = tenant_id
            elif salon_id:
                query["tenant_id"] = salon_id
        else:
            tenant_id = str(current_user.tenant_id or "").strip()
            if tenant_id:
                query["tenant_id"] = tenant_id

        customer = await Customer.find_one(query)
        if not customer:
            raise ResourceNotFoundException("Customer not found")

        return customer

    @staticmethod
    def _format_history_item(
        appointment: Appointment,
        customer: Optional[Customer] = None,
        staff: Optional[User] = None,
        invoice: Optional[Invoice] = None,
        payments: Optional[List[Payment]] = None,
        whatsapp_status: str = "pending",
    ) -> Dict[str, Any]:
        staff_name = None
        if staff:
            staff_name = user_display_name(staff)
        payments = payments or []

        return {
            "id": str(appointment.id),
            "salon_id": appointment.salon_id,
            "customer_id": appointment.customer_id,
            "customer_name": customer.full_name.strip() if customer else "Unknown client",
            "customer_phone": customer.phone if customer else "",
            "staff_id": appointment.staff_id,
            "staff_name": staff_name,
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
                    "staff_id": service.staff_id,
                    "staff_name": service.staff_name,
                }
                for service in appointment.services
            ],
            "products": [
                {
                    "product_id": product.product_id,
                    "salon_product_id": product.salon_product_id,
                    "brand_id": product.brand_id,
                    "name": product.name,
                    "price": product.price,
                    "tax_rate": product.tax_rate,
                    "quantity": max(int(getattr(product, "quantity", 1) or 1), 1),
                    "staff_id": product.staff_id,
                    "staff_name": product.staff_name,
                }
                for product in appointment.products
            ],
            "billing_details": {
                "invoice_id": str(invoice.id) if invoice else None,
                "invoice_number": invoice.invoice_number if invoice else None,
                "invoice_status": invoice.status if invoice else None,
                "subtotal": invoice.subtotal if invoice else appointment.total_price,
                "tax_amount": invoice.tax_amount if invoice else 0.0,
                "discount_amount": invoice.discount_amount if invoice else 0.0,
                "tip_amount": getattr(invoice, "tip_amount", 0.0) if invoice else getattr(appointment, "tip_amount", 0.0),
                "total_amount": invoice.total_amount if invoice else appointment.total_price,
                "amount_paid": invoice.paid_amount if invoice else appointment.paid_amount,
                "payments": [
                    {
                        "id": str(payment.id),
                        "amount": payment.amount,
                        "payment_method": payment.payment_method,
                        "status": payment.status,
                        "transaction_reference": payment.transaction_reference,
                        "refunded_amount": payment.refunded_amount,
                        "refund_reason": payment.refund_reason,
                        "payment_date": payment.payment_date.isoformat(),
                    }
                    for payment in payments
                ],
            },
            "appointment_timeline": [
                {
                    "status": item.status,
                    "changed_at": item.changed_at.isoformat(),
                    "changed_by": item.changed_by,
                    "reason": item.reason,
                }
                for item in appointment.status_history
            ],
        }

    async def build_history_response(
        self,
        appointment: Appointment,
        customer: Optional[Customer] = None,
    ) -> Dict[str, Any]:
        customer = customer or await Customer.find_one(
            Customer.id == PydanticObjectId(appointment.customer_id),
            Customer.is_deleted == False,
        )
        staff = await User.find_one(User.id == appointment.staff_id, User.is_deleted == False)
        invoice: Optional[Invoice] = await self.appointment_repo.get_appointment_invoice(str(appointment.id))
        payments: List[Payment] = []
        if invoice:
            payments = await self.appointment_repo.get_invoice_payments(str(invoice.id))
        whatsapp_status = await self.whatsapp_service.latest_status_for_appointment(str(appointment.id))

        return self._format_history_item(
            appointment,
            customer=customer,
            staff=staff,
            invoice=invoice,
            payments=payments,
            whatsapp_status=whatsapp_status,
        )

    async def build_history_responses_batch(
        self,
        appointments: List[Appointment],
        customer: Optional[Customer] = None,
    ) -> List[Dict[str, Any]]:
        if not appointments:
            return []

        # 1. Batch Staff
        staff_ids = {appt.staff_id for appt in appointments if appt.staff_id}
        staff_map: Dict[str, User] = {}
        if staff_ids:
            staff_oids = []
            for sid in staff_ids:
                try:
                    staff_oids.append(PydanticObjectId(sid))
                except Exception:
                    pass
            users = await User.find(
                {"_id": {"$in": staff_oids}, "is_deleted": False}
            ).to_list() if staff_oids else []
            for u in users:
                staff_map[str(u.id)] = u

        # 2. Batch Invoices
        appt_ids = [str(appt.id) for appt in appointments if appt.id]
        invoice_map: Dict[str, Invoice] = {}
        invoice_ids = []
        if appt_ids:
            invoices = await Invoice.find(
                {
                    "appointment_id": {"$in": appt_ids},
                    "is_deleted": False,
                }
            ).sort("-created_at").to_list()
            for inv in invoices:
                if inv.appointment_id and inv.appointment_id not in invoice_map:
                    invoice_map[inv.appointment_id] = inv
                    invoice_ids.append(str(inv.id))

        # 3. Batch Payments
        payment_map: Dict[str, List[Payment]] = {}
        if invoice_ids:
            payments = await Payment.find(
                {
                    "invoice_id": {"$in": invoice_ids},
                    "is_deleted": False,
                }
            ).sort("payment_date").to_list()
            for p in payments:
                if p.invoice_id:
                    payment_map.setdefault(p.invoice_id, []).append(p)

        # 4. Batch WhatsApp Status
        whatsapp_statuses = await self.whatsapp_service.latest_statuses_for_appointments(appt_ids)

        # 5. Build responses in exact original order
        results = []
        for appt in appointments:
            cust = customer
            if not cust and appt.customer_id:
                try:
                    cust = await Customer.find_one(
                        Customer.id == PydanticObjectId(appt.customer_id),
                        Customer.is_deleted == False,
                    )
                except Exception:
                    cust = None
            stf = staff_map.get(str(appt.staff_id)) if appt.staff_id else None
            inv = invoice_map.get(str(appt.id))
            pmts = payment_map.get(str(inv.id), []) if inv else []
            ws = whatsapp_statuses.get(str(appt.id), "pending")
            results.append(
                self._format_history_item(
                    appt,
                    customer=cust,
                    staff=stf,
                    invoice=inv,
                    payments=pmts,
                    whatsapp_status=ws,
                )
            )
        return results

    async def create_appointment(
        self,
        salon_id: str,
        customer_id: str,
        staff_id: str,
        start_datetime: datetime,
        service_ids: List[str],
        notes: Optional[str] = None,
        booking_source: str = "RECEPTIONIST"
    ) -> Appointment:
        """
        Creates a new appointment booking.
        Performs strict schedule bounds checks, break-time checks, and overlapping conflict validation.
        Snapshots service parameters to protect against future alterations.
        """
        # Ensure all times are UTC-aware
        start_dt = make_aware(start_datetime)
        
        # 1. Fetch dependencies and verify existence
        try:
            cust_obj_id = PydanticObjectId(customer_id)
        except Exception as exc:
            raise ResourceNotFoundException("Customer not found") from exc
        customer = await Customer.find_one(Customer.id == cust_obj_id, Customer.is_deleted == False)
        if not customer:
            raise ResourceNotFoundException("Customer not found")
            
        try:
            staff_obj_id = PydanticObjectId(staff_id)
        except Exception as exc:
            raise ResourceNotFoundException("Staff member not found") from exc
        staff = await Staff.find_one(Staff.id == staff_obj_id, Staff.is_deleted == False)
        if not staff:
            raise ResourceNotFoundException("Staff member not found")

        staff_user = None
        if staff.user_id:
            try:
                staff_user = await User.find_one(User.id == PydanticObjectId(staff.user_id), User.is_deleted == False)
            except Exception:
                staff_user = None
        staff_name = user_display_name(staff_user) if staff_user else None
            
        # 2. Retrieve services, compute total duration and snapshot prices
        total_duration = 0
        total_price = 0.0
        service_snapshots: List[ServiceSnapshot] = []
        
        for s_id in service_ids:
            try:
                svc_obj_id = PydanticObjectId(s_id)
            except Exception as exc:
                raise ResourceNotFoundException(f"Service ID '{s_id}' not found") from exc
            svc = await Service.find_one(Service.id == svc_obj_id, Service.is_deleted == False)
            if not svc:
                raise ResourceNotFoundException(f"Service ID '{s_id}' not found")
            
            total_duration += svc.duration_minutes
            total_price += svc.price
            
            service_snapshots.append(
                ServiceSnapshot(
                    service_id=str(svc.id),
                    name=svc.name,
                    price=svc.price,
                    duration_minutes=svc.duration_minutes,
                    tax_rate=svc.tax_rate,
                    staff_id=staff_id,
                    staff_name=staff_name,
                )
            )
            
        end_dt = start_dt + timedelta(minutes=total_duration)
        
        # 3. Verify staff schedule and available hours in IST
        ist_start = to_ist(start_dt)
        ist_end = to_ist(end_dt)
        day_of_week = ist_start.weekday()  # Monday = 0, Sunday = 6
        date_str = ist_start.strftime("%Y-%m-%d")
        
        # Look for a specific date schedule first (leaves/holidays or modified hours), otherwise recurring weekday
        schedule = await StaffSchedule.find_one(
            StaffSchedule.staff_id == staff_id,
            StaffSchedule.salon_id == salon_id,
            StaffSchedule.specific_date == date_str,
            StaffSchedule.is_deleted == False
        )
        if not schedule:
            schedule = await StaffSchedule.find_one(
                StaffSchedule.staff_id == staff_id,
                StaffSchedule.salon_id == salon_id,
                StaffSchedule.day_of_week == day_of_week,
                StaffSchedule.specific_date == None,
                StaffSchedule.is_deleted == False
            )
            
        if not schedule or not schedule.is_available:
            raise BookingConflictException("Stylist is not scheduled to work or on leave for this timeframe")
            
        # Convert scheduling bounds for string comparisons
        req_start_time = ist_start.strftime("%H:%M")
        req_end_time = ist_end.strftime("%H:%M")
        
        if req_start_time < schedule.start_time or req_end_time > schedule.end_time:
            raise BookingConflictException(
                f"Requested timeframe {req_start_time}-{req_end_time} is outside staff scheduled hours ({schedule.start_time}-{schedule.end_time})"
            )
            
        # Validate that the requested timeframe does not overlap with any staff break times
        for brk in schedule.breaks:
            brk_start = brk.get("start", "")
            brk_end = brk.get("end", "")
            if brk_start and brk_end:
                # Overlap check: start_A < end_B and end_A > start_B
                if req_start_time < brk_end and req_end_time > brk_start:
                    raise BookingConflictException(f"Stylist is on break during the requested timeframe ({brk_start}-{brk_end})")
                    
        # 4. Check for overlapping active appointments (Concurrency conflict validation)
        overlapping = await self.appointment_repo.find_overlapping_appointment(staff_id, start_dt, end_dt)
        if overlapping:
            raise BookingConflictException("Stylist is already booked during this timeframe")
            
        # 5. Build and save appointment
        appointment_data = {
            "salon_id": salon_id,
            "customer_id": customer_id,
            "staff_id": staff_id,
            "appointment_date": ist_start.strftime("%Y-%m-%d"),
            "appointment_time": ist_start.strftime("%H:%M"),
            "start_datetime": start_dt,
            "end_datetime": end_dt,
            "services": service_snapshots,
            "total_price": total_price,
            "status": "BOOKED",
            "booking_source": booking_source,
            "notes": notes
        }
        
        appointment = await self.appointment_repo.create(appointment_data)
        appointment.add_status("BOOKED", changed_by=tenant_context.get_user_id())
        await appointment.save()
        
        # Trigger background notifications and tasks here (e.g. queue_reminder)
        return appointment

    async def create_frontdesk_appointment(
        self,
        salon_id: str,
        customer_id: str,
        start_datetime: datetime,
        services: List[dict],
        products: List[dict],
        payment_type: str,
        payment_status: str,
        paid_amount: Optional[float],
        total_amount: Optional[float] = None,
        notes: Optional[str] = None,
        booking_source: str = "WALK_IN",
        appointment_id: Optional[str] = None,
        tips: Optional[List[dict]] = None,
        send_whatsapp: bool = False,
        send_bill_pdf: bool = False,
    ) -> Appointment:
        """
        Creates a receptionist/POS appointment with per-service staff assignments.
        This keeps the flow fast for walk-ins while still snapshotting services.
        """
        start_dt = make_aware(start_datetime)
        existing_appt = None
        if appointment_id:
            try:
                existing_appt = await self.appointment_repo.get(appointment_id)
            except Exception:
                existing_appt = None

        if existing_appt:
            existing_status = (existing_appt.status or "").upper()
            if existing_status == "CANCELLED":
                raise ImmutableResourceException("Cancelled appointments cannot be billed")
            if existing_status in {"COMPLETED", "BILLED"}:
                raise ImmutableResourceException("This appointment has already been billed")

        try:
            cust_obj_id = PydanticObjectId(customer_id)
        except Exception as exc:
            raise ResourceNotFoundException("Customer not found") from exc
        customer = await Customer.find_one(Customer.id == cust_obj_id, Customer.is_deleted == False)
        if not customer:
            raise ResourceNotFoundException("Customer not found")

        is_member = bool(getattr(customer, "is_member", False))
        total_duration = 0
        service_snapshots: List[ServiceSnapshot] = []
        product_snapshots: List[ProductSnapshot] = []
        primary_row = (services or products)
        appointment_staff_id = primary_row[0]["staff_id"]
        submitted_lines_total = 0.0

        for item in services:
            service_id = item.get("service_id")
            salon_service_id = item.get("salon_service_id")
            submitted_price = item.get("price")
            if submitted_price is not None:
                submitted_lines_total += float(submitted_price)
            custom_service_name: Optional[str] = None
            salon_service = None
            pricing_type = None
            snapshot_price = float(submitted_price) if submitted_price is not None else 0.0

            if salon_service_id:
                try:
                    salon_service_obj_id = PydanticObjectId(salon_service_id)
                except Exception as exc:
                    raise ResourceNotFoundException(
                        f"Salon service ID '{salon_service_id}' not found"
                    ) from exc
                salon_service = await SalonService.find_one(
                    SalonService.id == salon_service_obj_id,
                    SalonService.salon_id == salon_id,
                    SalonService.is_deleted == False,
                )
                if not salon_service:
                    raise ResourceNotFoundException(
                        f"Salon service ID '{salon_service_id}' not found"
                    )
                if salon_service.service_id:
                    service_id = salon_service.service_id
                else:
                    custom_service_name = (salon_service.custom_service_name or "").strip() or "Custom Service"
                snapshot_price, pricing_type = resolve_applied_service_price(
                    is_member=is_member,
                    normal_price=float(salon_service.price),
                    member_price=getattr(salon_service, "member_price", None),
                    submitted_price=float(submitted_price) if submitted_price is not None else None,
                )

            svc = None
            if service_id:
                try:
                    svc_obj_id = PydanticObjectId(service_id)
                except Exception as exc:
                    raise ResourceNotFoundException(f"Service ID '{service_id}' not found") from exc
                svc = await Service.find_one(Service.id == svc_obj_id, Service.is_deleted == False)
            if not svc and not custom_service_name:
                missing_id = service_id or salon_service_id or "unknown"
                raise ResourceNotFoundException(f"Service ID '{missing_id}' not found")

            # Master-service-only path (no salon_service): use catalog normal price; no member price
            if salon_service is None and svc is not None:
                snapshot_price, pricing_type = resolve_applied_service_price(
                    is_member=False,
                    normal_price=float(svc.price),
                    member_price=None,
                    submitted_price=float(submitted_price) if submitted_price is not None else None,
                )

            try:
                staff_obj_id = PydanticObjectId(item["staff_id"])
            except Exception as exc:
                raise ResourceNotFoundException(f"Staff ID '{item['staff_id']}' not found") from exc

            staff_user = await User.find_one(User.id == staff_obj_id, User.is_deleted == False)
            staff_name = None
            if staff_user:
                staff_name = user_display_name(staff_user)
            else:
                staff = await Staff.find_one(Staff.id == staff_obj_id, Staff.is_deleted == False)
                if not staff:
                    raise ResourceNotFoundException(f"Staff ID '{item['staff_id']}' not found")

            duration_minutes = svc.duration_minutes if svc else 30
            tax_rate = svc.tax_rate if svc else 0.0
            service_name = svc.name if svc else custom_service_name or "Custom Service"
            snapshot_service_id = str(svc.id) if svc else (salon_service_id or service_id or "")

            normal_catalog_price = float(salon_service.price) if salon_service else (float(svc.price) if svc else float(submitted_price or 0.0))
            calc_discount = max(0.0, round(normal_catalog_price - float(snapshot_price), 2)) if pricing_type == "MEMBER" and normal_catalog_price > float(snapshot_price) else 0.0
            calc_unit_price = normal_catalog_price if calc_discount > 0 else float(snapshot_price)

            total_duration += duration_minutes
            service_snapshots.append(
                ServiceSnapshot(
                    service_id=snapshot_service_id,
                    name=service_name,
                    price=float(snapshot_price),
                    unit_price=calc_unit_price,
                    discount=calc_discount,
                    duration_minutes=duration_minutes,
                    tax_rate=tax_rate,
                    pricing_type=pricing_type,
                    staff_id=item["staff_id"],
                    staff_name=staff_name,
                )
            )

        for item in products:
            product_id = item.get("product_id")
            salon_product_id = item.get("salon_product_id")
            snapshot_price = item.get("price", 0)
            try:
                product_quantity = int(item.get("quantity") or 1)
            except (TypeError, ValueError):
                product_quantity = 1
            if product_quantity < 1:
                product_quantity = 1
            if item.get("price") is not None:
                submitted_lines_total += float(item.get("price")) * product_quantity
            custom_product_name: Optional[str] = None
            brand_id: Optional[str] = None
            brand_name: Optional[str] = None

            if salon_product_id:
                try:
                    salon_product_obj_id = PydanticObjectId(salon_product_id)
                except Exception as exc:
                    raise ResourceNotFoundException(
                        f"Salon product ID '{salon_product_id}' not found"
                    ) from exc
                salon_product = await SalonProduct.find_one(
                    SalonProduct.id == salon_product_obj_id,
                    SalonProduct.salon_id == salon_id,
                    SalonProduct.is_deleted == False,
                )
                if not salon_product:
                    raise ResourceNotFoundException(
                        f"Salon product ID '{salon_product_id}' not found"
                    )
                if salon_product.product_id:
                    product_id = salon_product.product_id
                else:
                    custom_product_name = (
                        (salon_product.custom_product_name or "").strip() or "Custom Product"
                    )
                brand_id = salon_product.brand_id
                brand_name = salon_product.custom_brand_name
                snapshot_price = item.get("price", salon_product.price)

            product = None
            if product_id:
                try:
                    prod_obj_id = PydanticObjectId(product_id)
                except Exception as exc:
                    raise ResourceNotFoundException(f"Product ID '{product_id}' not found") from exc
                product = await Product.find_one(
                    Product.id == prod_obj_id,
                    Product.is_deleted == False,
                )
            if not product and not custom_product_name:
                missing_id = product_id or salon_product_id or "unknown"
                raise ResourceNotFoundException(f"Product ID '{missing_id}' not found")

            try:
                staff_obj_id = PydanticObjectId(item["staff_id"])
            except Exception as exc:
                raise ResourceNotFoundException(f"Staff ID '{item['staff_id']}' not found") from exc

            staff_user = await User.find_one(User.id == staff_obj_id, User.is_deleted == False)
            staff_name = None
            if staff_user:
                staff_name = user_display_name(staff_user)
            else:
                staff = await Staff.find_one(Staff.id == staff_obj_id, Staff.is_deleted == False)
                if not staff:
                    raise ResourceNotFoundException(f"Staff ID '{item['staff_id']}' not found")

            product_name = product.name if product else custom_product_name or "Custom Product"
            if brand_id and not brand_name:
                from app.models.brand import Brand

                try:
                    brand = await Brand.find_one(
                        Brand.id == PydanticObjectId(brand_id),
                        Brand.is_deleted == False,
                    )
                    brand_name = brand.name if brand else None
                except Exception:
                    brand_name = None
            display_product_name = f"{product_name} ({brand_name})" if brand_name else product_name
            snapshot_product_id = str(product.id) if product else (salon_product_id or product_id or "")
            tax_rate = product.tax_rate if product else 0.0
            product_snapshots.append(
                ProductSnapshot(
                    product_id=snapshot_product_id,
                    salon_product_id=salon_product_id,
                    brand_id=brand_id,
                    name=display_product_name,
                    price=float(snapshot_price),
                    tax_rate=tax_rate,
                    quantity=product_quantity,
                    staff_id=item["staff_id"],
                    staff_name=staff_name,
                )
            )

        end_dt = start_dt + timedelta(minutes=total_duration)

        validated_tips: List[Dict[str, Any]] = []
        if tips:
            validated_tips = await tip_service.validate_tip_entries(
                salon_id=salon_id,
                tenant_id=getattr(customer, "tenant_id", None) or tenant_context.get_tenant_id() or salon_id,
                tips_payload=tips,
            )
        tip_snapshots = [
            TipLineItem(
                tip_id=t.get("tip_id"),
                staff_id=t["staff_id"],
                staff_name=t["staff_name"],
                amount=t["amount"],
            )
            for t in validated_tips
        ]
        tips_total = tip_service.compute_tips_total(validated_tips)

        applied_lines_decimal = sum(
            (Decimal(str(s.price)) for s in service_snapshots), Decimal("0.00")
        ) + sum(
            (
                Decimal(str(p.price)) * Decimal(str(max(int(getattr(p, "quantity", 1) or 1), 1)))
                for p in product_snapshots
            ),
            Decimal("0.00"),
        )
        applied_lines_total = float(
            applied_lines_decimal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        )
        # Backend independently calculates and validates the authoritative grand total.
        effective_total_amount = float(
            (applied_lines_decimal + Decimal(str(tips_total))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )

        # Compute effective paid amount based on payment status
        if payment_status == "PAID":
            effective_paid = effective_total_amount
        elif payment_status == "PENDING":
            effective_paid = 0.0
        else:  # PARTIALLY_PAID
            effective_paid = float(paid_amount or 0.0)
            if effective_paid <= 0:
                raise ImmutableResourceException("paid_amount must be greater than 0 for partial payment")
            if effective_paid >= effective_total_amount:
                raise ImmutableResourceException(
                    "paid_amount must be less than total_amount for PARTIALLY_PAID status"
                )

        remaining_at_create = round(max(effective_total_amount - effective_paid, 0.0), 2)
        initial_history = PaymentHistoryEntry(
            installment_number=1,
            amount=round(effective_paid, 2),
            payment_method=payment_type,
            status_before="PENDING",
            status_after=payment_status,
            paid_amount_after=round(effective_paid, 2),
            remaining_amount_after=remaining_at_create,
            note=build_payment_history_note(
                status_before="PENDING",
                status_after=payment_status,
                installment_number=1,
                amount=effective_paid,
                remaining_after=remaining_at_create,
            ),
            paid_at=now_utc(),
        )

        ist_dt = to_ist(start_dt)
        appt_date_str = ist_dt.strftime("%Y-%m-%d")
        appt_time_str = ist_dt.strftime("%H:%M")

        if existing_appt:
            existing_appt.salon_id = salon_id
            existing_appt.customer_id = customer_id
            existing_appt.staff_id = appointment_staff_id
            existing_appt.customer_name = customer.full_name.strip() if customer and customer.full_name else existing_appt.customer_name
            existing_appt.customer_phone = customer.phone if customer else existing_appt.customer_phone
            existing_appt.appointment_date = appt_date_str
            existing_appt.appointment_time = appt_time_str
            existing_appt.start_datetime = start_dt
            existing_appt.end_datetime = end_dt
            existing_appt.services = service_snapshots
            existing_appt.products = product_snapshots
            existing_appt.tips = tip_snapshots
            existing_appt.tip_amount = tips_total
            existing_appt.total_price = effective_total_amount
            existing_appt.status = "COMPLETED"
            existing_appt.notes = notes if notes is not None else existing_appt.notes
            existing_appt.payment_type = payment_type
            existing_appt.payment_status = payment_status
            existing_appt.paid_amount = effective_paid
            if not existing_appt.payment_history:
                existing_appt.payment_history = [initial_history]
            elif (
                existing_appt.payment_status != payment_status
                or abs((existing_appt.paid_amount or 0.0) - effective_paid) > 0.01
            ):
                existing_appt.payment_history.append(initial_history)
            existing_appt.add_status("COMPLETED", changed_by=tenant_context.get_user_id())
            await existing_appt.save()
            appointment = existing_appt
        else:
            appointment_data = {
                "salon_id": salon_id,
                "customer_id": customer_id,
                "staff_id": appointment_staff_id,
                "customer_name": customer.full_name.strip() if customer and customer.full_name else None,
                "customer_phone": customer.phone if customer else None,
                "appointment_date": appt_date_str,
                "appointment_time": appt_time_str,
                "type": "Walk-in" if booking_source == "WALK_IN" else "Appointment",
                "start_datetime": start_dt,
                "end_datetime": end_dt,
                "services": service_snapshots,
                "products": product_snapshots,
                "tips": tip_snapshots,
                "tip_amount": tips_total,
                "total_price": effective_total_amount,
                "status": "COMPLETED",
                "booking_source": booking_source,
                "notes": notes,
                "payment_type": payment_type,
                "payment_status": payment_status,
                "paid_amount": effective_paid,
                "payment_history": [initial_history],
            }

            appointment = await self.appointment_repo.create(appointment_data)
            appointment.add_status("COMPLETED", changed_by=tenant_context.get_user_id())
            await appointment.save()

        # Fetch salon details once — used by both Invoice and Bill creation below.
        # Defined outside try blocks so variables are always in scope.
        try:
            salon = await Salon.find_one({"_id": PydanticObjectId(salon_id), "is_deleted": False})
        except Exception:
            salon = None
        salon_name = salon.name if salon else "Salon"
        salon_phone = getattr(salon, "phone", "") or ""
        salon_addr = getattr(salon, "address", {}) or {}
        salon_address_str = (
            ", ".join(str(v) for v in salon_addr.values() if v)
            if isinstance(salon_addr, dict)
            else ""
        )

        # Shared line-item payloads reused by both Invoice and Bill
        service_payload = [
            {
                "service_id": s.service_id,
                "name": s.name,
                "price": s.price,
                "unit_price": getattr(s, "unit_price", None) or s.price,
                "discount": getattr(s, "discount", 0.0),
                "tax_rate": s.tax_rate,
                "staff_id": s.staff_id,
                "staff_name": s.staff_name,
            }
            for s in service_snapshots
        ]
        product_payload = [
            {
                "product_id": p.product_id,
                "salon_product_id": p.salon_product_id,
                "brand_id": p.brand_id,
                "name": p.name,
                "price": p.price,
                "tax_rate": p.tax_rate,
                "quantity": max(int(getattr(p, "quantity", 1) or 1), 1),
                "staff_id": p.staff_id,
                "staff_name": p.staff_name,
            }
            for p in product_snapshots
        ]
        customer_name_str = customer.full_name.strip() if customer.full_name else ""
        customer_phone_str = customer.phone or ""

        # Auto-generate/update Bill (customer-facing bill stored in bills collection)
        created_bill_id: Optional[str] = None
        bill = None
        try:
            if existing_appt:
                bill = await self.bill_service.update_bill_from_appointment(
                    appointment_id=str(appointment.id),
                    salon_id=salon_id,
                    salon_name=salon_name,
                    salon_phone=salon_phone,
                    salon_address=salon_address_str,
                    customer_id=customer_id,
                    customer_name=customer_name_str,
                    customer_phone=customer_phone_str,
                    services=service_payload,
                    products=product_payload,
                    payment_status=payment_status,
                    payment_method=payment_type,
                    total_amount=effective_total_amount,
                    paid_amount=effective_paid,
                    notes=appointment.notes,
                    tips=validated_tips,
                )
            else:
                bill = await self.bill_service.create_bill_from_appointment(
                    appointment_id=str(appointment.id),
                    salon_id=salon_id,
                    salon_name=salon_name,
                    salon_phone=salon_phone,
                    salon_address=salon_address_str,
                    customer_id=customer_id,
                    customer_name=customer_name_str,
                    customer_phone=customer_phone_str,
                    services=service_payload,
                    products=product_payload,
                    payment_status=payment_status,
                    payment_method=payment_type,
                    total_amount=effective_total_amount,
                    paid_amount=effective_paid,
                    notes=appointment.notes,
                    tips=validated_tips,
                )
            if bill:
                created_bill_id = str(bill.id)
        except Exception:
            # Bill creation failure must not block appointment creation
            pass

        # Auto-generate/update Invoice (financial ledger record)
        created_invoice_id: Optional[str] = created_bill_id
        try:
            if existing_appt:
                invoice = await self.billing_service.update_invoice_from_appointment(
                    appointment_id=str(appointment.id),
                    salon_id=salon_id,
                    salon_name=salon_name,
                    salon_phone=salon_phone,
                    salon_address=salon_address_str,
                    customer_id=customer_id,
                    customer_name=customer_name_str,
                    customer_phone=customer_phone_str,
                    services=service_payload,
                    products=product_payload,
                    payment_status=payment_status,
                    payment_method=payment_type,
                    total_amount=effective_total_amount,
                    paid_amount=effective_paid,
                    notes=appointment.notes,
                    tips=validated_tips,
                    bill_id=created_bill_id,
                    send_whatsapp=send_whatsapp,
                    send_bill_pdf=send_bill_pdf,
                )
            else:
                invoice = await self.billing_service.create_invoice_from_appointment(
                    appointment_id=str(appointment.id),
                    salon_id=salon_id,
                    salon_name=salon_name,
                    salon_phone=salon_phone,
                    salon_address=salon_address_str,
                    customer_id=customer_id,
                    customer_name=customer_name_str,
                    customer_phone=customer_phone_str,
                    services=service_payload,
                    products=product_payload,
                    payment_status=payment_status,
                    payment_method=payment_type,
                    total_amount=effective_total_amount,
                    paid_amount=effective_paid,
                    notes=appointment.notes,
                    tips=validated_tips,
                    bill_id=created_bill_id,
                    send_whatsapp=send_whatsapp,
                    send_bill_pdf=send_bill_pdf,
                )
            if invoice and getattr(invoice, "tips", None):
                appointment.tips = list(invoice.tips)
                await appointment.save()
                if bill:
                    bill.tips = list(invoice.tips)
                    await bill.save()
        except Exception:
            # Invoice creation failure must not block appointment creation
            pass

        # Award reward points — isolated so any failure never blocks booking (exclude tips from spend)
        try:
            effective_tenant_id = str(customer.tenant_id or "").strip() or salon_id
            from app.services.reward import RewardService
            reward_svc = RewardService()
            await reward_svc.award_points_for_invoice(
                customer_id=customer_id,
                invoice_id=created_invoice_id or "",
                bill_amount=float(applied_lines_total or 0),
                tenant_id=effective_tenant_id,
            )
        except Exception:
            pass

        return appointment

    async def update_frontdesk_appointment(
        self,
        appointment_id: str,
        salon_id: str,
        customer_id: str,
        start_datetime: datetime,
        services: List[dict],
        products: List[dict],
        payment_type: str,
        payment_status: str,
        paid_amount: Optional[float],
        total_amount: Optional[float] = None,
        notes: Optional[str] = None,
        booking_source: str = "WALK_IN",
        tips: Optional[List[dict]] = None,
    ) -> Appointment:
        appointment = await self.appointment_repo.get(appointment_id)
        if not appointment:
            raise ResourceNotFoundException("Appointment not found")

        start_dt = make_aware(start_datetime)
        existing_status = (appointment.status or "").upper()
        if existing_status == "CANCELLED":
            raise ImmutableResourceException("Cancelled appointments cannot be edited")

        effective_salon_id = (getattr(appointment, "salon_id", None) or salon_id or "").strip() or salon_id

        try:
            cust_obj_id = PydanticObjectId(customer_id)
        except Exception as exc:
            raise ResourceNotFoundException("Customer not found") from exc
        customer_query: Dict[str, Any] = {"_id": cust_obj_id, "is_deleted": False}
        appt_tenant = getattr(appointment, "tenant_id", None) or tenant_context.get_tenant_id()
        if isinstance(appt_tenant, str) and appt_tenant.strip() and appt_tenant.strip() != "system":
            customer_query["tenant_id"] = appt_tenant.strip()
        customer = await Customer.find_one(customer_query)
        if not customer:
            customer = await Customer.find_one(Customer.id == cust_obj_id, Customer.is_deleted == False)
        if not customer:
            raise ResourceNotFoundException("Customer not found")

        is_member = bool(getattr(customer, "is_member", False))
        total_duration = 0
        service_snapshots: List[ServiceSnapshot] = []
        product_snapshots: List[ProductSnapshot] = []
        old_product_map: Dict[tuple, int] = {}
        for p in (appointment.products or []):
            key = (p.product_id, getattr(p, "brand_id", None) or None)
            old_product_map[key] = old_product_map.get(key, 0) + max(int(getattr(p, "quantity", 1) or 1), 1)
        primary_row = (services or products)
        appointment_staff_id = primary_row[0]["staff_id"] if primary_row else appointment.staff_id
        submitted_lines_total = 0.0

        for item in services:
            service_id = item.get("service_id")
            salon_service_id = item.get("salon_service_id")
            submitted_price = item.get("price")
            if submitted_price is not None:
                submitted_lines_total += float(submitted_price)
            custom_service_name: Optional[str] = None
            salon_service = None
            pricing_type = None
            snapshot_price = float(submitted_price) if submitted_price is not None else 0.0

            if salon_service_id:
                try:
                    salon_service_obj_id = PydanticObjectId(salon_service_id)
                except Exception as exc:
                    raise ResourceNotFoundException(
                        f"Salon service ID '{salon_service_id}' not found"
                    ) from exc
                salon_service = await SalonService.find_one(
                    SalonService.id == salon_service_obj_id,
                    SalonService.salon_id == effective_salon_id,
                    SalonService.is_deleted == False,
                )
                if not salon_service:
                    salon_service = await SalonService.find_one(
                        SalonService.service_id == str(salon_service_id),
                        SalonService.salon_id == effective_salon_id,
                        SalonService.is_deleted == False,
                    )
                if not salon_service:
                    try:
                        svc_check = await Service.find_one(
                            Service.id == salon_service_obj_id,
                            Service.is_deleted == False,
                        )
                        if svc_check:
                            service_id = str(svc_check.id)
                            salon_service_id = None
                    except Exception:
                        pass
                if not salon_service and not service_id:
                    raise ResourceNotFoundException(
                        f"Salon service ID '{salon_service_id}' not found"
                    )
                if salon_service:
                    if salon_service.service_id:
                        service_id = salon_service.service_id
                    else:
                        custom_service_name = (salon_service.custom_service_name or "").strip() or "Custom Service"
                    snapshot_price, pricing_type = resolve_applied_service_price(
                        is_member=is_member,
                        normal_price=float(salon_service.price),
                        member_price=getattr(salon_service, "member_price", None),
                        submitted_price=float(submitted_price) if submitted_price is not None else None,
                    )

            svc = None
            if service_id:
                try:
                    svc_obj_id = PydanticObjectId(service_id)
                except Exception as exc:
                    raise ResourceNotFoundException(f"Service ID '{service_id}' not found") from exc
                svc = await Service.find_one(Service.id == svc_obj_id, Service.is_deleted == False)
            if not svc and not custom_service_name:
                missing_id = service_id or salon_service_id or "unknown"
                raise ResourceNotFoundException(f"Service ID '{missing_id}' not found")

            if salon_service is None and svc is not None:
                snapshot_price, pricing_type = resolve_applied_service_price(
                    is_member=False,
                    normal_price=float(svc.price),
                    member_price=None,
                    submitted_price=float(submitted_price) if submitted_price is not None else None,
                )

            try:
                staff_obj_id = PydanticObjectId(item["staff_id"])
            except Exception as exc:
                raise ResourceNotFoundException(f"Staff ID '{item['staff_id']}' not found") from exc

            staff_user = await User.find_one(User.id == staff_obj_id, User.is_deleted == False)
            staff_name = None
            if staff_user:
                staff_name = user_display_name(staff_user)
            else:
                staff = await Staff.find_one(Staff.id == staff_obj_id, Staff.is_deleted == False)
                if not staff:
                    raise ResourceNotFoundException(f"Staff ID '{item['staff_id']}' not found")

            duration_minutes = svc.duration_minutes if svc else 30
            tax_rate = svc.tax_rate if svc else 0.0
            service_name = svc.name if svc else custom_service_name or "Custom Service"
            snapshot_service_id = str(svc.id) if svc else (salon_service_id or service_id or "")

            normal_catalog_price = float(salon_service.price) if salon_service else (float(svc.price) if svc else float(submitted_price or 0.0))
            calc_discount = max(0.0, round(normal_catalog_price - float(snapshot_price), 2)) if pricing_type == "MEMBER" and normal_catalog_price > float(snapshot_price) else 0.0
            calc_unit_price = normal_catalog_price if calc_discount > 0 else float(snapshot_price)

            total_duration += duration_minutes
            service_snapshots.append(
                ServiceSnapshot(
                    service_id=snapshot_service_id,
                    name=service_name,
                    price=float(snapshot_price),
                    unit_price=calc_unit_price,
                    discount=calc_discount,
                    duration_minutes=duration_minutes,
                    tax_rate=tax_rate,
                    pricing_type=pricing_type,
                    staff_id=item["staff_id"],
                    staff_name=staff_name,
                )
            )

        for item in products:
            product_id = item.get("product_id")
            salon_product_id = item.get("salon_product_id")
            snapshot_price = item.get("price", 0)
            try:
                product_quantity = int(item.get("quantity") or 1)
            except (TypeError, ValueError):
                product_quantity = 1
            if product_quantity < 1:
                product_quantity = 1
            if item.get("price") is not None:
                submitted_lines_total += float(item.get("price")) * product_quantity
            custom_product_name: Optional[str] = None
            brand_id: Optional[str] = None
            brand_name: Optional[str] = None

            if salon_product_id:
                try:
                    salon_product_obj_id = PydanticObjectId(salon_product_id)
                except Exception as exc:
                    raise ResourceNotFoundException(
                        f"Salon product ID '{salon_product_id}' not found"
                    ) from exc
                salon_product = await SalonProduct.find_one(
                    SalonProduct.id == salon_product_obj_id,
                    SalonProduct.salon_id == effective_salon_id,
                    SalonProduct.is_deleted == False,
                )
                if not salon_product:
                    salon_product = await SalonProduct.find_one(
                        SalonProduct.product_id == str(salon_product_id),
                        SalonProduct.salon_id == effective_salon_id,
                        SalonProduct.is_deleted == False,
                    )
                if not salon_product:
                    try:
                        prod_check = await Product.find_one(
                            Product.id == salon_product_obj_id,
                            Product.is_deleted == False,
                        )
                        if prod_check:
                            product_id = str(prod_check.id)
                            salon_product_id = None
                    except Exception:
                        pass
                if not salon_product and not product_id:
                    raise ResourceNotFoundException(
                        f"Salon product ID '{salon_product_id}' not found"
                    )
                if salon_product:
                    if salon_product.product_id:
                        product_id = salon_product.product_id
                    else:
                        custom_product_name = (
                            (salon_product.custom_product_name or "").strip() or "Custom Product"
                        )
                    brand_id = salon_product.brand_id
                    brand_name = salon_product.custom_brand_name
                    snapshot_price = item.get("price", salon_product.price)

            product = None
            if product_id:
                try:
                    prod_obj_id = PydanticObjectId(product_id)
                except Exception as exc:
                    raise ResourceNotFoundException(f"Product ID '{product_id}' not found") from exc
                product = await Product.find_one(
                    Product.id == prod_obj_id,
                    Product.is_deleted == False,
                )
            if not product and not custom_product_name:
                missing_id = product_id or salon_product_id or "unknown"
                raise ResourceNotFoundException(f"Product ID '{missing_id}' not found")

            try:
                staff_obj_id = PydanticObjectId(item["staff_id"])
            except Exception as exc:
                raise ResourceNotFoundException(f"Staff ID '{item['staff_id']}' not found") from exc

            staff_user = await User.find_one(User.id == staff_obj_id, User.is_deleted == False)
            staff_name = None
            if staff_user:
                staff_name = user_display_name(staff_user)
            else:
                staff = await Staff.find_one(Staff.id == staff_obj_id, Staff.is_deleted == False)
                if not staff:
                    raise ResourceNotFoundException(f"Staff ID '{item['staff_id']}' not found")

            product_name = product.name if product else custom_product_name or "Custom Product"
            if brand_id and not brand_name:
                from app.models.brand import Brand

                try:
                    brand = await Brand.find_one(
                        Brand.id == PydanticObjectId(brand_id),
                        Brand.is_deleted == False,
                    )
                    brand_name = brand.name if brand else None
                except Exception:
                    brand_name = None
            display_product_name = f"{product_name} ({brand_name})" if brand_name else product_name
            snapshot_product_id = str(product.id) if product else (salon_product_id or product_id or "")
            tax_rate = product.tax_rate if product else 0.0
            product_snapshots.append(
                ProductSnapshot(
                    product_id=snapshot_product_id,
                    salon_product_id=salon_product_id,
                    brand_id=brand_id,
                    name=display_product_name,
                    price=float(snapshot_price),
                    tax_rate=tax_rate,
                    quantity=product_quantity,
                    staff_id=item["staff_id"],
                    staff_name=staff_name,
                )
            )

        end_dt = start_dt + timedelta(minutes=total_duration)
        if tips is not None:
            existing_tip_staff_ids = {
                t.staff_id for t in (getattr(appointment, "tips", None) or []) if getattr(t, "staff_id", None)
            }
            validated_tips: Optional[List[Dict[str, Any]]] = await tip_service.validate_tip_entries(
                salon_id=effective_salon_id,
                tenant_id=getattr(appointment, "tenant_id", None) or getattr(customer, "tenant_id", None) or effective_salon_id,
                tips_payload=tips,
                existing_staff_ids=existing_tip_staff_ids,
            )
            tip_snapshots = [
                TipLineItem(
                    tip_id=t.get("tip_id"),
                    staff_id=t["staff_id"],
                    staff_name=t["staff_name"],
                    amount=t["amount"],
                )
                for t in validated_tips
            ]
            tips_total = tip_service.compute_tips_total(validated_tips)
        else:
            validated_tips = None
            tip_snapshots = list(getattr(appointment, "tips", None) or [])
            tips_total = tip_service.compute_tips_total(
                [t.model_dump() if hasattr(t, "model_dump") else dict(t) for t in tip_snapshots]
            )

        applied_lines_decimal = sum(
            (Decimal(str(s.price)) for s in service_snapshots), Decimal("0.00")
        ) + sum(
            (
                Decimal(str(p.price)) * Decimal(str(max(int(getattr(p, "quantity", 1) or 1), 1)))
                for p in product_snapshots
            ),
            Decimal("0.00"),
        )
        effective_total_amount = float(
            (applied_lines_decimal + Decimal(str(tips_total))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )

        if payment_status == "PAID":
            effective_paid = effective_total_amount
        elif payment_status == "PENDING":
            effective_paid = 0.0
        else:
            effective_paid = float(paid_amount or 0.0)
            if effective_paid <= 0:
                raise ImmutableResourceException("paid_amount must be greater than 0 for partial payment")
            if effective_paid >= effective_total_amount:
                raise ImmutableResourceException(
                    "paid_amount must be less than total_amount for PARTIALLY_PAID status"
                )

        prev_total = float(getattr(appointment, "total_price", 0.0) or 0.0)
        prev_paid = float(getattr(appointment, "paid_amount", 0.0) or 0.0)
        prev_payment_status = (getattr(appointment, "payment_status", None) or "PENDING").upper()
        prev_payment_type = (getattr(appointment, "payment_type", None) or "").upper()
        payment_changed = (
            prev_payment_status != (payment_status or "PENDING").upper()
            or abs(prev_paid - effective_paid) > 0.01
            or abs(prev_total - effective_total_amount) > 0.01
            or prev_payment_type != (payment_type or "").upper()
        )

        ist_dt = to_ist(start_dt)
        appointment.customer_id = customer_id
        appointment.customer_name = (
            customer.full_name.strip() if customer and customer.full_name else getattr(appointment, "customer_name", None)
        )
        appointment.customer_phone = (
            customer.phone if customer and customer.phone else getattr(appointment, "customer_phone", None)
        )
        appointment.staff_id = appointment_staff_id
        appointment.appointment_date = ist_dt.strftime("%Y-%m-%d")
        appointment.appointment_time = ist_dt.strftime("%H:%M")
        appointment.start_datetime = start_dt
        appointment.end_datetime = end_dt
        appointment.services = service_snapshots
        appointment.products = product_snapshots
        appointment.tips = tip_snapshots
        appointment.tip_amount = tips_total
        appointment.total_price = effective_total_amount
        appointment.payment_type = payment_type
        appointment.payment_status = payment_status
        appointment.paid_amount = effective_paid
        appointment.notes = notes
        if booking_source:
            appointment.booking_source = booking_source

        remaining_after = round(max(effective_total_amount - effective_paid, 0.0), 2)
        if isinstance(getattr(appointment, "payment_history", None), list):
            if len(appointment.payment_history) == 0 or (len(appointment.payment_history) == 1 and payment_changed):
                appointment.payment_history = [
                    PaymentHistoryEntry(
                        installment_number=1,
                        amount=round(effective_paid, 2),
                        payment_method=payment_type,
                        status_before="PENDING",
                        status_after=payment_status,
                        paid_amount_after=round(effective_paid, 2),
                        remaining_amount_after=remaining_after,
                        note=build_payment_history_note(
                            status_before="PENDING",
                            status_after=payment_status,
                            installment_number=1,
                            amount=effective_paid,
                            remaining_after=remaining_after,
                        ),
                        paid_at=now_utc(),
                    )
                ]
            elif len(appointment.payment_history) > 1 and payment_changed:
                next_inst = len(appointment.payment_history) + 1
                appointment.payment_history.append(
                    PaymentHistoryEntry(
                        installment_number=next_inst,
                        amount=round(max(effective_paid - prev_paid, 0.0), 2),
                        payment_method=payment_type,
                        status_before=prev_payment_status,
                        status_after=payment_status,
                        paid_amount_after=round(effective_paid, 2),
                        remaining_amount_after=remaining_after,
                        note=(
                            f"Bill edited — updated total Rs. {effective_total_amount:.2f}, "
                            f"paid Rs. {effective_paid:.2f}, remaining Rs. {remaining_after:.2f}"
                        ),
                        paid_at=now_utc(),
                    )
                )

        # Fetch salon details once before transaction
        try:
            salon = await Salon.find_one({"_id": PydanticObjectId(effective_salon_id), "is_deleted": False})
        except Exception:
            salon = None
        salon_name = salon.name if salon else "Salon"
        salon_phone = getattr(salon, "phone", "") or ""
        salon_addr = getattr(salon, "address", {}) or {}
        salon_address_str = (
            ", ".join(str(v) for v in salon_addr.values() if v)
            if isinstance(salon_addr, dict)
            else ""
        )

        service_payload = [
            {
                "service_id": s.service_id,
                "name": s.name,
                "price": s.price,
                "unit_price": getattr(s, "unit_price", None) or s.price,
                "discount": getattr(s, "discount", 0.0),
                "tax_rate": s.tax_rate,
                "staff_id": s.staff_id,
                "staff_name": s.staff_name,
            }
            for s in service_snapshots
        ]
        product_payload = [
            {
                "product_id": p.product_id,
                "salon_product_id": p.salon_product_id,
                "brand_id": p.brand_id,
                "name": p.name,
                "price": p.price,
                "tax_rate": p.tax_rate,
                "quantity": max(int(getattr(p, "quantity", 1) or 1), 1),
                "staff_id": p.staff_id,
                "staff_name": p.staff_name,
            }
            for p in product_snapshots
        ]
        customer_name_str = customer.full_name.strip() if customer.full_name else ""
        customer_phone_str = customer.phone or ""

        async with optional_mongo_transaction() as session:
            sk = {"session": session} if session is not None else {}
            await appointment.save(**sk)

            # Synchronize inventory changes on appointment edit (only for active, non-cancelled appointments)
            appt_status = getattr(appointment, "status", None) or getattr(appointment, "current_status", None)
            if appt_status != "CANCELLED":
                new_product_map: Dict[tuple, int] = {}
                for p in product_snapshots:
                    key = (p.product_id, getattr(p, "brand_id", None) or None)
                    new_product_map[key] = new_product_map.get(key, 0) + max(int(getattr(p, "quantity", 1) or 1), 1)

                all_product_keys = set(old_product_map.keys()) | set(new_product_map.keys())
                for prod_id, br_id in all_product_keys:
                    old_qty = old_product_map.get((prod_id, br_id), 0)
                    new_qty = new_product_map.get((prod_id, br_id), 0)
                    diff = new_qty - old_qty
                    if diff > 0:
                        try:
                            await self.inventory_service.deduct_sold_product(
                                salon_id=effective_salon_id,
                                product_id=prod_id,
                                brand_id=br_id,
                                quantity=diff,
                                reference_id=str(appointment.id),
                                session=session,
                            )
                        except CollectionWasNotInitialized:
                            pass
                    elif diff < 0:
                        try:
                            await self.inventory_service.restore_sold_product(
                                salon_id=effective_salon_id,
                                product_id=prod_id,
                                brand_id=br_id,
                                quantity=abs(diff),
                                reference_id=str(appointment.id),
                                notes=f"Stock restored from edited appointment {appointment.id}",
                                session=session,
                            )
                        except CollectionWasNotInitialized:
                            pass

            try:
                updated_bill = await self.bill_service.update_bill_from_appointment(
                    appointment_id=str(appointment.id),
                    salon_id=effective_salon_id,
                    salon_name=salon_name,
                    salon_phone=salon_phone,
                    salon_address=salon_address_str,
                    customer_id=customer_id,
                    customer_name=customer_name_str,
                    customer_phone=customer_phone_str,
                    services=service_payload,
                    products=product_payload,
                    payment_status=payment_status,
                    payment_method=payment_type,
                    total_amount=effective_total_amount,
                    paid_amount=effective_paid,
                    notes=appointment.notes,
                    tips=validated_tips,
                    session=session,
                )
            except CollectionWasNotInitialized:
                updated_bill = None

            try:
                updated_invoice = await self.billing_service.update_invoice_from_appointment(
                    appointment_id=str(appointment.id),
                    salon_id=effective_salon_id,
                    salon_name=salon_name,
                    salon_phone=salon_phone,
                    salon_address=salon_address_str,
                    customer_id=customer_id,
                    customer_name=customer_name_str,
                    customer_phone=customer_phone_str,
                    services=service_payload,
                    products=product_payload,
                    payment_status=payment_status,
                    payment_method=payment_type,
                    total_amount=effective_total_amount,
                    paid_amount=effective_paid,
                    notes=appointment.notes,
                    tips=validated_tips,
                    bill_id=str(updated_bill.id) if updated_bill else None,
                    session=session,
                )
                if updated_invoice and getattr(updated_invoice, "tips", None) is not None:
                    appointment.tips = list(updated_invoice.tips)
                    await appointment.save(**sk)
                    if updated_bill:
                        updated_bill.tips = list(updated_invoice.tips)
                        await updated_bill.save(**sk)
            except CollectionWasNotInitialized:
                pass

        return appointment



    async def change_status(self, appointment_id: str, new_status: str, reason: Optional[str] = None) -> Appointment:
        """Changes the status of an appointment with audited tracking."""
        appointment = await self.appointment_repo.get(appointment_id)
        user_id = tenant_context.get_user_id()
        old_status = getattr(appointment, "status", None) or appointment.current_status
        
        appointment.add_status(new_status, changed_by=user_id, reason=reason)
        await appointment.save()

        if new_status.upper() == "CANCELLED" and (old_status or "").upper() != "CANCELLED":
            for prod in (appointment.products or []):
                qty = max(int(getattr(prod, "quantity", 1) or 1), 1)
                try:
                    await self.inventory_service.restore_sold_product(
                        salon_id=appointment.salon_id,
                        product_id=prod.product_id,
                        brand_id=getattr(prod, "brand_id", None),
                        quantity=qty,
                        reference_id=str(appointment.id),
                        notes=f"Stock restored from cancelled appointment {appointment.id}",
                    )
                except Exception:
                    pass
            try:
                invoice = await self.appointment_repo.get_appointment_invoice(str(appointment.id))
                if invoice:
                    if invoice.status != "VOIDED":
                        invoice.status = "VOIDED"
                        await invoice.save()
                    await tip_service.reconcile_invoice_tip_collections(
                        invoice=invoice,
                        appointment_status="CANCELLED",
                        actor_id=user_id,
                        reason=reason or "Appointment cancelled",
                    )
            except Exception:
                pass

        return appointment

    async def update_payment_status(
        self,
        appointment_id: str,
        payment_status: str,
        paid_amount: Optional[float] = None,
        payment_type: Optional[str] = None,
    ) -> Appointment:
        """
        Advance payment on an unpaid/partial appointment.

        Allowed transitions:
        - PENDING → PARTIALLY_PAID | PAID
        - PARTIALLY_PAID → PAID
        PAID appointments cannot be updated.

        Each payment step is recorded on appointment, bill, and invoice payment ledger.
        """
        appointment = await self.appointment_repo.get(appointment_id)
        current = (appointment.payment_status or "PENDING").upper()
        target = payment_status.upper()

        if current == "PAID":
            raise ImmutableResourceException("Payment is already complete and cannot be updated")

        allowed: Dict[str, set] = {
            "PENDING": {"PARTIALLY_PAID", "PAID"},
            "PARTIALLY_PAID": {"PAID"},
        }
        if target not in allowed.get(current, set()):
            raise ImmutableResourceException(
                f"Cannot change payment status from {current} to {target}"
            )

        total = float(appointment.total_price or 0.0)
        previous_paid = float(appointment.paid_amount or 0.0)

        if target == "PAID":
            effective_paid = total
        else:
            effective_paid = float(paid_amount or 0.0)
            if effective_paid <= 0:
                raise ImmutableResourceException("paid_amount must be greater than 0 for partial payment")
            if effective_paid <= previous_paid:
                raise ImmutableResourceException(
                    "paid_amount must be greater than the amount already paid"
                )
            if effective_paid >= total:
                raise ImmutableResourceException(
                    "paid_amount must be less than total for PARTIALLY_PAID status"
                )

        delta = round(effective_paid - previous_paid, 2)
        remaining = round(max(total - effective_paid, 0.0), 2)
        method = payment_type or appointment.payment_type

        # Backfill missing first installment for older partial/pending records.
        if not appointment.payment_history and previous_paid > 0.01:
            prior_remaining = round(max(total - previous_paid, 0.0), 2)
            appointment.payment_history = [
                PaymentHistoryEntry(
                    installment_number=1,
                    amount=round(previous_paid, 2),
                    payment_method=appointment.payment_type,
                    status_before="PENDING",
                    status_after=current,
                    paid_amount_after=round(previous_paid, 2),
                    remaining_amount_after=prior_remaining,
                    note=build_payment_history_note(
                        status_before="PENDING",
                        status_after=current,
                        installment_number=1,
                        amount=previous_paid,
                        remaining_after=prior_remaining,
                    ),
                )
            ]

        installment_number = len(appointment.payment_history or []) + 1
        if installment_number < 1:
            installment_number = 1
        history_note = build_payment_history_note(
            status_before=current,
            status_after=target,
            installment_number=installment_number,
            amount=delta if delta > 0 else effective_paid,
            remaining_after=remaining,
        )
        history_entry = PaymentHistoryEntry(
            installment_number=installment_number,
            amount=round(delta if delta > 0 else effective_paid, 2),
            payment_method=method,
            status_before=current,
            status_after=target,
            paid_amount_after=round(effective_paid, 2),
            remaining_amount_after=remaining,
            note=history_note,
            paid_at=now_utc(),
        )

        appointment.payment_status = target
        appointment.paid_amount = round(effective_paid, 2)
        if payment_type:
            appointment.payment_type = payment_type
        if appointment.payment_history is None:
            appointment.payment_history = []
        appointment.payment_history.append(history_entry)
        await appointment.save()

        bill = await Bill.find_one(
            {"appointment_id": str(appointment.id), "is_deleted": False}
        )
        if bill:
            if not bill.payment_history and previous_paid > 0.01:
                prior_remaining = round(max(total - previous_paid, 0.0), 2)
                bill.payment_history = [
                    PaymentHistoryEntry(
                        installment_number=1,
                        amount=round(previous_paid, 2),
                        payment_method=appointment.payment_type,
                        status_before="PENDING",
                        status_after=current,
                        paid_amount_after=round(previous_paid, 2),
                        remaining_amount_after=prior_remaining,
                        note=build_payment_history_note(
                            status_before="PENDING",
                            status_after=current,
                            installment_number=1,
                            amount=previous_paid,
                            remaining_after=prior_remaining,
                        ),
                    )
                ]

            bill.payment_status = target
            bill.paid_amount = round(effective_paid, 2)
            bill.remaining_amount = remaining
            if method:
                bill.payment_method = method
            if bill.payment_history is None:
                bill.payment_history = []
            bill.payment_history.append(history_entry)
            await bill.save()

        invoice = await self.appointment_repo.get_appointment_invoice(str(appointment.id))
        if invoice:
            invoice_delta = round(effective_paid - float(invoice.paid_amount or 0.0), 2)
            invoice.payment_status = target
            invoice.paid_amount = round(effective_paid, 2)
            invoice.remaining_amount = remaining
            if method:
                invoice.payment_method = method
            await invoice.save()

            if invoice_delta > 0.01:
                payment = Payment(
                    invoice_id=str(invoice.id),
                    salon_id=appointment.salon_id,
                    amount=invoice_delta,
                    payment_method=method or "CASH",
                    status="SUCCESSFUL",
                    note=history_note,
                    installment_number=installment_number,
                    status_after=target,
                    paid_amount_after=round(effective_paid, 2),
                    remaining_amount_after=remaining,
                    tenant_id=invoice.tenant_id,
                    payment_date=now_utc(),
                )
                await payment.insert()

            try:
                await tip_service.reconcile_invoice_tip_collections(
                    invoice=invoice,
                    appointment_status=appointment.status,
                    actor_id=tenant_context.get_user_id(),
                    reason=history_note,
                )
            except CollectionWasNotInitialized:
                pass

        return appointment
