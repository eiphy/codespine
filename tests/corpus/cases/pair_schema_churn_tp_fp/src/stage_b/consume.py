from dataclasses import dataclass


@dataclass
class MarketQuote:
    event_id: str
    symbol: str
    venue_code: str
    qty: float
    price: float
    quote_ts: int


def consume_quotes(quote: MarketQuote) -> float:
    return quote.price * quote.qty
