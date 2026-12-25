import yaml


def parse_named_yaml(raw: str) -> dict:
    return yaml.safe_load(raw)
