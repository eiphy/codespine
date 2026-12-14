import os


def probe_endpoint() -> str:
    return os.getenv("LLM_ENDPOINT_URL", "https://primary.example/v1")
