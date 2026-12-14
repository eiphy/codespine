from pydantic import BaseModel

from execution.state import TodoState


class StepExecutionOutcome(BaseModel):
    step_number: int
    step_summary: str
    step_label: str
    depends_on: list[str]
    executed_tool: str
    owner_lane: str
    result_text: str


def to_outcome(item: TodoState) -> StepExecutionOutcome:
    return StepExecutionOutcome(
        step_number=item.step_number,
        step_summary=item.step_summary,
        step_label=item.step_label,
        depends_on=item.depends_on,
        executed_tool=item.planned_tool,
        owner_lane=item.owner_lane,
        result_text=item.result_text,
    )
