"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    # 领域动作的结构化附加结果（幂等标记、计数、范围核验明细等），
    # 既有调用方只读取 ok/message/entry，不受影响。
    data: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
    # 领域动作的可选结构化参数（如回执号、签验范围、责任班组）；
    # 既有模块与前端只传 action，不受影响。
    params: dict[str, Any] | None = None
