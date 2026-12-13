from typing import List, Dict, Any, Optional
from app.models.bill import Bill, BillItem
from app.models.billing import (
    PaymentHistoryEntry,
    build_payment_history_entries,
    resolve_target_payment_breakdown,
)
from app.models.tip import TipLineItem
from app.services.tip import tip_service
from app.utils.timezone import now_utc


class BillService:

    async def _generate_bill_number(self, salon_id: str, session: Any = None) -> str:
        """Generates a unique bill number per salon: BILL-{SALON_SHORT}-{SEQ:04d}."""
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        count = await Bill.find(
            {"salon_id": salon_id, "is_deleted": False},
            **sk,
        ).count()
        salon_short = salon_id[-4:].upper()
        return f"BILL-{salon_short}-{str(count + 1).zfill(4)}"

    async def create_bill_from_appointment(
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
        payment_method: Optional[str],
        total_amount: float,
        paid_amount: float,
        notes: Optional[str] = None,
        tips: Optional[List[Dict[str, Any]]] = None,
        payments: Optional[List[Dict[str, Any]]] = None,
        tenant_id: Optional[str] = None,
        session: Any = None,
    ) -> Bill:
        """
        Auto-creates a Bill record when an appointment is submitted.
        Snapshots all salon info, customer details, and line items permanently.
        """
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        if appointment_id:
            existing = await Bill.find_one(
                {"appointment_id": appointment_id, "is_deleted": False},
                **sk,
            )
            if existing:
                return await self.update_bill_from_appointment(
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
                    tenant_id=tenant_id,
                    session=session,
                )

        items: List[BillItem] = []
        subtotal = 0.0
        tax_amount = 0.0
        discount_amount = 0.0

        # Build SERVICE line items
        for svc in services:
            applied_price = float(svc.get("price", 0.0))
            discount = float(svc.get("discount", 0.0))
            unit_price = float(svc.get("unit_price") or (applied_price + discount))
            tax_rate = float(svc.get("tax_rate", 0.0))
            line_subtotal = (unit_price * 1) - discount
            line_tax = round(line_subtotal * (tax_rate / 100.0), 2)
            line_total = round(line_subtotal + line_tax, 2)

            subtotal += unit_price
            discount_amount += discount
            tax_amount += line_tax

            items.append(BillItem(
                item_type="SERVICE",
                item_id=svc.get("service_id", ""),
                name=svc.get("name", "Service"),
                quantity=1,
                unit_price=unit_price,
                discount=discount,
                tax_rate=tax_rate,
                tax_amount=line_tax,
                staff_id=svc.get("staff_id"),
                staff_name=svc.get("staff_name"),
                line_total=line_total,
            ))

        # Build PRODUCT line items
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
            line_tax = round(line_subtotal * (tax_rate / 100.0), 2)
            line_total = round(line_subtotal + line_tax, 2)

            subtotal += unit_price * quantity
            discount_amount += discount
            tax_amount += line_tax

            items.append(BillItem(
                item_type="PRODUCT",
                item_id=prod.get("product_id", ""),
                name=prod.get("name", "Product"),
                quantity=quantity,
                unit_price=unit_price,
                discount=discount,
                tax_rate=tax_rate,
                tax_amount=line_tax,
                staff_id=prod.get("staff_id"),
                staff_name=prod.get("staff_name"),
                line_total=line_total,
            ))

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
        inclusive_pos_total = round(max(subtotal - discount_amount, 0.0) + tip_amount, 2)
        computed_total = total_amount if total_amount > 0 else round(subtotal - discount_amount + tax_amount + tip_amount, 2)
        if (
            tax_amount > 0
            and total_amount > 0
            and abs(float(total_amount) - inclusive_pos_total) <= 0.01
            and abs(round(subtotal - discount_amount + tax_amount + tip_amount, 2) - inclusive_pos_total) > 0.01
        ):
            tax_amount = 0.0
            for itm in items:
                itm.tax_rate = 0.0
                itm.tax_amount = 0.0
                itm.line_total = round((itm.unit_price * itm.quantity) - itm.discount, 2)

        # Resolve paid/remaining amounts based on payment status
        if payment_status == "PAID":
            effective_paid = computed_total
            remaining = 0.0
        elif payment_status == "PENDING":
            effective_paid = 0.0
            remaining = computed_total
        else:  # PARTIALLY_PAID
            effective_paid = min(paid_amount, computed_total)
            remaining = round(computed_total - effective_paid, 2)

        bill_number = await self._generate_bill_number(salon_id, session=session)
        resolved_method, target_breakdown = resolve_target_payment_breakdown(
            payment_method, effective_paid, payments
        )
        history_entries = build_payment_history_entries(
            status_before="PENDING",
            status_after=payment_status,
            total_amount=computed_total,
            effective_paid=effective_paid,
            payment_method=resolved_method,
            breakdown=target_breakdown,
            start_installment=1,
        )

        bill = Bill(
            **({"tenant_id": tenant_id} if tenant_id and tenant_id != "system" else {}),
            salon_id=salon_id,
            appointment_id=appointment_id,
            salon_name=salon_name,
            salon_phone=salon_phone,
            salon_address=salon_address,
            customer_id=customer_id,
            customer_name=customer_name,
            customer_phone=customer_phone,
            bill_number=bill_number,
            notes=notes,
            category="APPOINTMENT",
            items=items,
            tips=tip_snapshots,
            subtotal=round(subtotal, 2),
            tax_amount=round(tax_amount, 2),
            discount_amount=round(discount_amount, 2),
            tip_amount=round(tip_amount, 2),
            total_amount=computed_total,
            paid_amount=round(effective_paid, 2),
            remaining_amount=remaining,
            payment_status=payment_status,
            payment_method=resolved_method,
            payment_breakdown=target_breakdown,
            payment_history=history_entries,
            bill_date=now_utc(),
        )
        await bill.insert(**sk)
        return bill

    async def update_bill_from_appointment(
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
        payment_method: Optional[str],
        total_amount: float,
        paid_amount: float,
        notes: Optional[str] = None,
        tips: Optional[List[Dict[str, Any]]] = None,
        payments: Optional[List[Dict[str, Any]]] = None,
        tenant_id: Optional[str] = None,
        session: Any = None,
    ) -> Optional[Bill]:
        """
        Updates an existing Bill record when an appointment is edited.
        Recalculates subtotal, tax, total, paid, remaining, and items.
        """
        sk: Dict[str, Any] = {"session": session} if session is not None else {}
        bill = await Bill.find_one(
            {"appointment_id": appointment_id, "is_deleted": False},
            **sk,
        )
        if not bill:
            return await self.create_bill_from_appointment(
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
                tenant_id=tenant_id,
                session=session,
            )

        items: List[BillItem] = []
        subtotal = 0.0
        tax_amount = 0.0
        discount_amount = 0.0

        for svc in services:
            applied_price = float(svc.get("price", 0.0))
            discount = float(svc.get("discount", 0.0))
            unit_price = float(svc.get("unit_price") or (applied_price + discount))
            tax_rate = float(svc.get("tax_rate", 0.0))
            line_subtotal = (unit_price * 1) - discount
            line_tax = round(line_subtotal * (tax_rate / 100.0), 2)
            line_total = round(line_subtotal + line_tax, 2)

            subtotal += unit_price
            discount_amount += discount
            tax_amount += line_tax

            items.append(
                BillItem(
                    item_type="SERVICE",
                    item_id=svc.get("service_id", ""),
                    name=svc.get("name", "Service"),
                    quantity=1,
                    unit_price=unit_price,
                    discount=discount,
                    tax_rate=tax_rate,
                    tax_amount=line_tax,
                    staff_id=svc.get("staff_id"),
                    staff_name=svc.get("staff_name"),
                    line_total=line_total,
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
            line_tax = round(line_subtotal * (tax_rate / 100.0), 2)
            line_total = round(line_subtotal + line_tax, 2)

            subtotal += unit_price * quantity
            discount_amount += discount
            tax_amount += line_tax

            items.append(
                BillItem(
                    item_type="PRODUCT",
                    item_id=prod.get("product_id", ""),
                    name=prod.get("name", "Product"),
                    quantity=quantity,
                    unit_price=unit_price,
                    discount=discount,
                    tax_rate=tax_rate,
                    tax_amount=line_tax,
                    staff_id=prod.get("staff_id"),
                    staff_name=prod.get("staff_name"),
                    line_total=line_total,
                )
            )

        effective_tip_amount = (
            tip_service.compute_tips_total(tips)
            if tips is not None
            else float(getattr(bill, "tip_amount", 0.0) or 0.0)
        )
        inclusive_pos_total = round(max(subtotal - discount_amount, 0.0) + effective_tip_amount, 2)
        computed_total = (
            float(total_amount)
            if total_amount is not None and float(total_amount) >= 0
            else round(subtotal - discount_amount + tax_amount + effective_tip_amount, 2)
        )
        if (
            tax_amount > 0
            and total_amount is not None
            and float(total_amount) >= 0
            and abs(computed_total - inclusive_pos_total) <= 0.01
            and abs(round(subtotal - discount_amount + tax_amount + effective_tip_amount, 2) - inclusive_pos_total) > 0.01
        ):
            tax_amount = 0.0
            for itm in items:
                itm.tax_rate = 0.0
                itm.tax_amount = 0.0
                itm.line_total = round((itm.unit_price * itm.quantity) - itm.discount, 2)

        if payment_status == "PAID":
            effective_paid = computed_total
            remaining = 0.0
        elif payment_status == "PENDING":
            effective_paid = 0.0
            remaining = computed_total
        else:  # PARTIALLY_PAID
            effective_paid = min(float(paid_amount or 0.0), computed_total)
            remaining = round(max(0.0, computed_total - effective_paid), 2)

        raw_prev_total = getattr(bill, "total_amount", 0.0)
        raw_prev_paid = getattr(bill, "paid_amount", 0.0)
        raw_prev_status = getattr(bill, "payment_status", None)
        raw_prev_method = getattr(bill, "payment_method", None)
        prev_total = float(raw_prev_total) if isinstance(raw_prev_total, (int, float)) else 0.0
        prev_paid = float(raw_prev_paid) if isinstance(raw_prev_paid, (int, float)) else 0.0
        prev_status = (raw_prev_status if isinstance(raw_prev_status, str) else "PENDING").upper()
        prev_method = (raw_prev_method if isinstance(raw_prev_method, str) else "").upper()
        prev_breakdown = [
            (
                (getattr(b, "method", None) or "").upper(),
                round(float(getattr(b, "amount", 0.0) or 0.0), 2),
            )
            for b in (getattr(bill, "payment_breakdown", None) or [])
        ]

        resolved_method, target_breakdown = resolve_target_payment_breakdown(
            payment_method, effective_paid, payments
        )
        # Preserve multi-method breakdown when legacy edit sends no payments array and amounts didn't change
        if (
            payments is None
            and len(prev_breakdown) > 1
            and abs(prev_paid - effective_paid) <= 0.01
            and prev_status == (payment_status or "PENDING").upper()
        ):
            resolved_method = raw_prev_method or resolved_method
            target_breakdown = list(getattr(bill, "payment_breakdown", None) or target_breakdown)

        new_breakdown_pairs = [
            ((b.method or "").upper(), round(float(b.amount or 0.0), 2))
            for b in target_breakdown
        ]
        payment_changed = (
            prev_status != (payment_status or "PENDING").upper()
            or abs(prev_paid - effective_paid) > 0.01
            or abs(prev_total - computed_total) > 0.01
            or (bool(resolved_method) and prev_method != str(resolved_method).upper())
            or (payments is not None and prev_breakdown != new_breakdown_pairs)
        )

        bill.salon_id = salon_id
        if tenant_id and tenant_id != "system" and (not getattr(bill, "tenant_id", None) or bill.tenant_id == "system"):
            bill.tenant_id = tenant_id
        bill.items = items
        bill.subtotal = round(subtotal, 2)
        bill.tax_amount = round(tax_amount, 2)
        bill.discount_amount = round(discount_amount, 2)
        if tips is not None:
            bill.tip_amount = round(effective_tip_amount, 2)
            bill.tips = [
                TipLineItem(
                    tip_id=t.get("tip_id"),
                    staff_id=t["staff_id"],
                    staff_name=t.get("staff_name") or "Staff",
                    amount=float(t["amount"]),
                )
                for t in tips
            ]
        bill.total_amount = round(computed_total, 2)
        bill.paid_amount = round(effective_paid, 2)
        bill.remaining_amount = remaining
        bill.payment_status = payment_status
        if resolved_method:
            bill.payment_method = resolved_method
        bill.payment_breakdown = target_breakdown
        bill.customer_id = customer_id
        if customer_name:
            bill.customer_name = customer_name
        if customer_phone:
            bill.customer_phone = customer_phone
        if notes is not None:
            bill.notes = notes

        if isinstance(getattr(bill, "payment_history", None), list):
            if (
                len(bill.payment_history) == 0
                or (len(bill.payment_history) == 1 and payment_changed)
                or (payments is not None and payment_changed)
            ):
                bill.payment_history = build_payment_history_entries(
                    status_before="PENDING",
                    status_after=payment_status,
                    total_amount=computed_total,
                    effective_paid=effective_paid,
                    payment_method=resolved_method or bill.payment_method,
                    breakdown=target_breakdown,
                    start_installment=1,
                )
            elif len(bill.payment_history) > 1 and payment_changed:
                next_inst = len(bill.payment_history) + 1
                bill.payment_history.append(
                    PaymentHistoryEntry(
                        installment_number=next_inst,
                        amount=round(max(effective_paid - prev_paid, 0.0), 2),
                        payment_method=resolved_method or bill.payment_method,
                        status_before=prev_status,
                        status_after=payment_status,
                        paid_amount_after=round(effective_paid, 2),
                        remaining_amount_after=remaining,
                        note=(
                            f"Bill edited — updated total Rs. {computed_total:.2f}, "
                            f"paid Rs. {effective_paid:.2f}, remaining Rs. {remaining:.2f}"
                        ),
                        paid_at=now_utc(),
                    )
                )

        await bill.save(**sk)
        return bill

