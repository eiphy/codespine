from dataclasses import dataclass


@dataclass
class CoreSession:
    session_ref: str
    workspace: str
