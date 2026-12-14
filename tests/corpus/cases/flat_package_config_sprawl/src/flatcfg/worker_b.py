import os


def fetch_token_b() -> str:
    return os.getenv("FLAT_SHARED_TOKEN", "")
