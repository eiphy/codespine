from dataclasses import dataclass


@dataclass(frozen=True)
class RequestOptions:
    timeout_sec: float
    follow_redirects: bool
    verify_tls: bool


@dataclass(frozen=True)
class TransportLimits:
    max_connections: int
    max_keepalive: int
    keepalive_expiry: float
