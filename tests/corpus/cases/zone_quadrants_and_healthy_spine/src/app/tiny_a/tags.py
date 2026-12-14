from dataclasses import dataclass


@dataclass(frozen=True)
class MinorTag:
    tag_key: str
    tag_value: str
