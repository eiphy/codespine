from dataclasses import dataclass


@dataclass
class ActiveRecord:
    record_ref: str
    title: str


@dataclass
class StaleSnapshot:
    snapshot_ref: str
    legacy_flag: bool


class AccountService:
    endpoint: str

    def ping(self) -> str:
        return self.endpoint
