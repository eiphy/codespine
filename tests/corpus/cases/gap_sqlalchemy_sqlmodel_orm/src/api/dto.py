from pydantic import BaseModel


class AccountDto(BaseModel):
    account_code: str
    display_name: str
    tier_label: str
    billing_region: str


class SubscriptionDto(BaseModel):
    sub_code: str
    plan_slug: str
    seat_limit: int
    renewal_cycle: str
