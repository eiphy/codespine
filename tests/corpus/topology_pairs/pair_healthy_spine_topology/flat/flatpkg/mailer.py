from flatpkg.event import LedgerEvent


def notify_event(ev: LedgerEvent) -> int:
    return ev.amount_minor
