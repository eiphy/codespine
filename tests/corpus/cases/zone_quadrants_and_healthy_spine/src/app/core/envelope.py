from dataclasses import dataclass


@dataclass(frozen=True)
class CoreEnvelope:
    envelope_id: str
    tenant_code: str
    payload_kind: str


@dataclass(frozen=True)
class ShadowedInvoice:
    invoice_no: str
    account_ref: str
    currency_code: str
    amount_minor: int


@dataclass(frozen=True)
class DeadContract:
    obsolete_code: str
    retired_year: int
