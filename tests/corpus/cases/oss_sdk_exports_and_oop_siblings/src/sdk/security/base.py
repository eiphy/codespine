from abc import ABC, abstractmethod


class AuthScheme(ABC):
    @abstractmethod
    def header_name(self) -> str: ...
