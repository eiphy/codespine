from config.loader import SharedRuntimeCfg


def read_b(cfg: SharedRuntimeCfg) -> str:
    return f"{cfg.host}:{cfg.port}:{cfg.region}:{cfg.log_level}"


def read_b2(cfg: SharedRuntimeCfg) -> str:
    return f"{cfg.host}:{cfg.port}:{cfg.read_timeout}"
