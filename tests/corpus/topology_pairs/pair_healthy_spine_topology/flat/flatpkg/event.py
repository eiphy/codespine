from dataclasses import dataclass


@dataclass(frozen=True)
class LedgerEvent:
    event_id: str
    account_ref: str
    amount_minor: int
