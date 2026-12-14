from dead_sink.consumer import drop_stats


def build_dead_stats() -> None:
    stats = {"hits": 1, "misses": 2, "ratio": 3}
    drop_stats(stats)
