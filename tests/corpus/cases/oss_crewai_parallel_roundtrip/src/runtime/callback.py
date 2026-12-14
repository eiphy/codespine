from metrics.usage import UsageMetrics
from runtime.accumulator import TokenAccumulator


def record_step(metrics: UsageMetrics, acc: TokenAccumulator) -> UsageMetrics:
    local = TokenAccumulator(
        total_tokens=metrics.total_tokens,
        prompt_tokens=metrics.prompt_tokens,
        cached_prompt_tokens=metrics.cached_prompt_tokens,
        completion_tokens=metrics.completion_tokens,
        successful_requests=acc.successful_requests + 1,
    )
    return local.to_usage_metrics()
