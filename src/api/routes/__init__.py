"""Consolidated FastAPI router registry covering the 3 core application planes."""

from __future__ import annotations

from fastapi import APIRouter

from api.routes.agent import ROUTERS as AGENT_ROUTERS
from api.routes.data import ROUTERS as DATA_ROUTERS
from api.routes.simulation import ROUTERS as SIMULATION_ROUTERS

ALL_ROUTERS: tuple[APIRouter, ...] = (
    *DATA_ROUTERS,
    *SIMULATION_ROUTERS,
    *AGENT_ROUTERS,
)

__all__ = ["ALL_ROUTERS"]
