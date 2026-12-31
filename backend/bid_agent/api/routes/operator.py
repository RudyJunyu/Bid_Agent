"""Operator choices: recovery targets and approval depth (validated fail-closed)."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from bid_agent.core.identity import Principal
from bid_agent.core.security import current_user, legacy_admin
from bid_agent.services import operator_settings

router = APIRouter(prefix='/v1', tags=['operator'])


class OperatorUpdate(BaseModel):
    rpo_hours: int = Field(default=24)
    rto_hours: int = Field(default=2)
    approval_levels: int = Field(default=1, ge=1, le=2)


@router.get('/operator-settings')
def read_settings(user: Principal = Depends(current_user)):
    del user
    try:
        return operator_settings.load()
    except operator_settings.OperatorSettingsError as exc:
        raise HTTPException(500, str(exc)) from exc


@router.put('/operator-settings')
def write_settings(body: OperatorUpdate, user: Principal = Depends(legacy_admin)):
    del user
    try:
        return operator_settings.update(body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except operator_settings.OperatorSettingsError as exc:
        raise HTTPException(500, str(exc)) from exc
