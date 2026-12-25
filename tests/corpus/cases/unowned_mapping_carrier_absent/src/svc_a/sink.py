def sink_alpha(env: dict[str, object]) -> str:
    return f"{env['schema']}:{env['ok']}:{env['result']}"


def relay_token(box: dict[str, str]) -> str:
    return read_token(box)


def read_token(box: dict[str, str]) -> str:
    return box["tok"]


def sink_write_only(stats: dict[str, int]) -> None:
    _ = stats
