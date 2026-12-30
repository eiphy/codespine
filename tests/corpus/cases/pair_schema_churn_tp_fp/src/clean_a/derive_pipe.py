from clean_b.consume import consume_bars


def col(name: str):
    return name


def augment_bars(df):
    selected = df.select(col("px").alias("price"), "qty", "bar_id", "vol")
    renamed = selected.rename({"px": "price"})
    out = renamed.with_columns(col("vol").alias("vol_ma"))
    return consume_bars(out)
