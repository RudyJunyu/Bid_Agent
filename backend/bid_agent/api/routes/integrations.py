"""External integration status APIs (MinerU). Writes data-dir overrides, never .env."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from bid_agent.core.identity import Principal
from bid_agent.core.security import current_user
from bid_agent.services import mineru_config

router = APIRouter(prefix='/v1/integrations', tags=['integrations'])


class MinerUOverride(BaseModel):
    token: str | None = Field(default=None, max_length=512)
    timeout: int | None = Field(default=None, ge=5, le=600)


@router.get('/mineru')
def mineru_status(user: Principal = Depends(current_user)):
    _ = user
    return mineru_config.get_public_config()


@router.put('/mineru')
def mineru_override(body: MinerUOverride, user: Principal = Depends(current_user)):
    if not user.is_admin:
        raise HTTPException(403, '仅管理员可设置 MinerU 持久化覆盖（写入数据目录，重启后仍生效）')
    return mineru_config.set_runtime_override(token=body.token, timeout=body.timeout)


@router.delete('/mineru')
def mineru_clear(user: Principal = Depends(current_user)):
    if not user.is_admin:
        raise HTTPException(403, '仅管理员可清除 MinerU 持久化覆盖')
    return mineru_config.clear_runtime_override()


@router.post('/mineru/test')
def mineru_test(user: Principal = Depends(current_user)):
    # Triggers an outbound HTTPS call carrying the real MINERU token and consumes
    # remote quota: restrict to administrators, never viewers.
    if not user.is_admin:
        raise HTTPException(403, '仅管理员可测试 MinerU 连接')
    return mineru_config.test_connection()
