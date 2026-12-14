from dataclasses import dataclass


@dataclass
class OrphanState:
    orphan_ref: str
    note: str
