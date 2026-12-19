from pkg.base_worker import BaseWorker


class QueryService(BaseWorker):
    def db_host(self) -> str:
        return self._cfg.host

    def max_connections(self) -> int:
        return self._cfg.pool.max_conn
