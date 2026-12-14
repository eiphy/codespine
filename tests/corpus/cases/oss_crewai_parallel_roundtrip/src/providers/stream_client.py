def parse_stream_usage(raw_total: int, raw_prompt: int, raw_completion: int) -> dict[str, int]:
    usage_data = {
        "total_tokens": raw_total,
        "prompt_tokens": raw_prompt,
        "cached_prompt_tokens": 0,
        "completion_tokens": raw_completion,
        "successful_requests": 1,
    }
    return usage_data


def summarize_stream_usage(usage_data: dict[str, int]) -> int:
    return (
        usage_data["total_tokens"]
        + usage_data["prompt_tokens"]
        + usage_data["cached_prompt_tokens"]
        + usage_data["completion_tokens"]
        + usage_data["successful_requests"]
    )
