from dataclasses import dataclass


@dataclass
class SecretCredential:
    cred_id: str
    issuer: str
    audience: str
