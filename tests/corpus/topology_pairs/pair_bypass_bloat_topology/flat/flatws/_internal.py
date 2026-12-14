from dataclasses import dataclass


@dataclass
class SecretToken:
    token_id: str
    issuer: str
    scope: str
