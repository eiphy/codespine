import os


def resolve_gateway_url() -> str:
    return os.getenv("LLM_ENDPOINT_URL", "https://primary.example/v1")
