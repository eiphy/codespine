def col(name: str):
    return name


def enrich_frame(frame):
    step = frame.with_columns(col("close").alias("close_ma"))
    return step.select(col("trade_ts"), col("trade_ts").alias("ts_copy"), col("volume"))
