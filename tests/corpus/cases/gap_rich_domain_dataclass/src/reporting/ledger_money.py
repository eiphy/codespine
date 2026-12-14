from dataclasses import dataclass


@dataclass(frozen=True)
class LedgerMoney:
    amount_minor: int
    currency_code: str
    precision_scale: int
