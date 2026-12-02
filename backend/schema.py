from typing import Literal
from pydantic import BaseModel

SpotStatus = Literal["free", "occupied", "uncovered"]
Availability = Literal["live", "demo", "unavailable"]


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
    updatedAt: float | None = None
