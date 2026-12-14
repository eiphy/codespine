from pydantic import BaseModel

from planning.draft import PlanSpec


class TodoState(BaseModel):
    step_number: int
    step_summary: str
    step_label: str
    depends_on: list[str]
    planned_tool: str
    owner_lane: str
    item_uuid: str
    result_text: str


def from_spec(spec: PlanSpec, item_uuid: str) -> TodoState:
    return TodoState(
        step_number=spec.step_number,
        step_summary=spec.step_summary,
        step_label=spec.step_label,
        depends_on=spec.depends_on,
        planned_tool=spec.planned_tool,
        owner_lane=spec.owner_lane,
        item_uuid=item_uuid,
        result_text="",
    )
