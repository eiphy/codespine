from orphan.state import OrphanState


def read_orphan(item: OrphanState) -> str:
    return item.note
