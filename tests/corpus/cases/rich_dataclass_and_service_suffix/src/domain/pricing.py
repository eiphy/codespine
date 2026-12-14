from dataclasses import dataclass


@dataclass(frozen=True)
class PriceQuote:
    unit_minor: int
    currency_code: str
    tax_bps: int

    def net_total(self, qty: int) -> int:
        return self.unit_minor * qty

    def tax_amount(self, qty: int) -> int:
        return (self.unit_minor * qty * self.tax_bps) // 10000

    def gross_total(self, qty: int) -> int:
        return self.net_total(qty) + self.tax_amount(qty)

    def scaled(self, factor: int) -> "PriceQuote":
        return PriceQuote(self.unit_minor * factor, self.currency_code, self.tax_bps)


@dataclass
class OrderService:
    endpoint_url: str
    timeout_sec: int
    retry_limit: int

    def submit_order(self, order_ref: str) -> str:
        return f"{self.endpoint_url}/{order_ref}"

    def cancel_order(self, order_ref: str) -> str:
        return f"cancel:{order_ref}:{self.retry_limit}"
