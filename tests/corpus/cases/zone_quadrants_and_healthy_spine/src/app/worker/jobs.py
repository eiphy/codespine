from app.core.envelope import CoreEnvelope, ShadowedInvoice


def dispatch_env(env: CoreEnvelope) -> str:
    return env.payload_kind


def dispatch_inv(inv: ShadowedInvoice) -> str:
    return inv.account_ref
