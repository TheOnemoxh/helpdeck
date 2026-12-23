import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from app.models.enums import DeliveryStatus
from app.services.events import EVENT_TYPES


def _no_credentials(value: HttpUrl | None) -> HttpUrl | None:
    if value is not None and (value.username or value.password):
        raise ValueError("Put credentials in the receiver, not in the URL")
    return value


def _known_events(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    unknown = set(value) - set(EVENT_TYPES)
    if unknown:
        raise ValueError(f"Unknown events: {', '.join(sorted(unknown))}")
    return sorted(set(value))


class WebhookCreate(BaseModel):
    url: HttpUrl = Field(max_length=2000)
    events: list[str] = Field(min_length=1)

    _url = field_validator("url")(_no_credentials)
    _events = field_validator("events")(_known_events)


class WebhookUpdate(BaseModel):
    url: HttpUrl | None = Field(default=None, max_length=2000)
    events: list[str] | None = Field(default=None, min_length=1)
    active: bool | None = None

    _url = field_validator("url")(_no_credentials)
    _events = field_validator("events")(_known_events)


class WebhookSecret(BaseModel):
    secret: str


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
