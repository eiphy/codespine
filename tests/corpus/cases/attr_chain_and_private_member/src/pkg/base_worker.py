from pkg.models import DbConfig


class BaseWorker:
    def __init__(self, cfg: DbConfig) -> None:
        self._cfg = cfg
