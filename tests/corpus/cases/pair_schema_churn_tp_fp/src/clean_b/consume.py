def consume_bars(df):
    return df.filter("bar_id", "price", "qty", "vol", "vol_ma")
