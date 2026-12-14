from dataclasses import dataclass

from domain.pricing import OrderService, PriceQuote


@dataclass(frozen=True)
class LedgerQuote:
    unit_minor: int
    currency_code: str
    tax_bps: int


@dataclass
class OrderServiceMirror:
    endpoint_url: str
    timeout_sec: int
    retry_limit: int


def copy_quote(quote: PriceQuote) -> LedgerQuote:
    return LedgerQuote(quote.unit_minor, quote.currency_code, quote.tax_bps)


def mirror_service(svc: OrderService) -> OrderServiceMirror:
    return OrderServiceMirror(svc.endpoint_url, svc.timeout_sec, svc.retry_limit)
