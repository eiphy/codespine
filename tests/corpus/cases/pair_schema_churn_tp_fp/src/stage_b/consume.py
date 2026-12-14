def consume_quotes(df):
    return df.filter("price", "qty", "venue_code")
