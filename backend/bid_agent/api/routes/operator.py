"""Personal-install operator choices: recovery targets and approval depth."""
from fastapi import APIRouter, Depends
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
    return operator_settings.load()


@router.put('/operator-settings')
def write_settings(body: OperatorUpdate, user: Principal = Depends(legacy_admin)):
    del user
    return operator_settings.update(body.model_dump())
