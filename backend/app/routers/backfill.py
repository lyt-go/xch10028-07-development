"""回填流转专用接口：分格回填施工回执的显式流转与 SITE-0731 核查。

通用资源接口 ``/api/{module}`` 已覆盖同一服务的登记与动作分派；
本路由提供带结构化参数的流转端点，以及三项核查结论的只读汇总。
路径固定为 ``/api/backfill-flow/*``，在主应用中先于 ``/api/{module}``
动态路由注册，避免被通用详情路由抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi import Query

from app.services import service_for

router = APIRouter(prefix="/api/backfill-flow", tags=["回填流转"])


def _service():
    service = service_for("backfill_flow")
    if service is None:  # 理论上不会发生，注册表里固定存在
        raise RuntimeError("backfill_flow 服务未注册")
    return service


@router.get("/state")
def scenario_state(site_code: str = Query(default="SITE-0731")) -> dict[str, Any]:
    """返回场景全量快照：各类记录、空间重叠判定与逐部位核验。"""
    return _service().api_state(site_code)


@router.get("/verdict")
def verdict(site_code: str = Query(default="SITE-0731")) -> dict[str, Any]:
    """返回三项核查结论：北格中央能否单独签完、界沟由谁留查、两边复挖资格。"""
    return _service().api_verdict(site_code)


@router.post("/receipts")
def open_receipt(body: dict[str, Any]) -> dict[str, Any]:
    """开具（或复用）分格回填施工回执；start=true 时同时办理开始发掘。"""
    return _service().api_open_receipt(body or {})


@router.post("/backfill-records")
def supplement_backfill(body: dict[str, Any]) -> dict[str, Any]:
    """施工队用原提交号补发北格回填记录；同一原号重复提交幂等，不新增回填事实。"""
    return _service().api_supplement(body or {})


@router.post("/retention-notices")
def file_retention_notice(body: dict[str, Any]) -> dict[str, Any]:
    """补报保留通知；服务端按同遗址实际空间重叠计算受影响格与同号排除格。"""
    return _service().api_file_notice(body or {})


@router.post("/stop-orders")
def issue_stop_order(body: dict[str, Any]) -> dict[str, Any]:
    """给覆盖共用界沟的南格补报停令（前置：北格中部记录已完成；重叠校验）。"""
    return _service().api_issue_stop(body or {})


@router.post("/acceptances")
def process_acceptance(body: dict[str, Any]) -> dict[str, Any]:
    """用原施工号办理分格验收；按部位区分检测材料、获准签验范围与保留界沟。"""
    return _service().api_accept(body or {})
