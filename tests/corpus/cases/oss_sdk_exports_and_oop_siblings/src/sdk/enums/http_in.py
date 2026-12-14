from enum import StrEnum


class ParamLocation(StrEnum):
    query = "query"
    header = "header"
    cookie = "cookie"
    path = "path"
