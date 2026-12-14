from stage_b.consume import consume_quotes


def col(name: str):
    return name


def normalize_quotes(df):
    out = df.select(col("px").alias("price"), col("qty"), col("venue_code"))
    return consume_quotes(out)
