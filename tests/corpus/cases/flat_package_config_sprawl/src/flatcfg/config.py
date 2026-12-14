import os


def load_api_key() -> str:
    return os.getenv("DEDICATED_API_KEY", "")
