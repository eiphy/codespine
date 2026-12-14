from enum import Enum


class HeaderLocation(str, Enum):
    query = "query"
    header = "header"
    cookie = "cookie"
    path = "path"
