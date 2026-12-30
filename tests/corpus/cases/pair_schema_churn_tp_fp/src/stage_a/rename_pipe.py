from dataclasses import dataclass

from stage_b.consume import MarketQuote


@dataclass
class QuoteEvent:
    event_id: str
    symbol: str
    venue_code: str
    qty: float
    px: float
    quote_ts: int


def normalize_quotes(raw: QuoteEvent) -> MarketQuote:
    return MarketQuote(
        event_id=raw.event_id,
        symbol=raw.symbol,
        venue_code=raw.venue_code,
        qty=raw.qty,
        price=raw.px,
        quote_ts=raw.quote_ts,
    )
