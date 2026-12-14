from app.core.event import LedgerEvent


def make_event(eid: str) -> LedgerEvent:
    return LedgerEvent(event_id=eid, account_ref="a1", amount_minor=10)


def handle_event(ev: LedgerEvent) -> str:
    return ev.event_id
