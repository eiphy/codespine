from pydantic import BaseModel


class UsageMetrics(BaseModel):
    total_tokens: int = 0
    prompt_tokens: int = 0
    cached_prompt_tokens: int = 0
    cache_creation_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    successful_requests: int = 0

    def add_usage(self, other: "UsageMetrics") -> None:
        self.total_tokens += other.total_tokens
        self.prompt_tokens += other.prompt_tokens
