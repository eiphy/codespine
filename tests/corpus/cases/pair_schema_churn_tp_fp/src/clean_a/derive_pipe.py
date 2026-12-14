from clean_b.consume import consume_bars


def col(name: str):
    return name


def augment_bars(df):
    out = df.with_columns(col("vol").alias("vol_ma")).select(col("bar_id"), col("vol"), col("vol_ma"))
    return consume_bars(out)
