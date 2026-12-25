from dataclasses import dataclass


@dataclass(frozen=True)
class DispatchJob:
    dispatch_id: str
    route_key: str
    carrier_code: str
    priority_rank: int
    region_code: str


def create_dispatch(
    dispatch_id: str,
    route_key: str,
    carrier_code: str,
    priority_rank: int,
    region_code: str,
) -> DispatchJob:
    return DispatchJob(
        dispatch_id=dispatch_id,
        route_key=route_key,
        carrier_code=carrier_code,
        priority_rank=priority_rank,
        region_code=region_code,
    )
