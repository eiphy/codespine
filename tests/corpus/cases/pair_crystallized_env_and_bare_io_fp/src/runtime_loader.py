import os
from dataclasses import dataclass


@dataclass(frozen=True)
class RuntimeProfile:
    host: str
    port: int
    region: str


def load_runtime_profile() -> RuntimeProfile:
    return RuntimeProfile(
        host=os.getenv("RUNTIME_HOST", "localhost"),
        port=int(os.getenv("RUNTIME_PORT", "8080")),
        region=os.getenv("RUNTIME_REGION", "eu-west"),
    )
