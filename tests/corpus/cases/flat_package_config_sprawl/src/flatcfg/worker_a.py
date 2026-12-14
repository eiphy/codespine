import os


def fetch_token_a() -> str:
    return os.getenv("FLAT_SHARED_TOKEN", "")
