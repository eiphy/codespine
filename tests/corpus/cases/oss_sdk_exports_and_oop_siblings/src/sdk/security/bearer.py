from dataclasses import dataclass

from sdk.security.base import AuthScheme


@dataclass
class BearerAuth(AuthScheme):
    scheme_label: str
    description: str
    auto_error: bool
    realm: str

    def header_name(self) -> str:
        return self.scheme_label
