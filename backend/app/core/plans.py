"""Plan catalogue and the limits each plan enforces."""

from dataclasses import dataclass

from app.models.enums import Plan


@dataclass(frozen=True, slots=True)
class PlanLimits:
    seats: int
    tickets_per_month: int | None  # None means unlimited
    webhooks: int
    api_keys: int
    price_usd: int


PLAN_LIMITS: dict[Plan, PlanLimits] = {
    Plan.FREE: PlanLimits(seats=3, tickets_per_month=100, webhooks=1, api_keys=1, price_usd=0),
    Plan.PRO: PlanLimits(seats=10, tickets_per_month=2000, webhooks=5, api_keys=5, price_usd=29),
    Plan.BUSINESS: PlanLimits(
        seats=50, tickets_per_month=None, webhooks=20, api_keys=20, price_usd=99
    ),
}
