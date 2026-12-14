from api.dto import AccountDto, SubscriptionDto
from db.models import AccountRow, SubscriptionRow


def to_dto(row: AccountRow) -> AccountDto:
    return AccountDto(
        account_code=row.account_code,
        display_name=row.display_name,
        tier_label=row.tier_label,
        billing_region=row.billing_region,
    )


def to_subscription_dto(row: SubscriptionRow) -> SubscriptionDto:
    return SubscriptionDto(
        sub_code=row.sub_code,
        plan_slug=row.plan_slug,
        seat_limit=row.seat_limit,
        renewal_cycle=row.renewal_cycle,
    )
