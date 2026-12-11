from typing import Annotated, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from app.service_schemas import ServiceCreate, ServiceRecord
from app.vehicle_schemas import validate_vehicle_id


CompletionObjectId = Annotated[int, Field(gt=0, le=2147483647)]
DUPLICATE_COMPLETION_DETAIL = "A selected schedule is already linked to this service."
COMPLETION_TARGET_NOT_FOUND = "Maintenance completion target not found."
COMPLETION_ID_ERROR = "Enter a completion ID from 1 through 2147483647 using digits without leading zeroes."


def _validate_completion_id(value: object) -> int:
    try:
        return validate_vehicle_id(value)
    except ValueError:
        raise ValueError(COMPLETION_ID_ERROR) from None


CompletionId = Annotated[int, BeforeValidator(_validate_completion_id, json_schema_input_type=str)]


class _CompletionModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class MaintenanceCompletionCreate(_CompletionModel):
    schedule_ids: Annotated[list[CompletionObjectId], Field(min_length=1)]
    service_record_id: CompletionObjectId | None = None
    service: ServiceCreate | None = None

    @field_validator("schedule_ids")
    @classmethod
    def require_distinct_schedules(cls, value: list[int]) -> list[int]:
        if len(value) != len(set(value)):
            raise ValueError("Select distinct maintenance schedules.")
        return value

    @model_validator(mode="after")
    def require_one_service_source(self) -> Self:
        sources = self.model_fields_set.intersection(("service_record_id", "service"))
        if len(sources) != 1 or (self.service_record_id is None and self.service is None):
            raise ValueError("Choose one saved service or provide one new service.")
        return self


class MaintenanceCompletion(_CompletionModel):
    id: CompletionObjectId
    schedule_id: CompletionObjectId
    service_record_id: CompletionObjectId


class MaintenanceCompletionResponse(_CompletionModel):
    service: ServiceRecord
    completions: Annotated[list[MaintenanceCompletion], Field(min_length=1)]


class MaintenanceCompletionRemovalResponse(_CompletionModel):
    id: CompletionObjectId
    deleted: Literal[True] = True
