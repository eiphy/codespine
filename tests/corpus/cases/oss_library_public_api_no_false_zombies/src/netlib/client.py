from netlib.config import RequestOptions


def default_timeout(opts: RequestOptions) -> float:
    return opts.timeout_sec
