from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Response from the application liveness endpoint."""

    status: Literal["ok"]
