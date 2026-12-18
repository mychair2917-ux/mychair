import logging
import re
from pathlib import Path
from typing import Any, List, Optional

from app.core.config import settings
from app.models.bill import Bill
from app.services.payment_summary import resolve_payment_breakdown
from app.utils.timezone import format_ist_datetime, make_aware

logger = logging.getLogger("invoice_pdf")


def _safe_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-") or "invoice"


def _format_payment_method_label(method: Optional[str]) -> str:
    normalized = str(method or "").strip().upper()
    if normalized == "CASH":
        return "Cash"
    if normalized == "UPI":
        return "UPI"
    if normalized == "CARD":
        return "Card"
    if normalized == "SPLIT":
        return "Split Payment"
    return normalized.title() if normalized else "-"


class InvoicePDFService:
    """Generates publicly served invoice PDFs for outbound customer messages."""

    def __init__(self) -> None:
        self.asset_root = Path(settings.PUBLIC_ASSET_DIR)
        self.invoice_dir = self.asset_root / "invoices"

    def _public_url_for(self, filename: str) -> str:
        base_url = settings.BACKEND_PUBLIC_URL.rstrip("/")
        return f"{base_url}/static/invoices/{filename}"

    async def ensure_bill_pdf_url(self, bill: Bill) -> Optional[str]:
        return await self.ensure_invoice_pdf_url(bill)

    async def ensure_invoice_pdf_url(self, invoice_or_bill: Any) -> Optional[str]:
        inv_number = (
            getattr(invoice_or_bill, "invoice_number", None)
            or getattr(invoice_or_bill, "bill_number", None)
            or "INV"
        )
        inv_id = str(getattr(invoice_or_bill, "id", "doc"))
        filename = f"{_safe_filename(inv_number)}-{inv_id}.pdf"
        path = self.invoice_dir / filename
        resolved_payments: List[Any] = []
        try:
            from app.models.billing import Payment

            appt_id = getattr(invoice_or_bill, "appointment_id", None)
            invoice_lookup_id = None if getattr(invoice_or_bill, "bill_number", None) else inv_id
            if not invoice_lookup_id and appt_id:
                from app.models.billing import Invoice

                inv_doc = await Invoice.find_one({"appointment_id": appt_id, "is_deleted": False})
                if inv_doc and getattr(inv_doc, "id", None):
                    invoice_lookup_id = str(inv_doc.id)
            if invoice_lookup_id:
                resolved_payments = await Payment.find(
                    {"invoice_id": invoice_lookup_id, "is_deleted": False}
                ).sort("+payment_date").to_list()
        except Exception:
            resolved_payments = []

        try:
            self.invoice_dir.mkdir(parents=True, exist_ok=True)
            doc_updated = getattr(invoice_or_bill, "updated_at", None)
            should_write = not path.exists()
            if not should_write and doc_updated is not None:
                try:
                    file_mtime = path.stat().st_mtime
                    doc_ts = make_aware(doc_updated).timestamp()
                    if doc_ts > file_mtime:
                        should_write = True
                except Exception:
                    pass
            if should_write:
                self._write_pdf(path, invoice_or_bill, resolved_payments=resolved_payments)
            return self._public_url_for(filename)
        except Exception as exc:
            logger.error("Invoice PDF generation failed for doc %s: %s", inv_id, exc)
            return None

    def _write_pdf(self, path: Path, bill: Any, resolved_payments: Optional[List[Any]] = None) -> None:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

        styles = getSampleStyleSheet()
        doc = SimpleDocTemplate(
            str(path),
            pagesize=A4,
            rightMargin=16 * mm,
            leftMargin=16 * mm,
            topMargin=16 * mm,
            bottomMargin=16 * mm,
        )

        salon_name = getattr(bill, "salon_name", None) or "Salon"
        inv_num = getattr(bill, "invoice_number", None) or getattr(bill, "bill_number", "INV")
        customer_name = getattr(bill, "customer_name", None) or "Customer"
        customer_phone = getattr(bill, "customer_phone", None) or "-"
        bill_created = (
            getattr(bill, "created_at", None)
            or getattr(bill, "finalized_at", None)
            or getattr(bill, "bill_date", None)
        )
        formatted_bill_dt = format_ist_datetime(bill_created) if bill_created else "-"

        story = [
            Paragraph(salon_name, styles["Title"]),
            Paragraph(f"Invoice: {inv_num}", styles["Normal"]),
            Paragraph(f"Date & Time (IST): {formatted_bill_dt}", styles["Normal"]),
            Paragraph(f"Customer: {customer_name}", styles["Normal"]),
            Paragraph(f"Phone: {customer_phone}", styles["Normal"]),
            Spacer(1, 8 * mm),
        ]

        from app.services.payment_summary import invoice_has_additive_tax

        has_additive_tax = invoice_has_additive_tax(bill)
        rows = [["Item", "Qty", "Rate", "Tax", "Total"]]
        for item in getattr(bill, "items", []):
            tax_amt = float(getattr(item, "tax_amount", 0.0) or 0.0) if has_additive_tax else 0.0
            line_tot = getattr(item, "total", None) or getattr(item, "line_total", None)
            if line_tot is None or not has_additive_tax:
                discount = float(getattr(item, "discount", 0.0) or 0.0)
                line_tot = round((item.unit_price * item.quantity - discount) + tax_amt, 2)
            rows.append(
                [
                    item.name,
                    str(item.quantity),
                    f"Rs. {item.unit_price:.2f}",
                    f"Rs. {tax_amt:.2f}",
                    f"Rs. {line_tot:.2f}",
                ]
            )

        tips_list = list(getattr(bill, "tips", None) or [])
        for tip in tips_list:
            t_staff = getattr(tip, "staff_name", None) or (tip.get("staff_name") if isinstance(tip, dict) else "Staff")
            t_amt = float(getattr(tip, "amount", 0.0) if not isinstance(tip, dict) else tip.get("amount", 0.0))
            rows.append(
                [
                    f"Tip - {t_staff}",
                    "1",
                    f"Rs. {t_amt:.2f}",
                    "Rs. 0.00",
                    f"Rs. {t_amt:.2f}",
                ]
            )

        table = Table(rows, colWidths=[72 * mm, 16 * mm, 28 * mm, 28 * mm, 28 * mm])
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#111827")),
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d1d5db")),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )
        eff_tax_total = float(getattr(bill, "tax_amount", 0.0) or 0.0) if has_additive_tax else 0.0
        tip_total = float(getattr(bill, "tip_amount", 0.0) or 0.0)
        summary_paragraphs = [
            table,
            Spacer(1, 8 * mm),
            Paragraph(f"Subtotal: Rs. {getattr(bill, 'subtotal', 0.0):.2f}", styles["Normal"]),
            Paragraph(f"Tax: Rs. {eff_tax_total:.2f}", styles["Normal"]),
        ]
        if tip_total > 0:
            summary_paragraphs.append(
                Paragraph(f"Tips: Rs. {tip_total:.2f}", styles["Normal"])
            )
        paid_amount_val = float(getattr(bill, "paid_amount", 0.0) or 0.0)
        summary_paragraphs.extend(
            [
                Paragraph(f"Total: Rs. {getattr(bill, 'total_amount', 0.0):.2f}", styles["Heading3"]),
                Paragraph(f"Paid: Rs. {paid_amount_val:.2f}", styles["Normal"]),
                Paragraph(f"Remaining: Rs. {getattr(bill, 'remaining_amount', 0.0):.2f}", styles["Normal"]),
                Paragraph(f"Payment status: {getattr(bill, 'payment_status', 'PENDING')}", styles["Normal"]),
            ]
        )

        payment_info = resolve_payment_breakdown(
            resolved_payments or [],
            payment_history=getattr(bill, "payment_history", None),
            payment_breakdown=getattr(bill, "payment_breakdown", None),
            fallback_method=getattr(bill, "payment_method", None),
            fallback_paid=paid_amount_val,
            payment_status=getattr(bill, "payment_status", None),
        )
        breakdown_rows = [
            entry
            for entry in (payment_info.get("payment_breakdown") or [])
            if str(entry.get("method") or "").upper() != "SPLIT"
        ]
        if breakdown_rows or paid_amount_val > 0:
            summary_paragraphs.append(Spacer(1, 4 * mm))
            summary_paragraphs.append(Paragraph("Payment Details", styles["Heading3"]))
            for entry in breakdown_rows:
                summary_paragraphs.append(
                    Paragraph(
                        f"{_format_payment_method_label(entry.get('method'))}: Rs. {float(entry.get('amount') or 0.0):.2f}",
                        styles["Normal"],
                    )
                )
            summary_paragraphs.append(
                Paragraph(f"Total Paid: Rs. {paid_amount_val:.2f}", styles["Normal"])
            )

        story.extend(summary_paragraphs)

        history = list(getattr(bill, "payment_history", None) or [])
        if history:
            story.append(Spacer(1, 6 * mm))
            story.append(Paragraph("Payment History", styles["Heading3"]))
            history_rows = [["#", "Amount", "Method", "Status", "Remaining", "Details"]]
            for entry in history:
                history_rows.append(
                    [
                        str(entry.installment_number),
                        f"Rs. {entry.amount:.2f}",
                        _format_payment_method_label(
                            entry.payment_method or getattr(bill, "payment_method", None)
                        ),
                        entry.status_after,
                        f"Rs. {entry.remaining_amount_after:.2f}",
                        entry.note or "-",
                    ]
                )
            history_table = Table(
                history_rows,
                colWidths=[12 * mm, 24 * mm, 22 * mm, 28 * mm, 26 * mm, 60 * mm],
            )
            history_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#111827")),
                        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d1d5db")),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, -1), 8),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                        ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ]
                )
            )
            story.append(history_table)

        doc.build(story)
