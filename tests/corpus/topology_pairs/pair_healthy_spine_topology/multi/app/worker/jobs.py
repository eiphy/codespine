from app.core.event import LedgerEvent


def dispatch_event(ev: LedgerEvent) -> str:
    return ev.account_ref
