from pydantic import BaseModel


class PlanSpec(BaseModel):
    step_number: int
    step_summary: str
    step_label: str
    depends_on: list[str]
    planned_tool: str
    owner_lane: str
