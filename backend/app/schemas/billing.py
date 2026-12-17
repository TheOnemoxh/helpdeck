from datetime import datetime

from pydantic import BaseModel

from app.models.enums import Plan


class PlanInfo(BaseModel):
    plan: Plan
    price_usd: int
    seats: int
    tickets_per_month: int | None
    webhooks: int
    api_keys: int


class BillingOut(BaseModel):
    plan: Plan
    subscription_status: str | None
    current_period_end: datetime | None
    seats_used: int
    tickets_this_month: int
    plans: list[PlanInfo]
    billing_enabled: bool
    demo_mode: bool


class CheckoutIn(BaseModel):
    plan: Plan


class RedirectOut(BaseModel):
    url: str
