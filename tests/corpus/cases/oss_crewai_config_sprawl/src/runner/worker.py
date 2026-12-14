import os


def resolve_worker_url() -> str:
    return os.getenv("LLM_ENDPOINT_URL", "https://legacy.example/v1")
