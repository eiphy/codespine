from app.core.envelope import CoreEnvelope, ShadowedInvoice


def save_env(env: CoreEnvelope) -> str:
    return f"{env.tenant_code}:{env.payload_kind}"


def load_env(eid: str) -> CoreEnvelope:
    return CoreEnvelope(envelope_id=eid, tenant_code="t1", payload_kind="event")


def save_inv(inv: ShadowedInvoice) -> str:
    return f"{inv.invoice_no}:{inv.amount_minor}"
