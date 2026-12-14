from dataclasses import dataclass


@dataclass(frozen=True)
class InvoiceCopy:
    invoice_no: str
    account_ref: str
    currency_code: str
    amount_minor: int
