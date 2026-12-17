import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from app.models.enums import DeliveryStatus
from app.services.events import EVENT_TYPES


class WebhookCreate(BaseModel):
    url: HttpUrl = Field(max_length=2000)
    events: list[str] = Field(min_length=1)

    @field_validator("url")
    @classmethod
    def no_credentials(cls, value: HttpUrl) -> HttpUrl:
        if value.username or value.password:
            raise ValueError("Put credentials in the receiver, not in the URL")
        return value

    @field_validator("events")
    @classmethod
    def known_events(cls, value: list[str]) -> list[str]:
        unknown = set(value) - set(EVENT_TYPES)
        if unknown:
            raise ValueError(f"Unknown events: {', '.join(sorted(unknown))}")
        return sorted(set(value))


class WebhookOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    url: str
    events: list[str]
    active: bool
    created_at: datetime


class WebhookCreated(WebhookOut):
    secret: str


class DeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event: str
    status: DeliveryStatus
    attempts: int
    response_status: int | None
    last_error: str | None
    payload: dict[str, Any]
    created_at: datetime
