"""Bid analysis views: scoring plan, qualification/rejection checklist, material gaps."""
from fastapi import APIRouter, Depends

from bid_agent.core.identity import Principal
from bid_agent.core.security import current_user
from bid_agent.services import bid_analysis

router = APIRouter(prefix='/v1', tags=['analysis'])


@router.get('/bid-versions/{bid_version_id}/scoring-analysis')
def get_scoring_analysis(bid_version_id: str, user: Principal = Depends(current_user)):
    return bid_analysis.scoring_analysis(bid_version_id, user)


@router.get('/bid-versions/{bid_version_id}/risk-checklist')
def get_risk_checklist(bid_version_id: str, user: Principal = Depends(current_user)):
    return bid_analysis.risk_checklist(bid_version_id, user)


@router.get('/bid-versions/{bid_version_id}/material-gaps')
def get_material_gaps(bid_version_id: str, user: Principal = Depends(current_user)):
    return bid_analysis.material_gaps(bid_version_id, user)