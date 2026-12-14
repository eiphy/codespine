from config.loader import SharedRuntimeCfg


def read_c(cfg: SharedRuntimeCfg) -> str:
    return f"{cfg.host}:{cfg.port}:{cfg.region}:{cfg.pool_size}"


def read_c2(cfg: SharedRuntimeCfg) -> str:
    return f"{cfg.host}:{cfg.port}:{cfg.retry_count}"
