from live_sink.publisher import publish_bundle


def build_live_manifest() -> int:
    bundle = {"chart_alpha": 1, "chart_beta": 2, "chart_gamma": 3}
    return publish_bundle("summary", bundle)
