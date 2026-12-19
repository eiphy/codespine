from pkg.models import AppContext


def read_timeout(ctx: AppContext) -> int:
    return ctx.db.pool.timeout_sec


def read_max_via_temp(ctx: AppContext) -> int:
    pool = ctx.db.pool
    return pool.max_conn
