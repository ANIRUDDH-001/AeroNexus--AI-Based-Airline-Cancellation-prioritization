from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from aeronexus_core.contracts.types import AllocationUnitType

Station = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{3,4}$")]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=160)]
ClockMinute = Annotated[int, Field(ge=0, le=1440)]


class DecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    as_of_utc: AwareDatetime


class ForecastInput(DecisionInput):
    leg_ids: list[Identifier] = Field(min_length=1, max_length=40)
    use_inferred_tails: bool = False


class AllocationInput(DecisionInput):
    station: Station
    start_minute: ClockMinute
    end_minute: ClockMinute
    cut_target: int = Field(ge=0, le=3000)
    unit_type: AllocationUnitType = AllocationUnitType.CYCLE
    alternatives_mode: Literal["plans", "values", "allocations"] = "plans"
    tie_break: Literal["unit_id", "latest_departure_first"] = "unit_id"
    eligible_unit_ids: list[Identifier] | None = Field(default=None, max_length=3000)
    mandatory_unit_ids: list[Identifier] = Field(default_factory=list, max_length=300)
    excluded_unit_ids: list[Identifier] = Field(default_factory=list, max_length=300)
    cost_interpretation_id: str = Field(default="o1_cancel_family_v1", pattern=r"^o1_cancel_family_v1$")

    @model_validator(mode="after")
    def valid_window(self):
        if self.end_minute <= self.start_minute:
            raise ValueError("Window end must be after the start.")
        return self


class RecoveryInput(DecisionInput):
    station: Station
    start_minute: ClockMinute
    end_minute: ClockMinute

    @model_validator(mode="after")
    def valid_window(self):
        if self.end_minute <= self.start_minute:
            raise ValueError("Window end must be after the start.")
        return self
