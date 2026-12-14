from billing.models import InvoiceRecord


def make_invoice(ref: str, code: str, cents: int) -> InvoiceRecord:
    return InvoiceRecord(invoice_ref=ref, customer_code=code, total_cents=cents)
