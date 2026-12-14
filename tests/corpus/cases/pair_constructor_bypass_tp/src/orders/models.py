from dataclasses import dataclass


@dataclass(frozen=True)
class OrderRecord:
    order_ref: str
    symbol: str
    quantity: int

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> "OrderRecord":
        return cls(
            order_ref=str(raw["order_ref"]),
            symbol=str(raw["symbol"]),
            quantity=int(raw["quantity"]),
        )
