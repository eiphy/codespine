def consume_bars(df):
    return df.filter("bar_id", "vol", "vol_ma")
