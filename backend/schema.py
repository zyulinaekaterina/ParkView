import re
from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field, SecretStr, StringConstraints, field_validator

SpotStatus = Literal["free", "occupied", "uncovered"]
Availability = Literal["live", "demo", "unavailable"]
RunMode = Literal["live", "demo", "off"]


class Spot(BaseModel):
    id: str
    label: str
    status: SpotStatus


class Camera(BaseModel):
    id: str
    name: str
    online: bool


class Occupancy(BaseModel):
    free: int
    total: int


class Parking(BaseModel):
    id: str
    name: str
    shortName: str
    address: str
    type: Literal["bc", "jk"]
    lat: float
    lng: float
    level: str
    hint: str
    occupancy: Occupancy
    cameras: list[Camera]
    rows: list[list[Spot]]
    entranceLabel: str
    showOnMap: bool
    availability: Availability
    updatedAt: float | None


class Health(BaseModel):
    status: Literal["ok"]
    mode: RunMode
    dataAvailable: bool


def phone_key(value: str) -> str | None:
    if not re.fullmatch(r"\+?[0-9 ()-]+", value):
        return None
    digits = re.sub(r"[^0-9]", "", value)
    if not value.startswith("+"):
        # The default region is Russia. A leading + always denotes an international number.
        if len(digits) == 10:
            return "7" + digits
        if len(digits) == 11 and digits.startswith("8"):
            return "7" + digits[1:]
    return digits if 7 <= len(digits) <= 15 else None


class RegisterRequest(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    email: Annotated[EmailStr, Field(max_length=254)]
    phone: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] = ""
    city: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    password: Annotated[SecretStr, Field(min_length=6, max_length=256)]

    @field_validator("email", mode="before")
    @classmethod
    def email_address_only(cls, value: object) -> object:
        if isinstance(value, str) and ("<" in value or ">" in value):
            raise ValueError("Expected an email address without a display name")
        return value

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        if value and phone_key(value) is None:
            raise ValueError("Invalid phone number")
        return value


class LoginRequest(BaseModel):
    login: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=254)]
    password: Annotated[SecretStr, Field(min_length=1, max_length=256)]


class User(BaseModel):
    id: str
    name: str
    email: str
    phone: str
    city: str


class AccountError(BaseModel):
    detail: str
