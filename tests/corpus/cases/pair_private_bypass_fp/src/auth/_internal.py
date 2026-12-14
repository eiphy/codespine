from dataclasses import dataclass


@dataclass
class LedgerToken:
    token_ref: str
    issuer: str
    scope: str
