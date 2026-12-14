from app.core.event import LedgerEvent


def save_event(ev: LedgerEvent) -> str:
    return f"{ev.account_ref}:{ev.amount_minor}"


def load_event(eid: str) -> LedgerEvent:
    return LedgerEvent(event_id=eid, account_ref="a1", amount_minor=10)
