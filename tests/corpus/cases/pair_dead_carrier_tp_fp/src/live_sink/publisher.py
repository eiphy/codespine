def publish_bundle(title: str, artifacts) -> int:
    total = 0
    for key, _val in artifacts.items():
        total += len(key)
    return total + len(title)
