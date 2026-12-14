from dataclasses import dataclass


@dataclass
class RealtimeEvent:
    event_id: str
    channel_name: str
