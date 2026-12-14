from app.core.envelope import CoreEnvelope, ShadowedInvoice


def notify_env(env: CoreEnvelope) -> str:
    return env.tenant_code


def notify_inv(inv: ShadowedInvoice) -> str:
    return inv.currency_code
