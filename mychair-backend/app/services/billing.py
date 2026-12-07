from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional, Dict, Any
from beanie.exceptions import CollectionWasNotInitialized
from app.models.billing import Invoice, InvoiceItem, Payment, build_payment_history_note
from app.models.tip import TipLineItem
from app.repositories.billing import InvoiceRepository, PaymentRepository
from app.core.exceptions import ResourceNotFoundException, ImmutableResourceException
from app.core import tenant_context
from app.services.inventory import InventoryService
from app.services.tip import tip_service
from app.utils.timezone import now_utc

class BillingService:
    def __init__(self) -> None:
        self.invoice_repo = InvoiceRepository()
        self.payment_repo = PaymentRepository()
        self.inventory_service = InventoryService()

    async def _generate_invoice_number(self, salon_id: str) -> str:
        """Generates a unique invoice number per salon: INV-{SALON_SHORT}-{SEQ:04d}."""
        count = await Invoice.find(
            {"salon_id": salon_id, "is_deleted": False}
        ).count()
        salon_short = salon_id[-4:].upper()
        return f"INV-{salon_short}-{str(count + 1).zfill(4)}"

    @staticmethod
    def _build_billing_whatsapp_payload(
        template_name: str,
        client_name: Optional[str],
        salon_name: Optional[str],
        invoice_number: Optional[str] = None,
        total_amount: Optional[float] = None,
        document_url: Optional[str] = None,
        document_filename: Optional[str] = None,
    ) -> tuple[Optional[Dict[str, Any]], Optional[List[Dict[str, Any]]]]:
        """
        Builds template variables and Meta components for outbound billing WhatsApp templates.
        Supports:
          - 'service_completion_thank_you' (body named parameters, no PDF header)
          - 'service_completion_thank_you_with_bill' (document header with invoice PDF + body named parameters)
          - 'hello_world' (no variables)
        """
        if template_name in ("service_completion_thank_you", "service_completion_thank_you_with_bill"):
            actual_client = (client_name or "").strip() or "Valued Customer"
            actual_salon = (salon_name or "").strip() or "Salon"
            actual_salon_repeat = actual_salon

            template_variables = {
                "client_name": actual_client,
                "salon_name": actual_salon,
                "salon_name_repeat": actual_salon_repeat,
            }

            components: List[Dict[str, Any]] = []

            # Document header component for PDF billing template
            if template_name == "service_completion_thank_you_with_bill":
                doc_param: Dict[str, Any] = {}
                if document_url:
                    doc_param["link"] = document_url
                if document_filename:
                    doc_param["filename"] = document_filename
                elif invoice_number:
                    doc_param["filename"] = f"{invoice_number}.pdf"
                else:
                    doc_param["filename"] = "invoice.pdf"

                components.append({
                    "type": "header",
                    "parameters": [
                        {
                            "type": "document",
                            "document": doc_param,
                        }
                    ],
                })

            # Body component with named parameters
            components.append({
                "type": "body",
                "parameters": [
                    {
                        "type": "text",
                        "parameter_name": "client_name",
                        "text": actual_client,
                    },
                    {
                        "type": "text",
                        "parameter_name": "salon_name",
                        "text": actual_salon,
                    },
                    {
                        "type": "text",
                        "parameter_name": "salon_name_repeat",
                        "text": actual_salon_repeat,
                    },
                ],
            })
            return template_variables, components
        elif template_name == "hello_world":
            return None, None
        else:
            # Fallback for custom templates
            template_variables = {
                "1": client_name or "Valued Customer",
                "2": salon_name or "Salon",
                "3": invoice_number or "",
                "4": f"{total_amount:.2f}" if total_amount is not None else "0.00",
            }
            return template_variables, None

    async def _dispatch_billing_whatsapp(
        self,
        salon_id: str,
        invoice: Invoice,
        customer_id: Optional[str] = None,
        customer_name: Optional[str] = None,
        customer_phone: Optional[str] = None,
        salon_name: Optional[str] = None,
        send_whatsapp: bool = False,
        send_bill_pdf: bool = False,
        language_code: Optional[str] = None,
    ) -> Optional[Any]:
        """
        Unified helper for dispatching billing WhatsApp notifications.
        Decoupled safely so billing completion is never blocked by WhatsApp failures.
        """
        effective_send_whatsapp = bool(send_whatsapp)
        effective_send_bill_pdf = bool(send_bill_pdf) if effective_send_whatsapp else False

        if not effective_send_whatsapp:
            import logging
            logging.getLogger("billing").info(
                "WhatsApp billing notification skipped for invoice %s (send_whatsapp is False)",
                getattr(invoice, "id", None),
            )
            return None

        phone = (customer_phone or getattr(invoice, "customer_phone", "") or "").strip()
        if not phone:
            import logging
            logging.getLogger("billing").info(
                "WhatsApp billing notification skipped for invoice %s: no recipient phone",
                getattr(invoice, "id", None),
            )
            return None

        try:
            from app.core.config import settings
            from app.services.whatsapp import whatsapp_service

            creds = await whatsapp_service.resolve_sender_credentials(salon_id)
            if not creds.is_valid:
                import logging
                logging.getLogger("billing").warning(
                    "WhatsApp billing credentials invalid for salon %s (invoice %s)",
                    salon_id,
                    getattr(invoice, "id", None),
                )
                return None

            account = creds.salon_account or await whatsapp_service.get_salon_account(salon_id)
            if account and not account.features.get("billing_enabled", True):
                return None

            # Template selection
            if not effective_send_bill_pdf:
                template_name = settings.WHATSAPP_BILLING_TEMPLATE or "service_completion_thank_you"
                attachment_type = "NONE"
                document_url = None
            else:
                template_name = settings.WHATSAPP_BILLING_PDF_TEMPLATE or "service_completion_thank_you_with_bill"
                attachment_type = "BILL_PDF"
                from app.services.invoice_pdf import InvoicePDFService
                pdf_svc = InvoicePDFService()
                document_url = await pdf_svc.ensure_invoice_pdf_url(invoice)

            if creds.sender_type == "SALON" and account and account.templates:
                custom_key = "bill_receipt_pdf" if effective_send_bill_pdf else "bill_receipt"
                if custom_key in account.templates:
                    template_name = account.templates.get(custom_key, template_name)

            real_client_name = (customer_name or getattr(invoice, "customer_name", "") or "").strip()
            cid = customer_id or getattr(invoice, "customer_id", None)
            if not real_client_name and cid:
                try:
                    from app.models.customer import Customer
                    from beanie import PydanticObjectId
                    cust = await Customer.find_one({"_id": PydanticObjectId(cid), "is_deleted": False})
                    if cust:
                        real_client_name = (cust.full_name or cust.first_name or "").strip()
                except Exception:
                    pass

            real_salon_name = (salon_name or getattr(invoice, "salon_name", "") or "").strip()
            if not real_salon_name and salon_id:
                try:
                    from app.models.salon import Salon
                    from beanie import PydanticObjectId
                    sal = await Salon.find_one({"_id": PydanticObjectId(salon_id), "is_deleted": False})
                    if sal and sal.name:
                        real_salon_name = sal.name.strip()
                except Exception:
                    pass

            template_variables, components = self._build_billing_whatsapp_payload(
                template_name=template_name,
                client_name=real_client_name,
                salon_name=real_salon_name,
                invoice_number=getattr(invoice, "invoice_number", None),
                total_amount=getattr(invoice, "total_amount", None),
                document_url=document_url,
                document_filename=f"{getattr(invoice, 'invoice_number', 'invoice')}.pdf",
            )

            resolved_language = (
                language_code
                or getattr(settings, "WHATSAPP_TEMPLATE_LANGUAGE", None)
                or "en"
            ).strip()

            return await whatsapp_service.send_template_message(
                salon_id=salon_id,
                customer_id=cid,
                recipient_phone=phone,
                message_type="BILL_RECEIPT",
                template_name=template_name,
                language_code=resolved_language,
                template_variables=template_variables,
                components=components,
                reference_type="BILL",
                reference_id=str(getattr(invoice, "id", "")),
                attachment_type=attachment_type,
            )
        except Exception as exc:
            import logging
            logging.getLogger("billing").warning(
                "WhatsApp bill notification async dispatch exception for invoice %s (billing remains successful): %s",
                getattr(invoice, "id", None),
                exc,
            )
            return None

    async def create_invoice_from_appointment(
        self,
        appointment_id: str,
        salon_id: str,
        salon_name: str,
        salon_phone: str,
        salon_address: str,
        customer_id: str,
        customer_name: str,
        customer_phone: str,
        services: List[Dict[str, Any]],
        products: List[Dict[str, Any]],
        payment_status: str,
        payment_method: str,
        total_amount: float,
        paid_amount: float,
        notes: Optional[str] = None,
        tips: Optional[List[Dict[str, Any]]] = None,
        bill_id: Optional[str] = None,
        send_whatsapp: bool = False,
        send_bill_pdf: bool = False,
        deduct_inventory: bool = True,
        session: Any = None,
    ) -> Invoice:
        """
        Auto-creates a finalized invoice from an appointment submission.
        Snapshots all appointment data permanently — no manual entry needed.
        """
        if appointment_id:
            existing = await Invoice.find_one(
                {"appointment_id": appointment_id, "is_deleted": False}
            )
            if existing:
                return await self.update_invoice_from_appointment(
                    appointment_id=appointment_id,
                    salon_id=salon_id,
                    salon_name=salon_name,
                    salon_phone=salon_phone,
                    salon_address=salon_address,
                    customer_id=customer_id,
                    customer_name=customer_name,
                    customer_phone=customer_phone,
                    services=services,
                    products=products,
                    payment_status=payment_status,
                    payment_method=payment_method,
                    total_amount=total_amount,
                    paid_amount=paid_amount,
                    notes=notes,
                    tips=tips,
                    bill_id=bill_id,
                    send_whatsapp=send_whatsapp,
                    send_bill_pdf=send_bill_pdf,
                    session=session,
                )

        invoice_number = await self._generate_invoice_number(salon_id)
        invoice_items: List[InvoiceItem] = []
        subtotal = 0.0
        tax_amount = 0.0
        discount_amount = 0.0

        for svc in services:
            applied_price = float(svc.get("price", 0.0))
            discount = float(svc.get("discount", 0.0))
            unit_price = float(svc.get("unit_price") or (applied_price + discount))
            tax_rate = float(svc.get("tax_rate", 0.0))
            line_subtotal = (unit_price * 1) - discount
            line_tax = line_subtotal * (tax_rate / 100.0)
            subtotal += unit_price
            discount_amount += discount
            tax_amount += line_tax
            invoice_items.append(
                InvoiceItem(
                    item_type="SERVICE",
                    item_id=svc.get("service_id", ""),
                    name=svc.get("name", "Service"),
                    quantity=1,
                    unit_price=unit_price,
                    tax_rate=tax_rate,
                    discount=discount,
                    staff_id=svc.get("staff_id"),
                    staff_name=svc.get("staff_name"),
                )
            )

        for prod in products:
            applied_price = float(prod.get("price", 0.0))
            discount = float(prod.get("discount", 0.0))
            unit_price = float(prod.get("unit_price") or (applied_price + discount))
            tax_rate = float(prod.get("tax_rate", 0.0))
            try:
                quantity = int(prod.get("quantity") or 1)
            except (TypeError, ValueError):
                quantity = 1
            quantity = max(1, quantity)
            line_subtotal = (unit_price * quantity) - discount
            line_tax = line_subtotal * (tax_rate / 100.0)
            subtotal += unit_price * quantity
            discount_amount += discount
            tax_amount += line_tax
            invoice_items.append(
                InvoiceItem(
                    item_type="PRODUCT",
                    item_id=prod.get("product_id") or prod.get("id", ""),
                    salon_product_id=prod.get("salon_product_id"),
                    brand_id=prod.get("brand_id"),
                    name=prod.get("name", "Product"),
                    quantity=quantity,
                    unit_price=unit_price,
                    tax_rate=tax_rate,
                    discount=discount,
                    staff_id=prod.get("staff_id"),
                    staff_name=prod.get("staff_name"),
                )
            )

        tip_amount = tip_service.compute_tips_total(tips or [])
        tip_snapshots = [
            TipLineItem(
                tip_id=t.get("tip_id"),
                staff_id=t["staff_id"],
                staff_name=t.get("staff_name") or "Staff",
                amount=float(t["amount"]),
            )
            for t in (tips or [])
        ]
        computed_total = round((subtotal - discount_amount) + tax_amount + tip_amount, 2)
        effective_total = float(total_amount) if total_amount is not None else computed_total
        effective_paid = float(paid_amount) if paid_amount is not None else effective_total
        remaining = max(0.0, effective_total - effective_paid)

        invoice = Invoice(
            salon_id=salon_id,
            salon_name=salon_name,
            salon_phone=salon_phone,
            salon_address=salon_address,
            customer_id=customer_id,
            customer_name=customer_name,
            customer_phone=customer_phone,
            appointment_id=appointment_id,
            invoice_number=invoice_number,
            status="FINALIZED",
            payment_status=payment_status,
            payment_method=payment_method,
            notes=notes,
            items=invoice_items,
            tips=tip_snapshots,
            subtotal=round(subtotal, 2),
            tax_amount=round(tax_amount, 2),
            discount_amount=round(discount_amount, 2),
            tip_amount=round(tip_amount, 2),
            total_amount=round(effective_total, 2),
            paid_amount=round(effective_paid, 2),
            remaining_amount=round(remaining, 2),
            finalized_at=now_utc(),
        )
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        await invoice.insert(**sk)

        # Sync persistent StaffTip ledger records when tips are provided
        if tips:
            try:
                synced_snapshots = await tip_service.sync_invoice_tips(
                    invoice=invoice,
                    tips_payload=tips,
                    customer_id=customer_id,
                    customer_name=customer_name,
                    customer_phone=customer_phone,
                    appointment_id=appointment_id,
                    bill_id=bill_id,
                    actor_id=tenant_context.get_user_id(),
                    session=session,
                )
                invoice.tips = synced_snapshots
                invoice.tip_amount = tip_service.compute_tips_total(
                    [t.model_dump() for t in synced_snapshots]
                )
                await invoice.save(**sk)
            except CollectionWasNotInitialized:
                pass

        # Record initial paid amount in the payment ledger (partial or full).
        if effective_paid > 0:
            installment_number = 1
            note = build_payment_history_note(
                status_before="PENDING",
                status_after=payment_status,
                installment_number=installment_number,
                amount=round(effective_paid, 2),
                remaining_after=round(remaining, 2),
            )
            normalized_method = (payment_method or "CASH").strip().upper() or "CASH"
            payment = Payment(
                invoice_id=str(invoice.id),
                salon_id=salon_id,
                tenant_id=invoice.tenant_id or tenant_context.get_tenant_id() or salon_id,
                amount=round(effective_paid, 2),
                payment_method=normalized_method,
                status="SUCCESSFUL",
                note=note,
                installment_number=installment_number,
                status_after=payment_status,
                paid_amount_after=round(effective_paid, 2),
                remaining_amount_after=round(remaining, 2),
                payment_date=now_utc(),
            )
            await payment.insert(**sk)

        if deduct_inventory:
            for item in invoice.items:
                if item.item_type != "PRODUCT":
                    continue
                try:
                    await self.inventory_service.deduct_sold_product(
                        salon_id=salon_id,
                        product_id=item.item_id,
                        brand_id=item.brand_id,
                        quantity=item.quantity,
                        reference_id=str(invoice.id),
                        session=session,
                    )
                except ResourceNotFoundException:
                    continue

        # Decoupled WhatsApp notification trigger — billing completion is never blocked by WhatsApp failures
        await self._dispatch_billing_whatsapp(
            salon_id=salon_id,
            invoice=invoice,
            customer_id=customer_id,
            customer_name=customer_name,
            customer_phone=customer_phone,
            salon_name=salon_name,
            send_whatsapp=send_whatsapp,
            send_bill_pdf=send_bill_pdf,
        )

        return invoice

    async def create_draft_invoice(
        self,
        salon_id: str,
        customer_id: str,
        appointment_id: Optional[str],
        items_payload: List[Dict[str, Any]],
        tips_payload: Optional[List[Dict[str, Any]]] = None,
    ) -> Invoice:
        """
        Creates an invoice in DRAFT state.
        Allows editing until finalized.
        """
        invoice_items: List[InvoiceItem] = []
        subtotal = 0.0
        tax_amount = 0.0
        discount_amount = 0.0
        
        for item in items_payload:
            qty = item.get("quantity", 1)
            unit_price = item.get("unit_price", 0.0)
            disc = item.get("discount", 0.0)
            tax_rate = item.get("tax_rate", 0.0)
            
            line_subtotal = (unit_price * qty) - disc
            line_tax = line_subtotal * (tax_rate / 100.0)
            
            subtotal += line_subtotal
            tax_amount += line_tax
            discount_amount += disc
            
            invoice_items.append(
                InvoiceItem(
                    item_type=item.get("item_type", "SERVICE"),
                    item_id=item.get("item_id"),
                    name=item.get("name"),
                    quantity=qty,
                    unit_price=unit_price,
                    tax_rate=tax_rate,
                    discount=disc
                )
            )
            
        validated_tips: List[Dict[str, Any]] = []
        if tips_payload:
            try:
                validated_tips = await tip_service.validate_tip_entries(
                    salon_id=salon_id,
                    tenant_id=tenant_context.get_tenant_id() or salon_id,
                    tips_payload=tips_payload,
                )
            except CollectionWasNotInitialized:
                validated_tips = tips_payload

        tip_amount = tip_service.compute_tips_total(validated_tips)
        tip_snapshots = [
            TipLineItem(
                tip_id=t.get("tip_id"),
                staff_id=t["staff_id"],
                staff_name=t.get("staff_name") or "Staff",
                amount=float(t["amount"]),
            )
            for t in validated_tips
        ]
        total_amount = round(subtotal + tax_amount + tip_amount, 2)
        
        # Generate elegant timestamped unique invoice number
        timestamp = datetime.now().strftime("%y%m%d%H%M%S")
        invoice_number = f"INV-{timestamp}"
        
        invoice_data = {
            "salon_id": salon_id,
            "customer_id": customer_id,
            "appointment_id": appointment_id,
            "invoice_number": invoice_number,
            "status": "DRAFT",
            "items": invoice_items,
            "tips": tip_snapshots,
            "subtotal": round(subtotal, 2),
            "tax_amount": round(tax_amount, 2),
            "discount_amount": round(discount_amount, 2),
            "tip_amount": round(tip_amount, 2),
            "total_amount": total_amount,
            "paid_amount": 0.0,
            "remaining_amount": total_amount,
        }
        
        invoice = await self.invoice_repo.create(invoice_data)
        if validated_tips:
            try:
                synced = await tip_service.sync_invoice_tips(
                    invoice=invoice,
                    tips_payload=validated_tips,
                    customer_id=customer_id,
                    customer_name=getattr(invoice, "customer_name", None),
                    customer_phone=getattr(invoice, "customer_phone", None),
                    appointment_id=appointment_id,
                    actor_id=tenant_context.get_user_id(),
                )
                invoice.tips = synced
                invoice.tip_amount = tip_service.compute_tips_total(
                    [t.model_dump() for t in synced]
                )
                await invoice.save()
            except CollectionWasNotInitialized:
                pass
        return invoice

    async def update_draft_invoice(
        self,
        invoice_id: str,
        items_payload: Optional[List[Dict[str, Any]]] = None,
        tips_payload: Optional[List[Dict[str, Any]]] = None,
    ) -> Invoice:
        """Updates items and/or tips on a DRAFT invoice before finalization."""
        invoice = await self.invoice_repo.get(invoice_id)
        if invoice.status != "DRAFT":
            raise ImmutableResourceException("Only DRAFT invoices can be edited directly.")

        if items_payload is not None:
            invoice_items: List[InvoiceItem] = []
            subtotal = 0.0
            tax_amount = 0.0
            discount_amount = 0.0
            for item in items_payload:
                qty = item.get("quantity", 1)
                unit_price = item.get("unit_price", 0.0)
                disc = item.get("discount", 0.0)
                tax_rate = item.get("tax_rate", 0.0)
                line_subtotal = (unit_price * qty) - disc
                line_tax = line_subtotal * (tax_rate / 100.0)
                subtotal += line_subtotal
                tax_amount += line_tax
                discount_amount += disc
                invoice_items.append(
                    InvoiceItem(
                        item_type=item.get("item_type", "SERVICE"),
                        item_id=item.get("item_id"),
                        name=item.get("name"),
                        quantity=qty,
                        unit_price=unit_price,
                        tax_rate=tax_rate,
                        discount=disc,
                    )
                )
            invoice.items = invoice_items
            invoice.subtotal = round(subtotal, 2)
            invoice.tax_amount = round(tax_amount, 2)
            invoice.discount_amount = round(discount_amount, 2)

        if tips_payload is not None:
            try:
                synced = await tip_service.sync_invoice_tips(
                    invoice=invoice,
                    tips_payload=tips_payload,
                    customer_id=invoice.customer_id,
                    customer_name=invoice.customer_name,
                    customer_phone=invoice.customer_phone,
                    appointment_id=invoice.appointment_id,
                    actor_id=tenant_context.get_user_id(),
                )
                invoice.tips = synced
                invoice.tip_amount = tip_service.compute_tips_total(
                    [t.model_dump() for t in synced]
                )
            except CollectionWasNotInitialized:
                invoice.tips = [
                    TipLineItem(
                        tip_id=t.get("tip_id"),
                        staff_id=t["staff_id"],
                        staff_name=t.get("staff_name") or "Staff",
                        amount=float(t["amount"]),
                    )
                    for t in tips_payload
                ]
                invoice.tip_amount = tip_service.compute_tips_total(tips_payload)

        invoice.total_amount = round(
            float(invoice.subtotal or 0.0)
            + float(invoice.tax_amount or 0.0)
            + float(getattr(invoice, "tip_amount", 0.0) or 0.0),
            2,
        )
        invoice.remaining_amount = round(
            max(float(invoice.total_amount) - float(invoice.paid_amount or 0.0), 0.0), 2
        )
        await invoice.save()
        return invoice

    async def cancel_invoice(
        self,
        invoice_id: str,
        reason: Optional[str] = None,
        actor_id: Optional[str] = None,
    ) -> Invoice:
        """Voids/cancels an invoice and reconciles tips (creating recovery if paid out)."""
        invoice = await self.invoice_repo.get(invoice_id)
        if invoice.status == "VOIDED":
            return invoice

        invoice.status = "VOIDED"
        if reason:
            invoice.notes = f"{invoice.notes} | Cancelled: {reason}".strip(" |") if invoice.notes else f"Cancelled: {reason}"
        await invoice.save()

        if invoice.appointment_id:
            try:
                from app.models.appointment import Appointment
                from beanie import PydanticObjectId
                appt = await Appointment.find_one(
                    {"_id": PydanticObjectId(invoice.appointment_id), "is_deleted": False}
                )
                if appt and (appt.status or "").upper() != "CANCELLED":
                    appt.add_status("CANCELLED", changed_by=actor_id or tenant_context.get_user_id(), reason=reason)
                    await appt.save()
            except Exception:
                pass

        try:
            await tip_service.reconcile_invoice_tip_collections(
                invoice=invoice,
                appointment_status="CANCELLED",
                actor_id=actor_id or tenant_context.get_user_id(),
                reason=reason or "Invoice cancelled",
            )
        except CollectionWasNotInitialized:
            pass

        return invoice

    async def delete_invoice(
        self,
        invoice_id: str,
        actor_id: Optional[str] = None,
    ) -> Invoice:
        """Soft-deletes an invoice only if it is DRAFT or unpaid with no paid-out tips."""
        invoice = await self.invoice_repo.get(invoice_id)
        if float(invoice.paid_amount or 0.0) > 0.01 and invoice.status != "DRAFT":
            raise ImmutableResourceException(
                "Paid or partially paid invoices cannot be deleted; cancel or refund instead."
            )
        try:
            from app.models.tip import StaffTip
            tips = await StaffTip.find({"invoice_id": str(invoice.id), "is_deleted": False}).to_list()
            if any(float(t.paid_out_amount or 0.0) > 0.005 for t in tips):
                raise ImmutableResourceException(
                    "Cannot delete invoice with already paid-out staff tips; cancel the invoice instead."
                )
            for t in tips:
                t.is_deleted = True
                t.deleted_at = now_utc()
                t.is_cancelled = True
                t.collection_status = "CANCELLED"
                t.payout_status = "CANCELLED"
                await t.save()
        except CollectionWasNotInitialized:
            pass

        invoice.is_deleted = True
        invoice.deleted_at = now_utc()
        invoice.status = "VOIDED"
        await invoice.save()
        return invoice

    async def finalize_invoice(self, invoice_id: str) -> Invoice:
        """
        Finalizes a draft invoice.
        Freezes calculations and transitions state to FINALIZED, blocking further line modifications.
        """
        invoice = await self.invoice_repo.get(invoice_id)
        if invoice.status != "DRAFT":
            raise ImmutableResourceException("Only DRAFT invoices can be finalized.")
            
        invoice.finalize()
        if invoice.remaining_amount <= 0 and float(invoice.total_amount or 0.0) > float(invoice.paid_amount or 0.0):
            invoice.remaining_amount = round(float(invoice.total_amount) - float(invoice.paid_amount or 0.0), 2)
        await invoice.save()

        try:
            await tip_service.reconcile_invoice_tip_collections(
                invoice=invoice,
                actor_id=tenant_context.get_user_id(),
                reason="Invoice finalized",
            )
        except CollectionWasNotInitialized:
            pass

        # Decoupled WhatsApp notification trigger on draft invoice finalization
        await self._dispatch_billing_whatsapp(
            salon_id=invoice.salon_id,
            invoice=invoice,
            customer_id=invoice.customer_id,
            customer_name=invoice.customer_name,
            customer_phone=invoice.customer_phone,
            salon_name=invoice.salon_name,
            send_whatsapp=True,
            send_bill_pdf=False,
        )

        return invoice

    async def record_payment(
        self,
        invoice_id: str,
        amount: float,
        payment_method: str,  # CASH, CARD, UPI, LOYALTY
        transaction_reference: Optional[str] = None
    ) -> Payment:
        """
        Records a transaction payment against a finalized invoice.
        Enforces balance validations and invoice immutability parameters.
        Supports split payments (e.g. paying cash + card).
        """
        invoice = await self.invoice_repo.get(invoice_id)
        
        # Enforce billing status checks
        if invoice.status == "DRAFT":
            raise ImmutableResourceException("Cannot record payment on a DRAFT invoice. Finalize it first.")
        if invoice.status in ["VOIDED", "PAID"]:
            raise ImmutableResourceException(f"Cannot apply payment to an invoice that is already {invoice.status}.")
            
        remaining_balance = invoice.total_amount - invoice.paid_amount
        if amount > remaining_balance + 0.01:  # Allow minimal float rounding delta
            raise ImmutableResourceException(f"Payment amount ${amount} exceeds outstanding balance ${remaining_balance:.2f}.")
            
        normalized_method = (payment_method or "CASH").strip().upper() or "CASH"
        new_paid = round(float(invoice.paid_amount or 0.0) + float(amount), 2)
        new_remaining = round(max(float(invoice.total_amount or 0.0) - new_paid, 0.0), 2)
        new_payment_status = "PAID" if new_remaining <= 0.01 else "PARTIALLY_PAID"

        # Create separate, immutable payment log
        payment_data: Dict[str, Any] = {
            "invoice_id": invoice_id,
            "salon_id": invoice.salon_id,
            "amount": round(float(amount), 2),
            "payment_method": normalized_method,
            "status": "SUCCESSFUL",
            "transaction_reference": transaction_reference,
            "status_after": new_payment_status,
            "paid_amount_after": new_paid,
            "remaining_amount_after": new_remaining,
            "payment_date": now_utc(),
        }
        if getattr(invoice, "tenant_id", None):
            payment_data["tenant_id"] = invoice.tenant_id
        payment = await self.payment_repo.create(payment_data)

        # Update invoice balance
        invoice.paid_amount = new_paid
        invoice.remaining_amount = new_remaining
        invoice.payment_status = new_payment_status
        if invoice.paid_amount >= invoice.total_amount - 0.01:
            invoice.status = "PAID"
        await invoice.save()

        if invoice.appointment_id:
            try:
                from app.models.appointment import Appointment
                from app.models.bill import Bill
                from beanie import PydanticObjectId
                appt = await Appointment.find_one(
                    {"_id": PydanticObjectId(invoice.appointment_id), "is_deleted": False}
                )
                if appt:
                    appt.paid_amount = new_paid
                    appt.payment_status = new_payment_status
                    appt.payment_type = normalized_method
                    await appt.save()
                bill = await Bill.find_one(
                    {"appointment_id": invoice.appointment_id, "is_deleted": False}
                )
                if bill:
                    bill.paid_amount = new_paid
                    bill.remaining_amount = new_remaining
                    bill.payment_status = new_payment_status
                    bill.payment_method = normalized_method
                    await bill.save()
            except Exception:
                pass

        try:
            await tip_service.reconcile_invoice_tip_collections(
                invoice=invoice,
                actor_id=tenant_context.get_user_id(),
                reason=f"Payment of Rs. {float(amount):.2f} recorded via {normalized_method}",
            )
        except CollectionWasNotInitialized:
            pass

        return payment

    async def record_refund(self, payment_id: str, amount: float, reason: Optional[str] = None) -> Payment:
        """
        Processes a full or partial refund for a recorded payment.
        Updates billing states and outstanding balances dynamically.
        """
        payment = await self.payment_repo.get(payment_id)
        if payment.status != "SUCCESSFUL":
            raise ImmutableResourceException("Can only refund successful payments.")

        max_refundable = payment.amount - payment.refunded_amount
        if amount > max_refundable:
            raise ImmutableResourceException(f"Cannot refund ${amount}. Maximum refundable remaining is ${max_refundable:.2f}")

        invoice = await self.invoice_repo.get(payment.invoice_id)

        # Update payment refund statistics
        payment.refunded_amount = round(float(payment.refunded_amount or 0.0) + float(amount), 2)
        payment.refund_reason = reason
        if payment.refunded_amount >= payment.amount - 0.01:
            payment.status = "REFUNDED"
        await payment.save()

        # Update invoice statistics
        invoice.paid_amount = round(max(float(invoice.paid_amount or 0.0) - float(amount), 0.0), 2)
        invoice.remaining_amount = round(max(float(invoice.total_amount or 0.0) - invoice.paid_amount, 0.0), 2)
        if invoice.paid_amount <= 0.01:
            invoice.payment_status = "PENDING"
        elif invoice.paid_amount < invoice.total_amount - 0.01:
            invoice.payment_status = "PARTIALLY_PAID"
        if invoice.status == "PAID" and invoice.paid_amount < invoice.total_amount:
            invoice.status = "FINALIZED"
        await invoice.save()

        if invoice.appointment_id:
            try:
                from app.models.appointment import Appointment
                from app.models.bill import Bill
                from beanie import PydanticObjectId
                appt = await Appointment.find_one(
                    {"_id": PydanticObjectId(invoice.appointment_id), "is_deleted": False}
                )
                if appt:
                    appt.paid_amount = invoice.paid_amount
                    appt.payment_status = invoice.payment_status
                    await appt.save()
                bill = await Bill.find_one(
                    {"appointment_id": invoice.appointment_id, "is_deleted": False}
                )
                if bill:
                    bill.paid_amount = invoice.paid_amount
                    bill.remaining_amount = invoice.remaining_amount
                    bill.payment_status = invoice.payment_status
                    await bill.save()
            except Exception:
                pass

        try:
            await tip_service.reconcile_invoice_tip_collections(
                invoice=invoice,
                actor_id=tenant_context.get_user_id(),
                reason=reason or f"Refund of Rs. {float(amount):.2f} processed",
                is_refund=True,
            )
        except CollectionWasNotInitialized:
            pass

        return payment

    async def _sync_payments_for_edited_invoice(
        self,
        *,
        invoice: Invoice,
        salon_id: str,
        payment_status: str,
        payment_method: str,
        effective_paid: float,
        remaining: float,
        session: Any = None,
    ) -> None:
        """Keep Payment ledger records consistent with edited invoice totals, method, and status without creating duplicates."""
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        try:
            existing_payments = await Payment.find(
                {"invoice_id": str(invoice.id), "is_deleted": False},
                **sk,
            ).sort("+payment_date", "+_id").to_list()
        except Exception:
            # Isolated unit tests may mock Invoice without initializing Beanie Payment collection.
            return

        from app.services.payment_summary import is_payment_excluded

        normalized_method = (payment_method or getattr(invoice, "payment_method", None) or "CASH").strip().upper() or "CASH"
        normalized_status = (payment_status or "PENDING").strip().upper()
        target_paid = round(max(float(effective_paid or 0.0), 0.0), 2)
        target_remaining = round(max(float(remaining or 0.0), 0.0), 2)

        active_payments = [
            p for p in existing_payments if not is_payment_excluded(getattr(p, "status", None))
        ]
        refunded_partial_net = round(
            sum(
                max(float(p.amount or 0.0) - float(p.refunded_amount or 0.0), 0.0)
                for p in active_payments
                if float(getattr(p, "refunded_amount", 0.0) or 0.0) > 0.01
            ),
            2,
        )
        editable_payments = [
            p for p in active_payments if float(getattr(p, "refunded_amount", 0.0) or 0.0) <= 0.01
        ]
        if refunded_partial_net > target_paid + 0.01:
            raise ImmutableResourceException(
                "Paid amount cannot be reduced below existing non-refunded payment records; process a refund instead"
            )
        target_editable_total = round(max(target_paid - refunded_partial_net, 0.0), 2)

        if len(editable_payments) == 0:
            if target_editable_total > 0.01:
                raw_tenant_id = getattr(invoice, "tenant_id", None)
                safe_tenant_id = (
                    raw_tenant_id
                    if isinstance(raw_tenant_id, str) and raw_tenant_id
                    else (tenant_context.get_tenant_id() or salon_id)
                )
                inst_num = len(existing_payments) + 1
                payment = Payment(
                    invoice_id=str(invoice.id),
                    salon_id=salon_id,
                    tenant_id=safe_tenant_id,
                    amount=target_editable_total,
                    payment_method=normalized_method,
                    status="SUCCESSFUL",
                    note=build_payment_history_note(
                        status_before="PENDING",
                        status_after=normalized_status,
                        installment_number=inst_num,
                        amount=target_editable_total,
                        remaining_after=target_remaining,
                    ),
                    installment_number=inst_num,
                    status_after=normalized_status,
                    paid_amount_after=target_paid,
                    remaining_amount_after=target_remaining,
                    payment_date=now_utc(),
                )
                await payment.insert(**sk)
            return

        if len(editable_payments) == 1:
            pmt = editable_payments[0]
            if target_editable_total <= 0.01:
                pmt.is_deleted = True
                await pmt.save(**sk)
            else:
                unchanged = (
                    abs(float(pmt.amount or 0.0) - target_editable_total) <= 0.01
                    and (pmt.payment_method or "").strip().upper() == normalized_method
                    and (pmt.status_after or "").strip().upper() == normalized_status
                    and abs(float(pmt.paid_amount_after or 0.0) - target_paid) <= 0.01
                    and abs(float(pmt.remaining_amount_after or 0.0) - target_remaining) <= 0.01
                )
                if not unchanged:
                    inst_num = pmt.installment_number or 1
                    pmt.amount = target_editable_total
                    pmt.payment_method = normalized_method
                    pmt.status_after = normalized_status
                    pmt.paid_amount_after = target_paid
                    pmt.remaining_amount_after = target_remaining
                    pmt.note = build_payment_history_note(
                        status_before="PENDING",
                        status_after=normalized_status,
                        installment_number=inst_num,
                        amount=target_editable_total,
                        remaining_after=target_remaining,
                    )
                    await pmt.save(**sk)
            return

        current_editable_total = round(sum(float(p.amount or 0.0) for p in editable_payments), 2)
        delta = round(target_editable_total - current_editable_total, 2)

        if target_editable_total <= 0.01:
            for pmt in editable_payments:
                pmt.is_deleted = True
                await pmt.save(**sk)
        elif delta > 0.01:
            raw_tenant_id = getattr(invoice, "tenant_id", None)
            safe_tenant_id = (
                raw_tenant_id
                if isinstance(raw_tenant_id, str) and raw_tenant_id
                else (tenant_context.get_tenant_id() or salon_id)
            )
            inst_num = len(existing_payments) + 1
            payment = Payment(
                invoice_id=str(invoice.id),
                salon_id=salon_id,
                tenant_id=safe_tenant_id,
                amount=delta,
                payment_method=normalized_method,
                status="SUCCESSFUL",
                note=f"Installment {inst_num} — additional payment from bill edit (Rs. {delta:.2f})",
                installment_number=inst_num,
                status_after=normalized_status,
                paid_amount_after=target_paid,
                remaining_amount_after=target_remaining,
                payment_date=now_utc(),
            )
            await payment.insert(**sk)
        elif delta < -0.01:
            excess = abs(delta)
            for pmt in reversed(editable_payments):
                if excess <= 0.01:
                    break
                amt = float(pmt.amount or 0.0)
                if amt <= excess + 0.01:
                    excess = round(excess - amt, 2)
                    pmt.is_deleted = True
                    await pmt.save(**sk)
                else:
                    pmt.amount = round(amt - excess, 2)
                    pmt.status_after = normalized_status
                    pmt.paid_amount_after = target_paid
                    pmt.remaining_amount_after = target_remaining
                    await pmt.save(**sk)
                    excess = 0.0

    async def update_invoice_from_appointment(
        self,
        appointment_id: str,
        salon_id: str,
        salon_name: str,
        salon_phone: str,
        salon_address: str,
        customer_id: str,
        customer_name: str,
        customer_phone: str,
        services: List[Dict[str, Any]],
        products: List[Dict[str, Any]],
        payment_status: str,
        payment_method: str,
        total_amount: float,
        paid_amount: float,
        notes: Optional[str] = None,
        tips: Optional[List[Dict[str, Any]]] = None,
        bill_id: Optional[str] = None,
        send_whatsapp: bool = False,
        send_bill_pdf: bool = False,
        session: Any = None,
    ) -> Optional[Invoice]:
        """
        Updates an existing Invoice record when an appointment is edited.
        """
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        invoice = await Invoice.find_one(
            {"appointment_id": appointment_id, "is_deleted": False},
            **sk,
        )
        if not invoice:
            return await self.create_invoice_from_appointment(
                appointment_id=appointment_id,
                salon_id=salon_id,
                salon_name=salon_name,
                salon_phone=salon_phone,
                salon_address=salon_address,
                customer_id=customer_id,
                customer_name=customer_name,
                customer_phone=customer_phone,
                services=services,
                products=products,
                payment_status=payment_status,
                payment_method=payment_method,
                total_amount=total_amount,
                paid_amount=paid_amount,
                notes=notes,
                tips=tips,
                bill_id=bill_id,
                send_whatsapp=send_whatsapp,
                send_bill_pdf=send_bill_pdf,
                deduct_inventory=False,
                session=session,
            )

        invoice_items: List[InvoiceItem] = []
        subtotal = 0.0
        tax_amount = 0.0
        discount_amount = 0.0

        for svc in services:
            applied_price = float(svc.get("price", 0.0))
            discount = float(svc.get("discount", 0.0))
            unit_price = float(svc.get("unit_price") or (applied_price + discount))
            tax_rate = float(svc.get("tax_rate", 0.0))
            line_subtotal = (unit_price * 1) - discount
            line_tax = line_subtotal * (tax_rate / 100.0)
            subtotal += unit_price
            discount_amount += discount
            tax_amount += line_tax
            invoice_items.append(
                InvoiceItem(
                    item_type="SERVICE",
                    item_id=svc.get("service_id", ""),
                    name=svc.get("name", "Service"),
                    quantity=1,
                    unit_price=unit_price,
                    tax_rate=tax_rate,
                    discount=discount,
                    staff_id=svc.get("staff_id"),
                    staff_name=svc.get("staff_name"),
                )
            )

        for prod in products:
            applied_price = float(prod.get("price", 0.0))
            discount = float(prod.get("discount", 0.0))
            unit_price = float(prod.get("unit_price") or (applied_price + discount))
            tax_rate = float(prod.get("tax_rate", 0.0))
            try:
                quantity = int(prod.get("quantity") or 1)
            except (TypeError, ValueError):
                quantity = 1
            if quantity < 1:
                quantity = 1
            line_subtotal = (unit_price * quantity) - discount
            line_tax = line_subtotal * (tax_rate / 100.0)
            subtotal += unit_price * quantity
            discount_amount += discount
            tax_amount += line_tax
            invoice_items.append(
                InvoiceItem(
                    item_type="PRODUCT",
                    item_id=prod.get("product_id", ""),
                    salon_product_id=prod.get("salon_product_id"),
                    brand_id=prod.get("brand_id"),
                    name=prod.get("name", "Product"),
                    quantity=quantity,
                    unit_price=unit_price,
                    tax_rate=tax_rate,
                    discount=discount,
                    staff_id=prod.get("staff_id"),
                    staff_name=prod.get("staff_name"),
                )
            )

        effective_tip_amount = (
            tip_service.compute_tips_total(tips)
            if tips is not None
            else float(getattr(invoice, "tip_amount", 0.0) or 0.0)
        )
        computed_total = (
            float(total_amount)
            if total_amount is not None and float(total_amount) >= 0
            else round((subtotal - discount_amount) + tax_amount + effective_tip_amount, 2)
        )
        if payment_status == "PAID":
            effective_paid = computed_total
            remaining = 0.0
        elif payment_status == "PENDING":
            effective_paid = 0.0
            remaining = computed_total
        else:  # PARTIALLY_PAID
            effective_paid = min(float(paid_amount or 0.0), computed_total)
            remaining = max(0.0, computed_total - effective_paid)

        invoice.items = invoice_items
        invoice.subtotal = round(subtotal, 2)
        invoice.tax_amount = round(tax_amount, 2)
        invoice.discount_amount = round(discount_amount, 2)
        if tips is not None:
            invoice.tip_amount = round(effective_tip_amount, 2)
            invoice.tips = [
                TipLineItem(
                    tip_id=t.get("tip_id"),
                    staff_id=t["staff_id"],
                    staff_name=t.get("staff_name") or "Staff",
                    amount=float(t["amount"]),
                )
                for t in tips
            ]
        invoice.total_amount = round(computed_total, 2)
        invoice.paid_amount = round(effective_paid, 2)
        invoice.remaining_amount = round(remaining, 2)
        invoice.payment_status = payment_status
        invoice.payment_method = payment_method
        if getattr(invoice, "status", None) == "PAID" and invoice.remaining_amount > 0.01:
            invoice.status = "FINALIZED"
        invoice.customer_id = customer_id
        if customer_name:
            invoice.customer_name = customer_name
        if customer_phone:
            invoice.customer_phone = customer_phone
        if notes is not None:
            invoice.notes = notes

        await invoice.save(**sk)

        await self._sync_payments_for_edited_invoice(
            invoice=invoice,
            salon_id=salon_id,
            payment_status=payment_status,
            payment_method=payment_method,
            effective_paid=invoice.paid_amount,
            remaining=invoice.remaining_amount,
            session=session,
        )

        try:
            if tips is not None:
                synced_snapshots = await tip_service.sync_invoice_tips(
                    invoice=invoice,
                    tips_payload=tips,
                    customer_id=customer_id,
                    customer_name=customer_name,
                    customer_phone=customer_phone,
                    appointment_id=appointment_id,
                    bill_id=bill_id,
                    actor_id=tenant_context.get_user_id(),
                    session=session,
                )
                invoice.tips = synced_snapshots
                invoice.tip_amount = tip_service.compute_tips_total(
                    [t.model_dump() for t in synced_snapshots]
                )
                await invoice.save(**sk)
            else:
                await tip_service.reconcile_invoice_tip_collections(
                    invoice=invoice,
                    actor_id=tenant_context.get_user_id(),
                    reason="Invoice updated",
                    session=session,
                )
        except CollectionWasNotInitialized:
            pass

        # Decoupled WhatsApp notification trigger on updated/finalized appointment invoice
        await self._dispatch_billing_whatsapp(
            salon_id=salon_id,
            invoice=invoice,
            customer_id=customer_id,
            customer_name=customer_name,
            customer_phone=customer_phone,
            salon_name=salon_name,
            send_whatsapp=send_whatsapp,
            send_bill_pdf=send_bill_pdf,
        )

        return invoice

