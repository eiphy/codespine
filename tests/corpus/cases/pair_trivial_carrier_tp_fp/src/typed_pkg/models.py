from dataclasses import dataclass


@dataclass
class RichPayload:
    trace_ref: str
    region: str
    payload_size: int
