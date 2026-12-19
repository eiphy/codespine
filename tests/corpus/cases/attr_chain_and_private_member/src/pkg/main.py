from pkg.models import AppContext, DbConfig, PoolConfig
from pkg.reader import read_max_via_temp, read_timeout
from pkg.service import QueryService


def main() -> tuple[str, int, int, int]:
    pool = PoolConfig(max_conn=8, timeout_sec=30)
    db = DbConfig(host="localhost", port=5432, pool=pool)
    ctx = AppContext(env="prod", db=db)
    svc = QueryService(db)
    return (
        svc.db_host(),
        svc.max_connections(),
        read_timeout(ctx),
        read_max_via_temp(ctx),
    )


if __name__ == "__main__":
    _ = main()
