from app.billing_copy.twin import InvoiceCopy
from app.core.envelope import CoreEnvelope, ShadowedInvoice


def make_env(eid: str) -> CoreEnvelope:
    return CoreEnvelope(envelope_id=eid, tenant_code="t1", payload_kind="event")


def handle_env(env: CoreEnvelope) -> str:
    return env.envelope_id


def make_inv(no: str) -> ShadowedInvoice:
    return ShadowedInvoice(invoice_no=no, account_ref="a1", currency_code="USD", amount_minor=10)


def copy_inv(inv: ShadowedInvoice) -> InvoiceCopy:
    return InvoiceCopy(
        invoice_no=inv.invoice_no,
        account_ref=inv.account_ref,
        currency_code=inv.currency_code,
        amount_minor=inv.amount_minor,
    )


def restore_inv(copy: InvoiceCopy) -> ShadowedInvoice:
    return ShadowedInvoice(
        invoice_no=copy.invoice_no,
        account_ref=copy.account_ref,
        currency_code=copy.currency_code,
        amount_minor=copy.amount_minor,
    )
