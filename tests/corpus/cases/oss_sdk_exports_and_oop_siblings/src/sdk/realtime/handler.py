from sdk.realtime.events import RealtimeEvent


def read_event(ev: RealtimeEvent) -> str:
    return ev.channel_name
