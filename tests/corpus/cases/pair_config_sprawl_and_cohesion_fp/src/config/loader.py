import os
from dataclasses import dataclass


@dataclass
class SharedRuntimeCfg:
    host: str
    port: int
    region: str
    cluster: str
    tls_enabled: bool
    read_timeout: float
    write_timeout: float
    pool_size: int
    log_level: str
    metrics_prefix: str
    retry_count: int
    backoff_sec: float
    tenant_key: str
    mode_flag: str


def load_runtime_cfg() -> SharedRuntimeCfg:
    level = os.getenv("APP_LOG_LEVEL", "INFO")
    return SharedRuntimeCfg(
        host="localhost",
        port=8080,
        region="sg",
        cluster="main",
        tls_enabled=True,
        read_timeout=5.0,
        write_timeout=5.0,
        pool_size=8,
        log_level=level,
        metrics_prefix="app",
        retry_count=2,
        backoff_sec=0.5,
        tenant_key="core",
        mode_flag="prod",
    )
