from runtime_loader import RuntimeProfile


def format_target(prof: RuntimeProfile) -> str:
    return f"{prof.host}:{prof.port}/{prof.region}"
