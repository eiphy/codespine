from config.loader import SharedRuntimeCfg


def read_a(cfg: SharedRuntimeCfg) -> str:
    return f"{cfg.host}:{cfg.port}:{cfg.region}:{cfg.cluster}"


def read_a2(cfg: SharedRuntimeCfg) -> str:
    return f"{cfg.host}:{cfg.port}:{cfg.tls_enabled}"
