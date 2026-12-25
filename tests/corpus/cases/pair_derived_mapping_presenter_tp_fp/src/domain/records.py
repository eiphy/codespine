from dataclasses import dataclass


@dataclass(frozen=True)
class Invoice:
    invoice_id: str
    customer_ref: str
    amount_cents: int
    currency_code: str


@dataclass(frozen=True)
class Receipt:
    receipt_id: str
    merchant_ref: str
    total_cents: int
    tax_code: str
