from api.render import format_invoice
from domain.records import Invoice


def present_invoice(inv: Invoice) -> str:
    payload = {
        "invoice_id": inv.invoice_id,
        "customer_ref": inv.customer_ref,
        "amount_cents": inv.amount_cents,
        "currency_code": inv.currency_code,
    }
    return format_invoice(payload)
