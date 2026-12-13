"""
RewardService — award points to a customer after a finalized invoice.

Flow:
  1. Fetch (or create) RewardSettings for the tenant.
  2. If rewards disabled → skip.
  3. Load all RewardSegment rows for the tenant, sorted desc by min_bill_amount.
  4. Walk segments to find the *highest* one whose min_bill_amount <= bill_amount.
  5. Fall back to default_points when no segment matches.
  6. Persist a CustomerRewardTransaction and increment customer.reward_points.
  7. Also update customer.total_visits, total_spent, last_visit_at from the invoice.
"""

import logging
from typing import Optional, Tuple
from app.models.customer import Customer
from app.models.reward_settings import RewardSettings, RewardSegment
from app.models.customer_reward_transaction import CustomerRewardTransaction
from app.utils.timezone import now_utc
from beanie import PydanticObjectId

logger = logging.getLogger("reward")


class RewardService:

    async def _get_or_create_settings(self, tenant_id: str) -> RewardSettings:
        """Return the tenant's RewardSettings row, creating a default one if absent."""
        settings = await RewardSettings.find_one(
            {"tenant_id": tenant_id, "is_deleted": False}
        )
        if not settings:
            settings = RewardSettings(tenant_id=tenant_id)
            await settings.insert()
        return settings

    async def _compute_points(self, tenant_id: str, bill_amount: float) -> Tuple[bool, int]:
        """Return (is_enabled, points) for the given bill amount under tenant rules."""
        settings = await self._get_or_create_settings(tenant_id)
        if not settings.is_enabled or bill_amount <= 0.005:
            return bool(settings.is_enabled), 0

        segments = await RewardSegment.find(
            {"tenant_id": tenant_id, "is_deleted": False}
        ).sort("-min_bill_amount").to_list()

        points_to_award = settings.default_points
        for seg in segments:
            if bill_amount >= seg.min_bill_amount:
                points_to_award = seg.reward_points
                break  # first match is highest-value because list is sorted desc
        return True, max(int(points_to_award or 0), 0)

    async def award_points_for_invoice(
        self,
        customer_id: str,
        invoice_id: str,
        bill_amount: float,
        tenant_id: str,
    ) -> Optional[int]:
        """
        Award reward points for a completed invoice.
        Idempotent per (customer_id, invoice_id) to prevent duplicate credits on retry.
        """
        try:
            if invoice_id:
                existing_tx = await CustomerRewardTransaction.find_one(
                    {
                        "customer_id": customer_id,
                        "invoice_id": invoice_id,
                        "type": "EARNED",
                        "is_deleted": False,
                    }
                )
                if existing_tx:
                    return int(existing_tx.points or 0)

            is_enabled, points_to_award = await self._compute_points(tenant_id, float(bill_amount or 0.0))
            if not is_enabled:
                return None

            if points_to_award <= 0:
                return 0

            # Fetch customer
            try:
                cust_oid = PydanticObjectId(customer_id)
            except Exception:
                logger.warning("Invalid customer_id %s for reward", customer_id)
                return None

            customer = await Customer.find_one(
                {"_id": cust_oid, "tenant_id": tenant_id, "is_deleted": False}
            )
            if not customer:
                logger.warning("Customer %s not found for tenant %s", customer_id, tenant_id)
                return None

            # Persist reward transaction
            txn = CustomerRewardTransaction(
                customer_id=customer_id,
                invoice_id=invoice_id,
                bill_amount=bill_amount,
                points=points_to_award,
                type="EARNED",
                tenant_id=tenant_id,
            )
            await txn.insert()

            # Update customer aggregates
            customer.reward_points = (customer.reward_points or 0) + points_to_award
            customer.total_visits = (customer.total_visits or 0) + 1
            customer.total_spent = (customer.total_spent or 0.0) + bill_amount
            customer.last_visit_at = now_utc()
            await customer.save()

            return points_to_award

        except Exception as exc:
            logger.error("RewardService.award_points_for_invoice failed: %s", exc)
            return None

    async def update_customer_visit_stats(
        self,
        customer_id: str,
        bill_amount: float,
        tenant_id: str,
    ) -> None:
        """
        Update visit stats without awarding reward points (used as fallback when
        reward settings fetch itself fails, so at minimum stats are captured).
        """
        try:
            cust_oid = PydanticObjectId(customer_id)
            customer = await Customer.find_one(
                {"_id": cust_oid, "tenant_id": tenant_id, "is_deleted": False}
            )
            if customer:
                customer.total_visits = (customer.total_visits or 0) + 1
                customer.total_spent = (customer.total_spent or 0.0) + bill_amount
                customer.last_visit_at = now_utc()
                await customer.save()
        except Exception as exc:
            logger.error("RewardService.update_customer_visit_stats failed: %s", exc)

    async def reconcile_invoice_edit(
        self,
        customer_id: str,
        invoice_id: str,
        old_bill_amount: float,
        new_bill_amount: float,
        tenant_id: str,
        is_cancelled: bool = False,
    ) -> None:
        """
        Reconcile customer spend, visits, and earned reward points when an invoice is edited or cancelled.
        """
        try:
            try:
                cust_oid = PydanticObjectId(customer_id)
            except Exception:
                return

            customer = await Customer.find_one(
                {"_id": cust_oid, "tenant_id": tenant_id, "is_deleted": False}
            )
            if not customer:
                return

            old_amt = max(float(old_bill_amount or 0.0), 0.0)
            target_amt = 0.0 if is_cancelled else max(float(new_bill_amount or 0.0), 0.0)
            spend_delta = round(target_amt - old_amt, 2)
            if abs(spend_delta) > 0.005:
                customer.total_spent = max(round(float(customer.total_spent or 0.0) + spend_delta, 2), 0.0)

            existing_tx = await CustomerRewardTransaction.find_one(
                {
                    "customer_id": customer_id,
                    "invoice_id": invoice_id,
                    "type": "EARNED",
                    "is_deleted": False,
                }
            )
            pts_delta = 0
            if is_cancelled:
                customer.total_visits = max(int(customer.total_visits or 0) - 1, 0)
                if existing_tx:
                    old_pts = int(existing_tx.points or 0)
                    pts_delta = -old_pts
                    existing_tx.is_deleted = True
                    existing_tx.deleted_at = now_utc()
                    await existing_tx.save()
                    customer.reward_points = max(int(customer.reward_points or 0) - old_pts, 0)
                if abs(spend_delta) > 0.005 or pts_delta != 0:
                    await CustomerRewardTransaction(
                        customer_id=customer_id,
                        invoice_id=invoice_id,
                        bill_amount=round(abs(spend_delta), 2),
                        points=pts_delta,
                        type="ADJUSTED",
                        tenant_id=tenant_id,
                    ).insert()
            elif existing_tx:
                old_pts = int(existing_tx.points or 0)
                is_enabled, computed_pts = await self._compute_points(tenant_id, target_amt)
                new_pts = computed_pts if is_enabled else 0
                pts_delta = int(new_pts) - old_pts
                existing_tx.bill_amount = target_amt
                existing_tx.points = max(int(new_pts), 0)
                await existing_tx.save()
                if pts_delta != 0:
                    customer.reward_points = max(int(customer.reward_points or 0) + pts_delta, 0)

            await customer.save()
        except Exception as exc:
            logger.error("RewardService.reconcile_invoice_edit failed: %s", exc)

    async def reassign_invoice_customer(
        self,
        old_customer_id: Optional[str],
        new_customer_id: Optional[str],
        invoice_id: str,
        old_bill_amount: float,
        new_bill_amount: float,
        tenant_id: str,
    ) -> None:
        """
        Reverse the old customer's spend/visit/points contribution for an edited bill
        and apply the latest bill contribution to the newly assigned customer while
        preserving historical audit records.
        """
        old_id = (old_customer_id or "").strip()
        new_id = (new_customer_id or "").strip()
        if old_id == new_id:
            if new_id:
                await self.reconcile_invoice_edit(
                    customer_id=new_id,
                    invoice_id=invoice_id,
                    old_bill_amount=old_bill_amount,
                    new_bill_amount=new_bill_amount,
                    tenant_id=tenant_id,
                    is_cancelled=False,
                )
            return

        if old_id:
            await self.reconcile_invoice_edit(
                customer_id=old_id,
                invoice_id=invoice_id,
                old_bill_amount=old_bill_amount,
                new_bill_amount=0.0,
                tenant_id=tenant_id,
                is_cancelled=True,
            )

        if not new_id:
            return

        try:
            new_oid = PydanticObjectId(new_id)
        except Exception:
            return

        new_customer = await Customer.find_one(
            {"_id": new_oid, "tenant_id": tenant_id, "is_deleted": False}
        )
        if not new_customer:
            return

        new_amt = max(round(float(new_bill_amount or 0.0), 2), 0.0)
        existing_new_tx = await CustomerRewardTransaction.find_one(
            {
                "customer_id": new_id,
                "invoice_id": invoice_id,
                "type": "EARNED",
                "is_deleted": False,
            }
        )
        if existing_new_tx:
            # Already credited to new customer (e.g. retry): reconcile delta only.
            prev_tracked = max(float(existing_new_tx.bill_amount or 0.0), 0.0)
            await self.reconcile_invoice_edit(
                customer_id=new_id,
                invoice_id=invoice_id,
                old_bill_amount=prev_tracked,
                new_bill_amount=new_amt,
                tenant_id=tenant_id,
                is_cancelled=False,
            )
            return

        new_customer.total_visits = int(new_customer.total_visits or 0) + 1
        new_customer.total_spent = max(round(float(new_customer.total_spent or 0.0) + new_amt, 2), 0.0)
        new_customer.last_visit_at = now_utc()

        is_enabled, points_to_award = await self._compute_points(tenant_id, new_amt)
        if is_enabled and points_to_award > 0:
            await CustomerRewardTransaction(
                customer_id=new_id,
                invoice_id=invoice_id,
                bill_amount=new_amt,
                points=points_to_award,
                type="EARNED",
                tenant_id=tenant_id,
            ).insert()
            new_customer.reward_points = int(new_customer.reward_points or 0) + points_to_award

        await new_customer.save()

    async def reconcile_invoice_refund(
        self,
        customer_id: str,
        invoice_id: str,
        total_invoice_non_tip: float,
        new_remaining_spend: float,
        tenant_id: str,
    ) -> None:
        """
        Reconcile customer spend and reward points for partial or full refunds.
        Uses the authoritative remaining spend tracked per invoice/customer to
        guarantee idempotency across retries (never reverses twice).
        """
        try:
            try:
                cust_oid = PydanticObjectId(customer_id)
            except Exception:
                return

            customer = await Customer.find_one(
                {"_id": cust_oid, "tenant_id": tenant_id, "is_deleted": False}
            )
            if not customer:
                return

            full_amt = max(round(float(total_invoice_non_tip or 0.0), 2), 0.0)
            target_amt = max(round(float(new_remaining_spend or 0.0), 2), 0.0)

            existing_tx = await CustomerRewardTransaction.find_one(
                {
                    "customer_id": customer_id,
                    "invoice_id": invoice_id,
                    "type": "EARNED",
                    "is_deleted": False,
                }
            )

            if existing_tx:
                tracked_amt = max(round(float(existing_tx.bill_amount or 0.0), 2), 0.0)
                if target_amt >= tracked_amt - 0.005:
                    return
                spend_delta = round(target_amt - tracked_amt, 2)
                old_pts = int(existing_tx.points or 0)
                if target_amt <= 0.01:
                    new_pts = 0
                else:
                    is_enabled, computed_pts = await self._compute_points(tenant_id, target_amt)
                    new_pts = min(old_pts, computed_pts) if is_enabled else old_pts
                pts_delta = new_pts - old_pts

                existing_tx.bill_amount = target_amt
                existing_tx.points = max(int(new_pts), 0)
                await existing_tx.save()

                customer.total_spent = max(round(float(customer.total_spent or 0.0) + spend_delta, 2), 0.0)
                if pts_delta != 0:
                    customer.reward_points = max(int(customer.reward_points or 0) + pts_delta, 0)
                await customer.save()

                await CustomerRewardTransaction(
                    customer_id=customer_id,
                    invoice_id=invoice_id,
                    bill_amount=round(abs(spend_delta), 2),
                    points=pts_delta,
                    type="ADJUSTED",
                    tenant_id=tenant_id,
                ).insert()
                return

            # Fallback when rewards were disabled or 0 points awarded (no EARNED tx exists):
            # Track cumulative reversed spend in ADJUSTED transactions so retries stay idempotent.
            adj_txns = await CustomerRewardTransaction.find(
                {
                    "customer_id": customer_id,
                    "invoice_id": invoice_id,
                    "type": "ADJUSTED",
                    "is_deleted": False,
                }
            ).to_list()
            already_reversed = round(
                sum(max(float(getattr(t, "bill_amount", 0.0) or 0.0), 0.0) for t in adj_txns),
                2,
            )
            expected_reversed = round(max(full_amt - target_amt, 0.0), 2)
            delta_to_reverse = round(expected_reversed - already_reversed, 2)
            if delta_to_reverse <= 0.005:
                return

            customer.total_spent = max(round(float(customer.total_spent or 0.0) - delta_to_reverse, 2), 0.0)
            await customer.save()
            await CustomerRewardTransaction(
                customer_id=customer_id,
                invoice_id=invoice_id,
                bill_amount=delta_to_reverse,
                points=0,
                type="ADJUSTED",
                tenant_id=tenant_id,
            ).insert()
        except Exception as exc:
            logger.error("RewardService.reconcile_invoice_refund failed: %s", exc)
