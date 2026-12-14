from transforms.features import enrich_frame


def score_frame(frame):
    enriched = enrich_frame(frame)
    return enriched.filter("trade_ts", "ts_copy", "volume")
