def sink_beta(env: dict[str, object]) -> str:
    return f"{env['schema']}:{env['items']}:{env['result']}"
