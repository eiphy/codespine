from dataclasses import dataclass


@dataclass
class CsvPluginSpec:
    delimiter: str
    header_row: int
    encoding: str


def build_spec() -> CsvPluginSpec:
    return CsvPluginSpec(delimiter=",", header_row=0, encoding="utf-8")
