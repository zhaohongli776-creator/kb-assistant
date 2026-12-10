"""请求/响应模型（M1 的 D3：校验与状态码都从这里长出来）。"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from parsers import SUPPORTED_SUFFIXES

# 扩展名白名单只有一个来源：解析层支持的格式。两边各写一份的话，
# 迟早出现"能上传但解析不了"或者反过来的情况。
_SUFFIX_PATTERN = r"\.(" + "|".join(sorted(s.lstrip(".") for s in SUPPORTED_SUFFIXES)) + r")$"


class DocumentIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255, pattern=_SUFFIX_PATTERN)
    size_bytes: int = Field(ge=0, le=50 * 1024 * 1024, description="文件大小，上限 50MB")


class DocumentOut(BaseModel):
    id: int
    filename: str
    size_bytes: int
    status: str
    uploaded_at: datetime
    # 只在走 /documents/upload 时有值：磁盘上的真实文件名（带 uuid 前缀）。
    # 存文件名而不是完整路径，换存储目录时不用改数据。
    stored_path: str | None = None

    model_config = {"from_attributes": True}


class HealthOut(BaseModel):
    status: str
    db: str
