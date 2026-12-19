from dataclasses import dataclass


@dataclass
class PoolConfig:
    max_conn: int
    timeout_sec: int


@dataclass
class DbConfig:
    host: str
    port: int
    pool: PoolConfig


@dataclass
class AppContext:
    env: str
    db: DbConfig
