from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Sequence, Tuple
from beanie.exceptions import CollectionWasNotInitialized
from pymongo.errors import DuplicateKeyError
from app.db.connection import optional_mongo_transaction
from app.models.billing import (
    Invoice,
    InvoiceItem,
    Payment,
    PaymentBreakdownItem,
    build_payment_history_note,
    resolve_target_payment_breakdown,
)
from app.models.idempotency import (
    acquire_idempotency_lock,
    complete_idempotency_lock,
    promote_idempotency_lock_on_replay,
    release_idempotency_lock,
)
from app.models.tip import TipLineItem
from app.repositories.billing import InvoiceRepository, PaymentRepository
from app.core.exceptions import (
    IdempotencyConflictException,
    ImmutableResourceException,
    ResourceNotFoundException,
)
from app.core import tenant_context
from app.services.inventory import InventoryService
from app.services.tip import tip_service
from app.utils.timezone import now_ist, now_utc

class BillingService:
    def __init__(self) -> None:
        self.invoice_repo = InvoiceRepository()
        self.payment_repo = PaymentRepository()
        self.inventory_service = InventoryService()

    async def _recalculate_unpaid_payroll_safe(self, invoice: Any) -> None:
        try:
            from app.services.payroll import PayrollService

            await PayrollService().recalculate_unpaid_payroll_for_invoice(invoice)
        except Exception:
            pass

    async def _reconcile_customer_rewards_safe(
        self,
        *,
        customer_id: Optional[str],
        invoice_id: str,
        old_bill_amount: float,
        new_bill_amount: float,
        tenant_id: Optional[str],
        is_cancelled: bool = False,
    ) -> None:
        if not customer_id or not tenant_id or tenant_id == "system":
            return
        try:
            from app.services.reward import RewardService

            await RewardService().reconcile_invoice_edit(
                customer_id=str(customer_id),
                invoice_id=invoice_id,
                old_bill_amount=old_bill_amount,
                new_bill_amount=new_bill_amount,
                tenant_id=str(tenant_id),
                is_cancelled=is_cancelled,
            )
        except Exception:
            pass

    async def _remaining_non_tip_spend(
        self, invoice: Invoice, session: Any = None
    ) -> float:
        """
        Compute the net customer spend (excluding tips) still active on an invoice
        after accounting for any prior payment refunds.
        """
        inv_total = max(float(getattr(invoice, "total_amount", 0.0) or 0.0), 0.0)
        inv_tips = max(float(getattr(invoice, "tip_amount", 0.0) or 0.0), 0.0)
        inv_non_tip = round(max(inv_total - inv_tips, 0.0), 2)
        if inv_non_tip <= 0.005 or inv_total <= 0.005 or not getattr(invoice, "id", None):
            return inv_non_tip
        try:
            sk: Dict[str, Any] = {"session": session} if session is not None else {}
            pmts = await Payment.find(
                {"invoice_id": str(invoice.id), "is_deleted": False},
                **sk,
            ).to_list()
            total_refunded = round(
                sum(max(float(getattr(p, "refunded_amount", 0.0) or 0.0), 0.0) for p in pmts),
                2,
            )
            refund_ratio = min(max(total_refunded / inv_total, 0.0), 1.0)
            return round(max(inv_non_tip * (1.0 - refund_ratio), 0.0), 2)
        except Exception:
            return inv_non_tip

    async def _generate_invoice_number(self, salon_id: str, session: Any = None) -> str:
        """Generates a unique invoice number per salon: INV-{SALON_SHORT}-{SEQ:04d}."""
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        count = await Invoice.find(
            {"salon_id": salon_id, "is_deleted": False},
            **sk,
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
        payments: Optional[List[Dict[str, Any]]] = None,
        idempotency_key: Optional[str] = None,
        bill_id: Optional[str] = None,
        send_whatsapp: bool = False,
        send_bill_pdf: bool = False,
        deduct_inventory: bool = True,
        tenant_id: Optional[str] = None,
        session: Any = None,
        deferred_alerts: Optional[List[Dict[str, Any]]] = None,
        defer_whatsapp: bool = False,
    ) -> Invoice:
        """
        Auto-creates a finalized invoice from an appointment submission.
        Snapshots all appointment data permanently — no manual entry needed.
        """
        if appointment_id:
            inv_sk = {"session": session} if session is not None else {}
            existing = await Invoice.find_one(
                {"appointment_id": appointment_id, "status": {"$ne": "VOIDED"}, "is_deleted": False},
                **inv_sk,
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
                    payments=payments,
                    idempotency_key=idempotency_key,
                    bill_id=bill_id,
                    send_whatsapp=send_whatsapp,
                    send_bill_pdf=send_bill_pdf,
                    deduct_inventory=deduct_inventory,
                    finalize_if_draft=True,
                    tenant_id=tenant_id,
                    session=session,
                    deferred_alerts=deferred_alerts,
                    defer_whatsapp=defer_whatsapp,
                )

        invoice_number = await self._generate_invoice_number(salon_id, session=session)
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
        inclusive_pos_total = round(max(subtotal - discount_amount, 0.0) + tip_amount, 2)
        effective_total = float(total_amount) if total_amount is not None else computed_total
        # POS prices are tax-inclusive when caller supplies total == (subtotal - discount + tip).
        # Zero additive tax fields so subtotal - discount + tax + tip == total_amount cleanly.
        if (
            tax_amount > 0
            and total_amount is not None
            and abs(effective_total - inclusive_pos_total) <= 0.01
            and abs(computed_total - inclusive_pos_total) > 0.01
        ):
            tax_amount = 0.0
            for itm in invoice_items:
                itm.tax_rate = 0.0
        effective_paid = float(paid_amount) if paid_amount is not None else effective_total
        remaining = max(0.0, effective_total - effective_paid)

        resolved_method, target_breakdown = resolve_target_payment_breakdown(
            payment_method, effective_paid, payments
        )

        ctx_tenant = tenant_context.get_tenant_id()
        resolved_tenant_id = (
            tenant_id
            if isinstance(tenant_id, str) and tenant_id and tenant_id != "system"
            else (
                ctx_tenant
                if isinstance(ctx_tenant, str) and ctx_tenant and ctx_tenant != "system"
                else salon_id
            )
        )

        invoice = Invoice(
            tenant_id=resolved_tenant_id,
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
            payment_method=resolved_method or payment_method,
            payment_breakdown=target_breakdown,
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

        created_payments: List[Payment] = []
        deducted_items_completed: List[tuple[str, Optional[str], int]] = []
        try:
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

            # Record initial paid amount in the payment ledger (partial or full, single or split).
            if effective_paid > 0:
                paid_total = round(effective_paid, 2)
                entries = target_breakdown or [
                    PaymentBreakdownItem(
                        method=(resolved_method or payment_method or "CASH").strip().upper() or "CASH",
                        amount=paid_total,
                    )
                ]
                ref_by_method: Dict[str, Optional[str]] = {}
                for p_in in (payments or []):
                    if isinstance(p_in, dict):
                        pm = (p_in.get("method") or "").strip().upper()
                        if pm and p_in.get("transaction_reference") and pm not in ref_by_method:
                            ref_by_method[pm] = p_in.get("transaction_reference")

                running_paid = 0.0
                total_parts = len(entries)
                for idx, entry in enumerate(entries, start=1):
                    is_last = idx == total_parts
                    running_paid = round(running_paid + entry.amount, 2)
                    if is_last:
                        running_paid = paid_total
                    rem_after = round(max(float(effective_total) - running_paid, 0.0), 2)
                    step_status_after = (
                        payment_status
                        if is_last
                        else ("PARTIALLY_PAID" if rem_after > 0.01 else payment_status)
                    )
                    if total_parts == 1:
                        note = build_payment_history_note(
                            status_before="PENDING",
                            status_after=payment_status,
                            installment_number=idx,
                            amount=entry.amount,
                            remaining_after=round(remaining, 2),
                        )
                    else:
                        suffix = (
                            "; payment complete"
                            if is_last and step_status_after == "PAID"
                            else (f"; remaining Rs. {rem_after:.2f}" if is_last and rem_after > 0.01 else "")
                        )
                        note = f"Split payment ({idx}/{total_parts}) — {entry.method} Rs. {entry.amount:.2f}{suffix}"
                    payment = Payment(
                        invoice_id=str(invoice.id),
                        salon_id=salon_id,
                        tenant_id=invoice.tenant_id or resolved_tenant_id,
                        amount=round(entry.amount, 2),
                        payment_method=entry.method,
                        status="SUCCESSFUL",
                        transaction_reference=ref_by_method.get(entry.method),
                        note=note,
                        installment_number=idx,
                        status_after=step_status_after,
                        paid_amount_after=running_paid,
                        remaining_amount_after=rem_after,
                        idempotency_key=f"{idempotency_key}:{idx}" if idempotency_key else None,
                        payment_date=now_utc(),
                    )
                    await payment.insert(**sk)
                    created_payments.append(payment)

            if deduct_inventory:
                for item in invoice.items:
                    if item.item_type != "PRODUCT":
                        continue
                    try:
                        deduct_kwargs: Dict[str, Any] = {
                            "salon_id": salon_id,
                            "product_id": item.item_id,
                            "brand_id": item.brand_id,
                            "quantity": item.quantity,
                            "reference_id": str(invoice.id),
                            "session": session,
                        }
                        if deferred_alerts is not None:
                            deduct_kwargs["deferred_alerts"] = deferred_alerts
                        await self.inventory_service.deduct_sold_product(**deduct_kwargs)
                        deducted_items_completed.append((item.item_id, item.brand_id, item.quantity))
                    except ResourceNotFoundException:
                        continue
        except Exception:
            if session is None:
                await self._compensate_failed_invoice_writes(
                    invoice=invoice,
                    salon_id=salon_id,
                    deducted_items=deducted_items_completed,
                    created_payments=created_payments,
                )
            raise

        # Never dispatch external WhatsApp while a MongoDB transaction session is open.
        if session is None and not defer_whatsapp:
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

        if session is None:
            await self._recalculate_unpaid_payroll_safe(invoice)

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
        
        # Generate timestamped unique invoice number anchored to IST
        timestamp = now_ist().strftime("%y%m%d%H%M%S")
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

        appt_was_cancelled = False
        if invoice.appointment_id:
            try:
                from app.models.appointment import Appointment
                from app.models.bill import Bill
                from beanie import PydanticObjectId
                appt = await Appointment.find_one(
                    {"_id": PydanticObjectId(invoice.appointment_id), "is_deleted": False}
                )
                if appt:
                    appt_was_cancelled = (appt.status or "").upper() == "CANCELLED"
                    if not appt_was_cancelled:
                        appt.add_status("CANCELLED", changed_by=actor_id or tenant_context.get_user_id(), reason=reason)
                        await appt.save()
                bill = await Bill.find_one(
                    {"appointment_id": invoice.appointment_id, "is_deleted": False}
                )
                if bill:
                    bill.payment_status = "VOIDED"
                    if reason:
                        bill.notes = f"{bill.notes} | Cancelled: {reason}".strip(" |") if bill.notes else f"Cancelled: {reason}"
                    await bill.save()
            except Exception:
                pass

        if not appt_was_cancelled:
            for item in (invoice.items or []):
                if getattr(item, "item_type", "") != "PRODUCT" or not getattr(item, "item_id", None):
                    continue
                qty = max(int(getattr(item, "quantity", 1) or 1), 1)
                try:
                    await self.inventory_service.restore_sold_product(
                        salon_id=invoice.salon_id,
                        product_id=item.item_id,
                        brand_id=getattr(item, "brand_id", None),
                        quantity=qty,
                        reference_id=str(invoice.id),
                        notes=f"Stock restored from cancelled invoice {invoice.id}",
                    )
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

        old_spend = await self._remaining_non_tip_spend(invoice)
        await self._reconcile_customer_rewards_safe(
            customer_id=invoice.customer_id,
            invoice_id=str(invoice.id),
            old_bill_amount=old_spend,
            new_bill_amount=0.0,
            tenant_id=getattr(invoice, "tenant_id", None) or invoice.salon_id,
            is_cancelled=True,
        )
        await self._recalculate_unpaid_payroll_safe(invoice)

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

        was_draft_or_voided = (invoice.status or "").upper() in {"DRAFT", "VOIDED"}
        invoice.is_deleted = True
        invoice.deleted_at = now_utc()
        invoice.status = "VOIDED"
        await invoice.save()

        try:
            pmts = await Payment.find({"invoice_id": str(invoice.id), "is_deleted": False}).to_list()
            for pmt in pmts:
                pmt.is_deleted = True
                await pmt.save()
        except Exception:
            pass

        if invoice.appointment_id:
            try:
                from app.models.appointment import Appointment
                from app.models.bill import Bill
                from beanie import PydanticObjectId

                bill = await Bill.find_one({"appointment_id": invoice.appointment_id, "is_deleted": False})
                if bill:
                    bill.is_deleted = True
                    bill.deleted_at = now_utc()
                    await bill.save()

                other_active = await Invoice.find_one(
                    {
                        "appointment_id": invoice.appointment_id,
                        "is_deleted": False,
                        "status": {"$ne": "VOIDED"},
                    }
                )
                if not other_active:
                    appt = await Appointment.find_one(
                        {"_id": PydanticObjectId(invoice.appointment_id), "is_deleted": False}
                    )
                    if appt:
                        if not was_draft_or_voided and (appt.status or "").upper() != "CANCELLED":
                            for item in (invoice.items or []):
                                if getattr(item, "item_type", "") != "PRODUCT" or not getattr(item, "item_id", None):
                                    continue
                                qty = max(int(getattr(item, "quantity", 1) or 1), 1)
                                try:
                                    await self.inventory_service.restore_sold_product(
                                        salon_id=invoice.salon_id,
                                        product_id=item.item_id,
                                        brand_id=getattr(item, "brand_id", None),
                                        quantity=qty,
                                        reference_id=str(invoice.id),
                                        notes=f"Stock restored from deleted invoice {invoice.id}",
                                    )
                                except Exception:
                                    pass
                        appt.add_status("CANCELLED", changed_by=actor_id or tenant_context.get_user_id(), reason="Invoice deleted")
                        appt.is_deleted = True
                        appt.deleted_at = now_utc()
                        await appt.save()
            except Exception:
                pass

        if not was_draft_or_voided:
            old_spend = await self._remaining_non_tip_spend(invoice)
            await self._reconcile_customer_rewards_safe(
                customer_id=invoice.customer_id,
                invoice_id=str(invoice.id),
                old_bill_amount=old_spend,
                new_bill_amount=0.0,
                tenant_id=getattr(invoice, "tenant_id", None) or invoice.salon_id,
                is_cancelled=True,
            )
            await self._recalculate_unpaid_payroll_safe(invoice)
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
        await self._recalculate_unpaid_payroll_safe(invoice)

        return invoice

    async def ensure_legacy_payment_ledger_backfill(
        self,
        *,
        invoice: Invoice,
        prior_paid: float,
        fallback_breakdown: Optional[Sequence[Any]] = None,
        fallback_method: Optional[str] = None,
        session: Any = None,
    ) -> List[Payment]:
        """
        Reconcile previously collected amounts that exist on historical invoices/appointments
        but lack corresponding rows in the `payments` collection before adding new installments.

        Preserves original payment methods and never duplicates amounts already backed by active
        `Payment` records.
        """
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        inv_id = str(invoice.id)
        existing_payments = await Payment.find(
            {"invoice_id": inv_id, "is_deleted": False},
            **sk,
        ).sort("+payment_date", "+_id").to_list()

        prior_paid_clean = round(max(float(prior_paid or 0.0), 0.0), 2)
        if prior_paid_clean <= 0.01:
            return existing_payments

        from app.services.payment_summary import is_payment_excluded, payment_net_amount

        recorded_net = round(sum(payment_net_amount(p) for p in existing_payments), 2)
        missing_prior = round(prior_paid_clean - recorded_net, 2)
        if missing_prior <= 0.01:
            return existing_payments

        recorded_by_method: Dict[str, float] = {}
        for p in existing_payments:
            if is_payment_excluded(getattr(p, "status", None)):
                continue
            net = payment_net_amount(p)
            if net > 0:
                m = (getattr(p, "payment_method", None) or "OTHER").strip().upper()
                recorded_by_method[m] = round(recorded_by_method.get(m, 0.0) + net, 2)

        def _extract_concrete_entries(seq: Optional[Sequence[Any]], attr_method: str) -> List[Tuple[str, float]]:
            out: List[Tuple[str, float]] = []
            for item in (seq or []):
                raw_m = item.get(attr_method) if isinstance(item, dict) else getattr(item, attr_method, None)
                if raw_m is None and attr_method != "method":
                    raw_m = item.get("method") if isinstance(item, dict) else getattr(item, "method", None)
                raw_a = item.get("amount") if isinstance(item, dict) else getattr(item, "amount", 0.0)
                m = str(raw_m or "").strip().upper()
                a = round(float(raw_a or 0.0), 2)
                if m and m != "SPLIT" and a > 0.01:
                    out.append((m, a))
            return out

        backfill_entries: List[Tuple[str, float]] = []
        bd_candidates = _extract_concrete_entries(
            fallback_breakdown or getattr(invoice, "payment_breakdown", None), "method"
        )
        if bd_candidates:
            remaining_candidates: List[Tuple[str, float]] = []
            temp_recorded = dict(recorded_by_method)
            for m, amt in bd_candidates:
                already_m = temp_recorded.get(m, 0.0)
                if already_m > 0:
                    used = min(already_m, amt)
                    temp_recorded[m] = round(already_m - used, 2)
                    amt = round(amt - used, 2)
                if amt > 0.01:
                    remaining_candidates.append((m, amt))
            if abs(round(sum(a for _, a in remaining_candidates), 2) - missing_prior) <= 0.02:
                backfill_entries = remaining_candidates

        if not backfill_entries:
            hist_candidates = _extract_concrete_entries(
                getattr(invoice, "payment_history", None), "payment_method"
            )
            if hist_candidates and abs(round(sum(a for _, a in hist_candidates), 2) - missing_prior) <= 0.02 and recorded_net <= 0.01:
                backfill_entries = hist_candidates

        if not backfill_entries:
            raw_fb = (fallback_method or getattr(invoice, "payment_method", None) or "").strip().upper()
            concrete_method = raw_fb if raw_fb and raw_fb != "SPLIT" else "OTHER"
            backfill_entries = [(concrete_method, missing_prior)]

        backfill_date = getattr(invoice, "finalized_at", None) or getattr(invoice, "created_at", None) or now_utc()
        running_paid = recorded_net
        existing_count = len(existing_payments)
        total_amount = float(getattr(invoice, "total_amount", 0.0) or 0.0)

        for idx, (entry_method, entry_amt) in enumerate(backfill_entries, start=1):
            running_paid = round(running_paid + entry_amt, 2)
            rem_after = round(max(total_amount - running_paid, 0.0), 2)
            step_status = "PAID" if rem_after <= 0.01 else "PARTIALLY_PAID"
            idem_key = f"legacy-backfill:{inv_id}:{existing_count + idx}:{entry_method}"
            pmt = Payment(
                invoice_id=inv_id,
                salon_id=invoice.salon_id,
                tenant_id=getattr(invoice, "tenant_id", None) or tenant_context.get_tenant_id() or invoice.salon_id,
                amount=round(entry_amt, 2),
                payment_method=entry_method,
                status="SUCCESSFUL",
                note=f"Legacy prior payment ({entry_method} Rs. {entry_amt:.2f})",
                installment_number=existing_count + idx,
                status_after=step_status,
                paid_amount_after=running_paid,
                remaining_amount_after=rem_after,
                idempotency_key=idem_key,
                payment_date=backfill_date,
            )
            try:
                await pmt.insert(**sk)
            except DuplicateKeyError:
                pass

        return await Payment.find(
            {"invoice_id": inv_id, "is_deleted": False},
            **sk,
        ).sort("+payment_date", "+_id").to_list()

    async def _find_payments_by_idempotency_key(
        self, invoice_id: str, idempotency_key: str, session: Any = None
    ) -> List[Payment]:
        import re

        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        return await Payment.find(
            {
                "invoice_id": invoice_id,
                "is_deleted": False,
                "$or": [
                    {"idempotency_key": idempotency_key},
                    {"idempotency_key": {"$regex": f"^{re.escape(idempotency_key)}:\\d+$"}},
                ],
            },
            **sk,
        ).sort("+installment_number", "+payment_date", "+_id").to_list()

    async def record_payment(
        self,
        invoice_id: str,
        amount: Optional[float] = None,
        payment_method: Optional[str] = None,  # CASH, CARD, UPI, LOYALTY, SPLIT
        transaction_reference: Optional[str] = None,
        payments: Optional[List[Dict[str, Any]]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Payment:
        """
        Records a single or split transaction payment against a finalized invoice.
        Returns the primary/first Payment transaction deterministically for compatibility.
        """
        created_payments, _invoice, _was_replayed = await self.record_payment_detailed(
            invoice_id=invoice_id,
            amount=amount,
            payment_method=payment_method,
            transaction_reference=transaction_reference,
            payments=payments,
            idempotency_key=idempotency_key,
        )
        return created_payments[0]

    async def record_payment_detailed(
        self,
        invoice_id: str,
        amount: Optional[float] = None,
        payment_method: Optional[str] = None,  # CASH, CARD, UPI, LOYALTY, SPLIT
        transaction_reference: Optional[str] = None,
        payments: Optional[List[Dict[str, Any]]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[List[Payment], Invoice, bool]:
        """
        Records a single or split transaction payment against a finalized invoice atomically.

        Returns `(payments_created_or_replayed, updated_invoice, was_idempotent_replay)`.
        """
        idem_lock = None
        if idempotency_key:
            existing_pmts = await self._find_payments_by_idempotency_key(invoice_id, idempotency_key)
            if existing_pmts:
                await promote_idempotency_lock_on_replay(
                    f"invoice_payment:{invoice_id}:{idempotency_key}",
                    resource_id=str(invoice_id),
                    result_ids=[str(p.id) for p in existing_pmts],
                )
                existing_inv = await self.invoice_repo.get(invoice_id)
                return existing_pmts, existing_inv, True

            async def _recover_payment_lock() -> Optional[Tuple[Optional[str], List[str]]]:
                found_pmts = await self._find_payments_by_idempotency_key(invoice_id, idempotency_key)
                if found_pmts:
                    return invoice_id, [str(p.id) for p in found_pmts]
                return None

            idem_lock, existing_lock = await acquire_idempotency_lock(
                scope_key=f"invoice_payment:{invoice_id}:{idempotency_key}",
                operation="record_payment",
                tenant_id=tenant_context.get_tenant_id(),
                recover_committed=_recover_payment_lock,
            )
            if existing_lock is not None:
                if existing_lock.status != "COMPLETED":
                    raise IdempotencyConflictException()
                replayed = await self._find_payments_by_idempotency_key(invoice_id, idempotency_key)
                if not replayed and existing_lock.result_ids:
                    from beanie import PydanticObjectId

                    oids = []
                    for pid in existing_lock.result_ids:
                        try:
                            oids.append(PydanticObjectId(pid))
                        except Exception:
                            pass
                    if oids:
                        replayed = await Payment.find(
                            {"_id": {"$in": oids}, "is_deleted": False}
                        ).sort("+installment_number", "+payment_date", "+_id").to_list()
                if not replayed:
                    raise IdempotencyConflictException(
                        "Previous payment completed its lock without recoverable ledger rows; refusing duplicate payment."
                    )
                existing_inv = await self.invoice_repo.get(invoice_id)
                return replayed, existing_inv, True

        try:
            async with optional_mongo_transaction() as session:
                sk: Dict[str, Any] = {"session": session} if session is not None else {}
                invoice = await self.invoice_repo.get(invoice_id, session=session)

                # Enforce billing status checks
                if invoice.status == "DRAFT":
                    raise ImmutableResourceException("Cannot record payment on a DRAFT invoice. Finalize it first.")
                if invoice.status in ["VOIDED", "PAID"]:
                    raise ImmutableResourceException(f"Cannot apply payment to an invoice that is already {invoice.status}.")

                split_entries: List[Dict[str, Any]] = []
                if payments:
                    for item in payments:
                        m = (item.get("method") if isinstance(item, dict) else getattr(item, "method", None) or "").strip().upper()
                        a = round(float(item.get("amount") if isinstance(item, dict) else getattr(item, "amount", 0.0) or 0.0), 2)
                        ref = item.get("transaction_reference") if isinstance(item, dict) else getattr(item, "transaction_reference", None)
                        if m and a > 0:
                            split_entries.append({"method": m, "amount": a, "transaction_reference": ref or transaction_reference})
                if split_entries:
                    total_to_record = round(sum(e["amount"] for e in split_entries), 2)
                else:
                    total_to_record = round(float(amount or 0.0), 2)
                    normalized_method = (payment_method or "CASH").strip().upper() or "CASH"
                    if total_to_record > 0:
                        split_entries = [
                            {"method": normalized_method, "amount": total_to_record, "transaction_reference": transaction_reference}
                        ]

                if total_to_record <= 0:
                    raise ImmutableResourceException("Payment amount must be greater than 0.")

                prior_paid = round(float(invoice.paid_amount or 0.0), 2)
                remaining_balance = round(float(invoice.total_amount or 0.0) - prior_paid, 2)
                if total_to_record > remaining_balance + 0.01:  # Allow minimal float rounding delta
                    raise ImmutableResourceException(
                        f"Payment amount {total_to_record:.2f} exceeds outstanding balance {remaining_balance:.2f}."
                    )

                # Backfill any historical partial payments missing from the Payment ledger before appending new legs.
                prior_payments = await self.ensure_legacy_payment_ledger_backfill(
                    invoice=invoice,
                    prior_paid=prior_paid,
                    session=session,
                )
                existing_count = len(prior_payments)
                new_paid = round(prior_paid + total_to_record, 2)
                new_remaining = round(max(float(invoice.total_amount or 0.0) - new_paid, 0.0), 2)
                new_payment_status = "PAID" if new_remaining <= 0.01 else "PARTIALLY_PAID"

                running_paid = prior_paid
                created_payments: List[Payment] = []
                for idx, entry in enumerate(split_entries, start=1):
                    is_last = idx == len(split_entries)
                    running_paid = round(running_paid + entry["amount"], 2)
                    if is_last:
                        running_paid = new_paid
                    rem_after = round(max(float(invoice.total_amount or 0.0) - running_paid, 0.0), 2)
                    step_status_after = "PAID" if rem_after <= 0.01 else "PARTIALLY_PAID"
                    payment_data: Dict[str, Any] = {
                        "invoice_id": invoice_id,
                        "salon_id": invoice.salon_id,
                        "amount": round(float(entry["amount"]), 2),
                        "payment_method": entry["method"],
                        "status": "SUCCESSFUL",
                        "transaction_reference": entry.get("transaction_reference"),
                        "installment_number": existing_count + idx,
                        "status_after": step_status_after,
                        "paid_amount_after": running_paid,
                        "remaining_amount_after": rem_after,
                        "idempotency_key": (
                            f"{idempotency_key}:{idx}" if idempotency_key and len(split_entries) > 1 else idempotency_key
                        ),
                        "payment_date": now_utc(),
                    }
                    if getattr(invoice, "tenant_id", None):
                        payment_data["tenant_id"] = invoice.tenant_id
                    created_payments.append(await self.payment_repo.create(payment_data, session=session))

                from app.services.payment_summary import resolve_payment_breakdown

                all_inv_payments = await Payment.find(
                    {"invoice_id": invoice_id, "is_deleted": False},
                    **sk,
                ).to_list()
                resolved_info = resolve_payment_breakdown(
                    all_inv_payments,
                    fallback_method=invoice.payment_method,
                    fallback_paid=new_paid,
                    payment_status=new_payment_status,
                )
                resolved_methods = resolved_info["payment_methods"]
                if len(resolved_methods) > 1:
                    effective_inv_method = "SPLIT"
                elif resolved_methods:
                    effective_inv_method = resolved_methods[0]
                else:
                    effective_inv_method = split_entries[-1]["method"]
                new_breakdown_models = [
                    PaymentBreakdownItem(method=b["method"], amount=b["amount"])
                    for b in resolved_info["payment_breakdown"]
                ]

                # Update invoice balance & method metadata
                invoice.paid_amount = new_paid
                invoice.remaining_amount = new_remaining
                invoice.payment_status = new_payment_status
                invoice.payment_method = effective_inv_method
                invoice.payment_breakdown = new_breakdown_models
                if invoice.paid_amount >= invoice.total_amount - 0.01:
                    invoice.status = "PAID"
                await invoice.save(**sk)

                if invoice.appointment_id:
                    from app.models.appointment import Appointment
                    from app.models.bill import Bill
                    from beanie import PydanticObjectId

                    try:
                        appt = await Appointment.find_one(
                            {"_id": PydanticObjectId(invoice.appointment_id), "is_deleted": False},
                            **sk,
                        )
                        if appt:
                            appt.paid_amount = new_paid
                            appt.payment_status = new_payment_status
                            appt.payment_type = effective_inv_method
                            appt.payment_breakdown = new_breakdown_models
                            await appt.save(**sk)
                    except CollectionWasNotInitialized:
                        pass

                    try:
                        bill = await Bill.find_one(
                            {"appointment_id": invoice.appointment_id, "is_deleted": False},
                            **sk,
                        )
                        if bill:
                            bill.paid_amount = new_paid
                            bill.remaining_amount = new_remaining
                            bill.payment_status = new_payment_status
                            bill.payment_method = effective_inv_method
                            bill.payment_breakdown = new_breakdown_models
                            await bill.save(**sk)
                    except CollectionWasNotInitialized:
                        pass

                try:
                    method_summary = ", ".join(f"{e['method']} Rs. {e['amount']:.2f}" for e in split_entries)
                    await tip_service.reconcile_invoice_tip_collections(
                        invoice=invoice,
                        actor_id=tenant_context.get_user_id(),
                        reason=f"Payment of Rs. {total_to_record:.2f} recorded via {method_summary}",
                        session=session,
                    )
                except CollectionWasNotInitialized:
                    pass

                # Persist COMPLETED status & fencing check inside the financial transaction where supported.
                await complete_idempotency_lock(
                    idem_lock,
                    resource_id=str(invoice.id),
                    result_ids=[str(p.id) for p in created_payments],
                    session=session,
                )
            # Recalculate unpaid payroll only AFTER payment transaction commits cleanly
            # (never alters PAID payroll snapshots).
            await self._recalculate_unpaid_payroll_safe(invoice)
            return created_payments, invoice, False
        except Exception:
            await release_idempotency_lock(idem_lock)
            raise

    async def record_refund(
        self,
        payment_id: str,
        amount: float,
        reason: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Payment:
        """
        Processes a full or partial refund for a recorded payment atomically.
        Updates billing states, outstanding balances, and surviving payment method metadata.
        """
        idem_lock = None
        if idempotency_key:
            pre_pmt = await self.payment_repo.get(payment_id)

            async def _recover_refund() -> Optional[tuple[Optional[str], List[str]]]:
                return None

            idem_lock, existing_lock = await acquire_idempotency_lock(
                scope_key=f"refund:{payment_id}:{idempotency_key}",
                operation="record_refund",
                salon_id=getattr(pre_pmt, "salon_id", None) or tenant_context.get_tenant_id(),
                tenant_id=getattr(pre_pmt, "tenant_id", None) or tenant_context.get_tenant_id(),
                recover_committed=_recover_refund,
            )
            if existing_lock is not None:
                if existing_lock.status != "COMPLETED":
                    raise IdempotencyConflictException()
                return await self.payment_repo.get(payment_id)

        try:
            async with optional_mongo_transaction() as session:
                sk: Dict[str, Any] = {"session": session} if session is not None else {}
                payment = await self.payment_repo.get(payment_id, session=session)
                if payment.status != "SUCCESSFUL":
                    raise ImmutableResourceException("Can only refund successful payments.")

                max_refundable = round(float(payment.amount or 0.0) - float(payment.refunded_amount or 0.0), 2)
                if amount > max_refundable + 0.005:
                    raise ImmutableResourceException(f"Cannot refund ${amount}. Maximum refundable remaining is ${max_refundable:.2f}")
                refund_amt = round(min(float(amount), max_refundable), 2)

                invoice = await self.invoice_repo.get(payment.invoice_id, session=session)

                # Update payment refund statistics (historical payment records remain preserved)
                payment.refunded_amount = round(float(payment.refunded_amount or 0.0) + refund_amt, 2)
                payment.refund_reason = reason
                if payment.refunded_amount >= payment.amount - 0.01:
                    payment.status = "REFUNDED"
                await payment.save(**sk)

                # Update invoice statistics
                invoice.paid_amount = round(max(float(invoice.paid_amount or 0.0) - refund_amt, 0.0), 2)
                invoice.remaining_amount = round(max(float(invoice.total_amount or 0.0) - invoice.paid_amount, 0.0), 2)
                if invoice.paid_amount <= 0.01:
                    invoice.payment_status = "PENDING"
                elif invoice.paid_amount < invoice.total_amount - 0.01:
                    invoice.payment_status = "PARTIALLY_PAID"
                if invoice.status == "PAID" and invoice.paid_amount < invoice.total_amount:
                    invoice.status = "FINALIZED"

                from app.services.payment_summary import resolve_payment_breakdown

                all_inv_payments = await Payment.find(
                    {"invoice_id": str(invoice.id), "is_deleted": False},
                    **sk,
                ).to_list()
                inv_total_amt = max(float(invoice.total_amount or 0.0), 0.0)
                inv_tip_amt = max(float(getattr(invoice, "tip_amount", 0.0) or 0.0), 0.0)
                inv_non_tip_amt = round(max(inv_total_amt - inv_tip_amt, 0.0), 2)
                total_refunded_now = round(
                    sum(max(float(getattr(p, "refunded_amount", 0.0) or 0.0), 0.0) for p in all_inv_payments),
                    2,
                )
                inv_refund_ratio = min(max(total_refunded_now / inv_total_amt, 0.0), 1.0) if inv_total_amt > 0 else 0.0
                remaining_non_tip_spend = round(max(inv_non_tip_amt * (1.0 - inv_refund_ratio), 0.0), 2)
                resolved_info = resolve_payment_breakdown(
                    all_inv_payments,
                    fallback_method=invoice.payment_method,
                    fallback_paid=float(invoice.paid_amount or 0.0),
                    payment_status=invoice.payment_status,
                )
                new_breakdown_models = [
                    PaymentBreakdownItem(method=b["method"], amount=b["amount"])
                    for b in resolved_info["payment_breakdown"]
                ]
                remaining_methods = [
                    str(b.method).strip().upper()
                    for b in new_breakdown_models
                    if float(b.amount or 0.0) > 0.01
                ]
                if len(remaining_methods) > 1:
                    normalized_method = "SPLIT"
                elif len(remaining_methods) == 1:
                    normalized_method = remaining_methods[0]
                else:
                    normalized_method = invoice.payment_method

                invoice.payment_method = normalized_method
                invoice.payment_breakdown = new_breakdown_models
                await invoice.save(**sk)

                if invoice.appointment_id:
                    from app.models.appointment import Appointment
                    from app.models.bill import Bill
                    from beanie import PydanticObjectId

                    try:
                        appt = await Appointment.find_one(
                            {"_id": PydanticObjectId(invoice.appointment_id), "is_deleted": False},
                            **sk,
                        )
                        if appt:
                            appt.paid_amount = invoice.paid_amount
                            appt.payment_status = invoice.payment_status
                            appt.payment_type = normalized_method
                            appt.payment_breakdown = new_breakdown_models
                            await appt.save(**sk)
                    except CollectionWasNotInitialized:
                        pass

                    try:
                        bill = await Bill.find_one(
                            {"appointment_id": invoice.appointment_id, "is_deleted": False},
                            **sk,
                        )
                        if bill:
                            bill.paid_amount = invoice.paid_amount
                            bill.remaining_amount = invoice.remaining_amount
                            bill.payment_status = invoice.payment_status
                            bill.payment_method = normalized_method
                            bill.payment_breakdown = new_breakdown_models
                            await bill.save(**sk)
                    except CollectionWasNotInitialized:
                        pass

                try:
                    await tip_service.reconcile_invoice_tip_collections(
                        invoice=invoice,
                        actor_id=tenant_context.get_user_id(),
                        reason=reason or f"Refund of Rs. {float(amount):.2f} processed",
                        is_refund=True,
                        session=session,
                    )
                except CollectionWasNotInitialized:
                    pass

                await complete_idempotency_lock(
                    idem_lock,
                    resource_id=str(payment.id),
                    result_ids=[str(payment.id)],
                    session=session,
                )

            if getattr(invoice, "customer_id", None) and inv_non_tip_amt > 0.005:
                try:
                    from app.services.reward import RewardService

                    eff_tenant = str(getattr(invoice, "tenant_id", None) or getattr(invoice, "salon_id", None) or "").strip()
                    if eff_tenant and eff_tenant != "system":
                        await RewardService().reconcile_invoice_refund(
                            customer_id=str(invoice.customer_id),
                            invoice_id=str(invoice.id),
                            total_invoice_non_tip=inv_non_tip_amt,
                            new_remaining_spend=remaining_non_tip_spend,
                            tenant_id=eff_tenant,
                        )
                except Exception:
                    pass

            await self._recalculate_unpaid_payroll_safe(invoice)
            return payment
        except Exception:
            await release_idempotency_lock(idem_lock)
            raise

    async def _compensate_failed_invoice_writes(
        self,
        *,
        invoice: Invoice,
        salon_id: str,
        deducted_items: List[tuple[str, Optional[str], int]],
        created_payments: Optional[List[Payment]] = None,
        prev_invoice_state: Optional[Dict[str, Any]] = None,
        pre_payment_ids: Optional[set[str]] = None,
    ) -> None:
        """
        Best-effort compensating rollback for standalone MongoDB failures.

        Reverses only inventory items deducted by this failed attempt, removes/fails
        only newly inserted Payment rows, and restores any pre-existing DRAFT invoice
        instead of soft-deleting historical records.
        """
        for prod_id, brand_id, qty in deducted_items:
            try:
                await self.inventory_service.restore_sold_product(
                    salon_id=salon_id,
                    product_id=prod_id,
                    brand_id=brand_id,
                    quantity=qty,
                    reference_id=str(invoice.id),
                    notes="Rollback of failed billing attempt",
                )
            except Exception:
                pass

        if created_payments is not None:
            for pmt in created_payments:
                try:
                    pmt.status = "FAILED"
                    pmt.is_deleted = True
                    await pmt.save()
                except Exception:
                    pass
        else:
            keep_ids = pre_payment_ids or set()
            try:
                all_pmts = await Payment.find(
                    {"invoice_id": str(invoice.id), "is_deleted": False}
                ).to_list()
                for pmt in all_pmts:
                    if str(pmt.id) not in keep_ids:
                        pmt.status = "FAILED"
                        pmt.is_deleted = True
                        await pmt.save()
            except Exception:
                pass

        if prev_invoice_state is not None:
            try:
                for field, value in prev_invoice_state.items():
                    setattr(invoice, field, value)
                await invoice.save()
            except Exception:
                pass
        else:
            try:
                invoice.status = "VOIDED"
                invoice.is_deleted = True
                await invoice.save()
            except Exception:
                pass

    async def rollback_failed_frontdesk_invoice(
        self,
        *,
        invoice: Invoice,
        salon_id: str,
        reverse_inventory: bool,
        prev_invoice_state: Optional[Dict[str, Any]] = None,
        pre_payment_ids: Optional[set[str]] = None,
    ) -> None:
        """Compensating rollback when billing fails after invoice creation/finalization in standalone mode."""
        deducted_items: List[tuple[str, Optional[str], int]] = []
        if reverse_inventory:
            deducted_items = [
                (item.item_id, item.brand_id, max(int(getattr(item, "quantity", 1) or 1), 1))
                for item in (getattr(invoice, "items", None) or [])
                if getattr(item, "item_type", None) == "PRODUCT"
            ]
        await self._compensate_failed_invoice_writes(
            invoice=invoice,
            salon_id=salon_id,
            deducted_items=deducted_items,
            created_payments=None,
            prev_invoice_state=prev_invoice_state,
            pre_payment_ids=pre_payment_ids,
        )

    async def _sync_payments_for_edited_invoice(
        self,
        *,
        invoice: Invoice,
        salon_id: str,
        payment_status: str,
        payment_method: str,
        effective_paid: float,
        remaining: float,
        target_breakdown: Optional[List[PaymentBreakdownItem]] = None,
        idempotency_key: Optional[str] = None,
        preserve_historical_date: bool = False,
        session: Any = None,
    ) -> None:
        """Keep Payment ledger records consistent with edited invoice totals, method, and split breakdown without creating duplicates."""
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
        active_by_idem: Dict[str, Payment] = {
            str(p.idempotency_key): p
            for p in active_payments
            if getattr(p, "idempotency_key", None)
        }
        refunded_partial_payments = [
            p for p in active_payments if float(getattr(p, "refunded_amount", 0.0) or 0.0) > 0.01
        ]
        refunded_partial_net = round(
            sum(
                max(float(p.amount or 0.0) - float(p.refunded_amount or 0.0), 0.0)
                for p in refunded_partial_payments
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

        raw_tenant_id = getattr(invoice, "tenant_id", None)
        safe_tenant_id = (
            raw_tenant_id
            if isinstance(raw_tenant_id, str) and raw_tenant_id
            else (tenant_context.get_tenant_id() or salon_id)
        )
        # Preserve original payment timestamp when re-allocating/splitting payments on an
        # already-paid historical bill so historical collections stay in their original date.
        if existing_payments:
            default_payment_date = (
                getattr(existing_payments[0], "payment_date", None)
                or getattr(existing_payments[0], "created_at", None)
                or getattr(invoice, "finalized_at", None)
                or getattr(invoice, "created_at", None)
                or now_utc()
            )
        elif preserve_historical_date:
            default_payment_date = (
                getattr(invoice, "finalized_at", None)
                or getattr(invoice, "created_at", None)
                or now_utc()
            )
        else:
            default_payment_date = now_utc()

        # Explicit split/breakdown reconciliation path: reconcile editable_payments directly
        # against the requested breakdown without leaving stale allocations or duplicates.
        if target_breakdown is not None:
            if target_editable_total <= 0.01:
                for pmt in editable_payments:
                    pmt.is_deleted = True
                    await pmt.save(**sk)
                return

            locked_by_method: Dict[str, float] = {}
            for p in refunded_partial_payments:
                pm = (p.payment_method or "OTHER").strip().upper()
                net_p = max(float(p.amount or 0.0) - float(p.refunded_amount or 0.0), 0.0)
                locked_by_method[pm] = round(locked_by_method.get(pm, 0.0) + net_p, 2)

            desired_pairs: List[tuple[str, float]] = []
            for item in target_breakdown:
                m = (item.method or "CASH").strip().upper()
                amt = round(float(item.amount or 0.0), 2)
                if amt <= 0.01:
                    continue
                locked = locked_by_method.get(m, 0.0)
                if locked > amt + 0.01:
                    raise ImmutableResourceException(
                        f"Allocated {m} amount cannot be reduced below existing non-refunded {m} payment records"
                    )
                rem_for_editable = round(amt - locked, 2)
                if locked > 0:
                    locked_by_method[m] = 0.0
                if rem_for_editable > 0.01:
                    desired_pairs.append((m, rem_for_editable))

            if any(v > 0.01 for v in locked_by_method.values()):
                raise ImmutableResourceException(
                    "Cannot remove a payment method that has non-refunded partial payment records"
                )

            existing_pairs = [
                ((p.payment_method or "").strip().upper(), round(float(p.amount or 0.0), 2))
                for p in editable_payments
            ]
            already_matches = (
                len(editable_payments) == len(desired_pairs)
                and all(
                    em == dm
                    and abs(ea - da) <= 0.01
                    and (editable_payments[idx].status_after or "").strip().upper() == normalized_status
                    for idx, ((em, ea), (dm, da)) in enumerate(zip(existing_pairs, desired_pairs))
                )
                and (
                    not editable_payments
                    or (
                        abs(float(editable_payments[-1].paid_amount_after or 0.0) - target_paid) <= 0.01
                        and abs(float(editable_payments[-1].remaining_amount_after or 0.0) - target_remaining) <= 0.01
                    )
                )
            )
            if already_matches:
                return

            # Match existing editable payments by method first, then reuse leftover slots.
            matched_pmt_by_target_idx: Dict[int, Payment] = {}
            used_pmt_ids: set[int] = set()
            for t_idx, (dm, _) in enumerate(desired_pairs):
                for p_idx, pmt in enumerate(editable_payments):
                    if p_idx in used_pmt_ids:
                        continue
                    if (pmt.payment_method or "").strip().upper() == dm:
                        matched_pmt_by_target_idx[t_idx] = pmt
                        used_pmt_ids.add(p_idx)
                        break

            leftover_pmts = [
                pmt for p_idx, pmt in enumerate(editable_payments) if p_idx not in used_pmt_ids
            ]
            for t_idx in range(len(desired_pairs)):
                if t_idx not in matched_pmt_by_target_idx and leftover_pmts:
                    matched_pmt_by_target_idx[t_idx] = leftover_pmts.pop(0)

            for unused_pmt in leftover_pmts:
                unused_pmt.is_deleted = True
                await unused_pmt.save(**sk)

            running_paid = refunded_partial_net
            total_parts = len(desired_pairs)
            next_inst_seed = len(existing_payments) + 1
            for t_idx, (dm, da) in enumerate(desired_pairs):
                is_last = t_idx == total_parts - 1
                running_paid = round(running_paid + da, 2)
                if is_last:
                    running_paid = target_paid
                rem_after = round(max(float(invoice.total_amount or 0.0) - running_paid, 0.0), 2)
                step_status = (
                    normalized_status
                    if is_last
                    else ("PARTIALLY_PAID" if rem_after > 0.01 else normalized_status)
                )
                if total_parts == 1 and refunded_partial_net <= 0.01:
                    note = build_payment_history_note(
                        status_before="PENDING",
                        status_after=normalized_status,
                        installment_number=1,
                        amount=da,
                        remaining_after=target_remaining,
                    )
                else:
                    suffix = (
                        "; payment complete"
                        if is_last and step_status == "PAID"
                        else (f"; remaining Rs. {rem_after:.2f}" if is_last and rem_after > 0.01 else "")
                    )
                    note = f"Split payment ({t_idx + 1}/{total_parts}) — {dm} Rs. {da:.2f}{suffix}"

                existing_slot = matched_pmt_by_target_idx.get(t_idx)
                if existing_slot is not None:
                    slot_unchanged = (
                        abs(float(existing_slot.amount or 0.0) - da) <= 0.01
                        and (existing_slot.payment_method or "").strip().upper() == dm
                        and (existing_slot.status_after or "").strip().upper() == step_status
                        and abs(float(existing_slot.paid_amount_after or 0.0) - running_paid) <= 0.01
                        and abs(float(existing_slot.remaining_amount_after or 0.0) - rem_after) <= 0.01
                    )
                    if not slot_unchanged:
                        existing_slot.amount = da
                        existing_slot.payment_method = dm
                        existing_slot.status_after = step_status
                        existing_slot.paid_amount_after = running_paid
                        existing_slot.remaining_amount_after = rem_after
                        existing_slot.note = note
                        await existing_slot.save(**sk)
                else:
                    pmt_idem_key = f"{idempotency_key}:{t_idx + 1}" if idempotency_key else None
                    if pmt_idem_key and pmt_idem_key in active_by_idem:
                        continue
                    inst_num = next_inst_seed
                    next_inst_seed += 1
                    new_pmt = Payment(
                        invoice_id=str(invoice.id),
                        salon_id=salon_id,
                        tenant_id=safe_tenant_id,
                        amount=da,
                        payment_method=dm,
                        status="SUCCESSFUL",
                        note=note,
                        installment_number=inst_num,
                        status_after=step_status,
                        paid_amount_after=running_paid,
                        remaining_amount_after=rem_after,
                        idempotency_key=pmt_idem_key,
                        payment_date=default_payment_date,
                    )
                    await new_pmt.insert(**sk)
                    if pmt_idem_key:
                        active_by_idem[pmt_idem_key] = new_pmt
            return

        if len(editable_payments) == 0:
            if target_editable_total > 0.01:
                pmt_idem_key = f"{idempotency_key}:1" if idempotency_key else None
                if pmt_idem_key and pmt_idem_key in active_by_idem:
                    return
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
                    idempotency_key=pmt_idem_key,
                    payment_date=default_payment_date,
                )
                await payment.insert(**sk)
                if pmt_idem_key:
                    active_by_idem[pmt_idem_key] = payment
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
            inst_num = len(existing_payments) + 1
            pmt_idem_key = f"{idempotency_key}:{inst_num}" if idempotency_key else None
            if pmt_idem_key and pmt_idem_key in active_by_idem:
                return
            raw_tenant_id = getattr(invoice, "tenant_id", None)
            safe_tenant_id = (
                raw_tenant_id
                if isinstance(raw_tenant_id, str) and raw_tenant_id
                else (tenant_context.get_tenant_id() or salon_id)
            )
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
                idempotency_key=pmt_idem_key,
                payment_date=default_payment_date,
            )
            await payment.insert(**sk)
            if pmt_idem_key:
                active_by_idem[pmt_idem_key] = payment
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
        payments: Optional[List[Dict[str, Any]]] = None,
        bill_id: Optional[str] = None,
        send_whatsapp: bool = False,
        send_bill_pdf: bool = False,
        idempotency_key: Optional[str] = None,
        deduct_inventory: bool = False,
        finalize_if_draft: bool = False,
        tenant_id: Optional[str] = None,
        session: Any = None,
        deferred_alerts: Optional[List[Dict[str, Any]]] = None,
        defer_whatsapp: bool = False,
    ) -> Optional[Invoice]:
        """
        Updates an existing Invoice record when an appointment is edited.
        """
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        invoice = await Invoice.find_one(
            {"appointment_id": appointment_id, "status": {"$ne": "VOIDED"}, "is_deleted": False},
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
                payments=payments,
                idempotency_key=idempotency_key,
                bill_id=bill_id,
                send_whatsapp=send_whatsapp,
                send_bill_pdf=send_bill_pdf,
                deduct_inventory=deduct_inventory,
                tenant_id=tenant_id,
                session=session,
                deferred_alerts=deferred_alerts,
                defer_whatsapp=defer_whatsapp,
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
        inclusive_pos_total = round(max(subtotal - discount_amount, 0.0) + effective_tip_amount, 2)
        computed_total = (
            float(total_amount)
            if total_amount is not None and float(total_amount) >= 0
            else round((subtotal - discount_amount) + tax_amount + effective_tip_amount, 2)
        )
        # POS prices are tax-inclusive when caller supplies total == (subtotal - discount + tip).
        if (
            tax_amount > 0
            and total_amount is not None
            and float(total_amount) >= 0
            and abs(computed_total - inclusive_pos_total) <= 0.01
            and abs(round((subtotal - discount_amount) + tax_amount + effective_tip_amount, 2) - inclusive_pos_total) > 0.01
        ):
            tax_amount = 0.0
            for itm in invoice_items:
                itm.tax_rate = 0.0
        if payment_status == "PAID":
            effective_paid = computed_total
            remaining = 0.0
        elif payment_status == "PENDING":
            effective_paid = 0.0
            remaining = computed_total
        else:  # PARTIALLY_PAID
            effective_paid = min(float(paid_amount or 0.0), computed_total)
            remaining = max(0.0, computed_total - effective_paid)

        was_draft = (getattr(invoice, "status", None) or "").upper() == "DRAFT"
        prev_draft_state: Optional[Dict[str, Any]] = None
        pre_payment_ids: set[str] = set()
        if session is None and finalize_if_draft and was_draft:
            prev_draft_state = {
                "salon_id": invoice.salon_id,
                "salon_name": invoice.salon_name,
                "salon_phone": invoice.salon_phone,
                "salon_address": invoice.salon_address,
                "tenant_id": getattr(invoice, "tenant_id", None),
                "items": list(invoice.items or []),
                "tips": list(getattr(invoice, "tips", None) or []),
                "tip_amount": getattr(invoice, "tip_amount", 0.0),
                "subtotal": invoice.subtotal,
                "tax_amount": invoice.tax_amount,
                "discount_amount": invoice.discount_amount,
                "total_amount": invoice.total_amount,
                "paid_amount": invoice.paid_amount,
                "remaining_amount": invoice.remaining_amount,
                "payment_status": invoice.payment_status,
                "payment_method": invoice.payment_method,
                "payment_breakdown": list(getattr(invoice, "payment_breakdown", None) or []),
                "status": invoice.status,
                "finalized_at": invoice.finalized_at,
                "created_at": invoice.created_at,
                "customer_id": invoice.customer_id,
                "customer_name": invoice.customer_name,
                "customer_phone": invoice.customer_phone,
                "notes": invoice.notes,
            }
            try:
                existing_inv_pmts = await Payment.find(
                    {"invoice_id": str(invoice.id), "is_deleted": False}
                ).to_list()
                pre_payment_ids = {str(p.id) for p in existing_inv_pmts if getattr(p, "id", None)}
            except Exception:
                pre_payment_ids = set()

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
        prev_paid_val = float(getattr(invoice, "paid_amount", 0.0) or 0.0)
        prev_status_val = (getattr(invoice, "payment_status", None) or "PENDING").upper()
        prev_inv_breakdown = list(getattr(invoice, "payment_breakdown", None) or [])
        resolved_method, target_breakdown = resolve_target_payment_breakdown(
            payment_method, effective_paid, payments
        )
        preserve_existing_split = (
            payments is None
            and len(prev_inv_breakdown) > 1
            and abs(prev_paid_val - effective_paid) <= 0.01
            and prev_status_val == (payment_status or "PENDING").upper()
        )
        if preserve_existing_split:
            resolved_method = invoice.payment_method
            target_breakdown = prev_inv_breakdown

        was_draft = (getattr(invoice, "status", None) or "").upper() == "DRAFT"
        invoice.salon_id = salon_id
        if salon_name:
            invoice.salon_name = salon_name
        if salon_phone:
            invoice.salon_phone = salon_phone
        if salon_address:
            invoice.salon_address = salon_address
        if tenant_id and tenant_id != "system" and (not getattr(invoice, "tenant_id", None) or invoice.tenant_id == "system"):
            invoice.tenant_id = tenant_id
        invoice.total_amount = round(computed_total, 2)
        invoice.paid_amount = round(effective_paid, 2)
        invoice.remaining_amount = round(remaining, 2)
        invoice.payment_status = payment_status
        invoice.payment_method = resolved_method or payment_method
        invoice.payment_breakdown = target_breakdown
        if finalize_if_draft and was_draft:
            now_dt = now_utc()
            invoice.status = "FINALIZED"
            invoice.finalized_at = now_dt
            invoice.created_at = now_dt
        elif getattr(invoice, "status", None) == "PAID" and invoice.remaining_amount > 0.01:
            invoice.status = "FINALIZED"
        invoice.customer_id = customer_id
        if customer_name:
            invoice.customer_name = customer_name
        if customer_phone:
            invoice.customer_phone = customer_phone
        if notes is not None:
            invoice.notes = notes

        deducted_items_completed: List[tuple[str, Optional[str], int]] = []
        try:
            await invoice.save(**sk)

            if finalize_if_draft and was_draft and deduct_inventory:
                for item in invoice.items:
                    if item.item_type != "PRODUCT":
                        continue
                    try:
                        deduct_kwargs: Dict[str, Any] = {
                            "salon_id": salon_id,
                            "product_id": item.item_id,
                            "brand_id": item.brand_id,
                            "quantity": item.quantity,
                            "reference_id": str(invoice.id),
                            "session": session,
                        }
                        if deferred_alerts is not None:
                            deduct_kwargs["deferred_alerts"] = deferred_alerts
                        await self.inventory_service.deduct_sold_product(**deduct_kwargs)
                        deducted_items_completed.append((item.item_id, item.brand_id, item.quantity))
                    except ResourceNotFoundException:
                        continue

            await self._sync_payments_for_edited_invoice(
                invoice=invoice,
                salon_id=salon_id,
                payment_status=payment_status,
                payment_method=invoice.payment_method or payment_method,
                effective_paid=invoice.paid_amount,
                remaining=invoice.remaining_amount,
                target_breakdown=target_breakdown if payments is not None else None,
                idempotency_key=idempotency_key,
                preserve_historical_date=prev_paid_val > 0.01,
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
        except Exception:
            if session is None and finalize_if_draft and was_draft and prev_draft_state is not None:
                await self._compensate_failed_invoice_writes(
                    invoice=invoice,
                    salon_id=salon_id,
                    deducted_items=deducted_items_completed,
                    created_payments=None,
                    prev_invoice_state=prev_draft_state,
                    pre_payment_ids=pre_payment_ids,
                )
            raise

        # Never dispatch external WhatsApp while a MongoDB transaction session is open.
        if session is None and not defer_whatsapp:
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

        if session is None:
            await self._recalculate_unpaid_payroll_safe(invoice)

        return invoice

