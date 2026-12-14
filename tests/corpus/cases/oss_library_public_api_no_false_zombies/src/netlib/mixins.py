class SessionMixin:
    prefix: str

    def build_url(self, suffix: str) -> str:
        return f"{self.prefix}/{suffix}"
