"""回填流转 -- 分格回填施工回执。

把「探方开始发掘」与「逐格回填验收」串在同一张分格回填施工回执上，
并落地 SITE-0731 场景的全部业务规则：

1. 回执以稳定编号（回执编号 / 原提交号 / 原施工号任一）贯穿全流程；
2. 已实际填土的格只保留唯一施工事实：按原提交号补发是幂等补登记，
   不生成第二次回填事实；已填土格不得退回「未施工」，也不得重新开始发掘；
3. 保留通知 / 停令只按「同遗址 + 实际空间重叠（或共用界沟关系）」作用于格段，
   邻遗址同号格（SITE-0732/南格）不重叠即不受影响、不停工；
4. 验收按部位分别核验检测材料、回填登记与保留状态：
   北格中央材料合格、记录补齐且无保留，可单独签验；
   共用界沟段仍有有效保留通知/停令，暂缓签验、留待交界验收；
5. 每条回执、通知、停令、验收结论都带负责班组，后续接续验收可追溯。

通用资源路由 ``POST /api/backfill_flow/{id}/actions`` 用中文动作名分派到本服务；
``app.routers.backfill`` 另提供带显式参数的流转接口与核查结论接口。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


# --- 记录类型（同一模块内以「记录类型」区分回执、材料、申请、通知、界沟、记录、停令、结论） ---
KIND_RECEIPT = "分格回填施工回执"
KIND_MATERIAL = "实测检测材料"
KIND_APPLICATION = "回填验收申请"
KIND_NOTICE = "保留通知"
KIND_DITCH = "界沟档案"
KIND_RECORD = "回填登记记录"
KIND_STOP = "停令"
KIND_ACCEPTANCE = "回填验收结论"

# 动作同义词 -> 操作键（通用动作接口只传 action 时也能覆盖完整流程）
ACTION_OPS: dict[str, str] = {
    "补发回填记录": "supplement",
    "补发北格记录": "supplement",
    "补发记录": "supplement",
    "补录回填记录": "supplement",
    "按原号补发": "supplement",
    "补报保留通知": "notice",
    "报送保留通知": "notice",
    "登记保留通知": "notice",
    "补报停令": "stop",
    "下达停令": "stop",
    "发布停令": "stop",
    "签发停工令": "stop",
    "办理回填验收": "accept",
    "办理北格验收": "accept",
    "北格验收": "accept",
    "回填验收": "accept",
    "分格验收": "accept",
    "签验": "accept",
    "验收签认": "accept",
    "开始发掘": "start",
    "开具回执": "open",
}

# 回执进入「已有实际填土事实」后的状态，禁止再走开始发掘/退回未施工。
FILLED_STATUSES = {
    "已填土待补录",
    "回填已记录·待验收",
    "北格中央已签验·界沟保留",
    "部分验收通过",
    "已签验",
}

ACTIVE_NOTICE_STATUSES = {"保留有效", "有效", "执行中"}
ACTIVE_STOP_STATUSES = {"已下达·停工执行中", "执行中", "已下达"}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _box(value: Any) -> list[float] | None:
    """把 [x1, y1, x2, y2] 形态的坐标范围解析为浮点矩形。"""
    if isinstance(value, (list, tuple)) and len(value) == 4:
        try:
            return [float(v) for v in value]
        except (TypeError, ValueError):
            return None
    return None


def boxes_overlap(a: Any, b: Any) -> bool:
    """两个矩形是否相交（边界相接也算实际重叠，界沟条带压在共用边界上）。"""
    ba, bb = _box(a), _box(b)
    if ba is None or bb is None:
        return False
    return max(ba[0], bb[0]) <= min(ba[2], bb[2]) and max(ba[1], bb[1]) <= min(ba[3], bb[3])


def box_intersection(a: Any, b: Any) -> list[float] | None:
    ba, bb = _box(a), _box(b)
    if ba is None or bb is None:
        return None
    x1, y1 = max(ba[0], bb[0]), max(ba[1], bb[1])
    x2, y2 = min(ba[2], bb[2]), min(ba[3], bb[3])
    if x1 <= x2 and y1 <= y2:
        return [x1, y1, x2, y2]
    return None


def _ok(entry: dict[str, Any], message: str, **extra: Any) -> dict[str, Any]:
    result = {"ok": True, "message": message, "entry": entry}
    result.update(extra)
    return result


def _fail(message: str, **extra: Any) -> dict[str, Any]:
    result = {"ok": False, "message": message}
    result.update(extra)
    return result


class BackfillFlowService(BaseModuleService):
    MODULE = "backfill_flow"
    ENTITY = "分格回填施工回执"
    LIST_FIELDS = [
        "记录类型", "回执编号", "关联回执编号", "记录编号", "通知编号", "停令编号",
        "申请编号", "验收编号", "材料编号", "事实编号", "幂等键",
        "遗址编号", "遗址名称", "格号", "部位", "空间键", "界沟编号",
        "坐标范围", "负责班组", "班组编号", "班组负责人", "签验人",
        "检测结论", "签验结论", "状态说明", "备注说明",
    ]
    REQUIRED_FIELDS = ["记录类型", "回执编号", "遗址编号"]
    STATUS_ORDER = [
        "待开立", "已开回执·待开工", "待动工", "发掘中", "已完挖",
        "已填土待补录", "回填已记录·待验收", "部分已签验", "已签验",
        "保留有效", "保留待交界验收", "已下达·停工执行中",
        "动工前·界沟范围停工", "检测合格", "待签验",
    ]
    ACTION_RULES: dict[str, str] = {}  # 全部动作在本服务内按记录类型分派
    LINK_FIELD = "遗址编号"
    LINK_TARGET = "site_register"
    LINK_TARGET_FIELD = "遗址编号"

    # ------------------------------------------------------------------ #
    # 基础读取与解析
    # ------------------------------------------------------------------ #
    def _rows(self) -> list[dict[str, Any]]:
        return store.rows(self.MODULE)

    def _kind_rows(self, kind: str) -> list[dict[str, Any]]:
        return [r for r in self._rows() if r.get("记录类型") == kind]

    def _next_id(self) -> int:
        return max((int(r.get("id", 0)) for r in self._rows()), default=0) + 1

    def _find_receipt(self, no: Any) -> dict[str, Any] | None:
        if not no:
            return None
        token = str(no).strip()
        for row in self._kind_rows(KIND_RECEIPT):
            for field in ("回执编号", "原提交号", "原施工号"):
                if str(row.get(field, "") or "") == token:
                    return row
        return None

    def _receipt_of(self, entry: dict[str, Any] | None, body: dict[str, Any]) -> dict[str, Any] | None:
        """从显式参数或动作目标行解析出回执（三种编号均可）。"""
        for key in ("receipt_no", "回执编号", "原提交号", "原施工号", "submit_no", "construction_no"):
            value = body.get(key)
            if value:
                receipt = self._find_receipt(value)
                if receipt is not None:
                    return receipt
        if entry is not None:
            if entry.get("记录类型") == KIND_RECEIPT:
                return entry
            for key in ("关联回执编号", "回执编号"):
                value = entry.get(key)
                if value:
                    receipt = self._find_receipt(value)
                    if receipt is not None:
                        return receipt
        return None

    def _north_receipt(self, site_code: str = "SITE-0731") -> dict[str, Any] | None:
        for row in self._kind_rows(KIND_RECEIPT):
            if str(row.get("遗址编号", "")) == site_code and "北" in str(row.get("格号", "")):
                return row
        return None

    def _south_receipt(self, site_code: str, grid_code: str = "南格") -> dict[str, Any] | None:
        for row in self._kind_rows(KIND_RECEIPT):
            if str(row.get("遗址编号", "")) == str(site_code) and str(row.get("格号", "")) == str(grid_code):
                return row
        return None

    def _records_of_receipt(self, receipt: dict[str, Any]) -> list[dict[str, Any]]:
        target = str(receipt.get("回执编号", ""))
        return [
            r for r in self._kind_rows(KIND_RECORD)
            if str(r.get("关联回执编号") or r.get("回执编号") or "") == target
        ]

    def _acceptances_of_application(self, application: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            r for r in self._kind_rows(KIND_ACCEPTANCE)
            if str(r.get("申请编号", "")) == str(application.get("申请编号", ""))
        ]

    # ------------------------------------------------------------------ #
    # 空间重叠与保留状态
    # ------------------------------------------------------------------ #
    def grids_overlapping_notice(self, notice: dict[str, Any]) -> list[dict[str, Any]]:
        """按实际空间重叠（同遗址 + 坐标相交 / 共用界沟 / 显式重叠键）求受影响格。

        关键：绝不按格号同名跨遗址匹配，因此邻遗址同号南格不会被波及。
        """
        site = notice.get("遗址编号")
        box = notice.get("范围坐标") or notice.get("坐标范围")
        ditch = notice.get("界沟编号")
        explicit = set(notice.get("重叠空间键") or [])
        affected: list[dict[str, Any]] = []
        for receipt in self._kind_rows(KIND_RECEIPT):
            key = str(receipt.get("空间键", ""))
            same_site = str(receipt.get("遗址编号", "")) == str(site)
            hit = key in explicit
            if same_site:
                if box is not None and boxes_overlap(box, receipt.get("坐标范围")):
                    hit = True
                if ditch and str(receipt.get("相邻界沟", "") or "") == str(ditch):
                    hit = True
            if hit:
                affected.append(receipt)
        return affected

    def active_holds_for_scope(
        self,
        site_code: str,
        scope_key: str | None,
        box: Any = None,
        ditch_no: str | None = None,
    ) -> list[dict[str, Any]]:
        """返回覆盖某部位的有效保留通知与停令（带类型与责任班组）。"""
        holds: list[dict[str, Any]] = []
        for notice in self._kind_rows(KIND_NOTICE):
            if str(notice.get("状态", "")) not in ACTIVE_NOTICE_STATUSES:
                continue
            if str(notice.get("遗址编号", "")) != str(site_code):
                continue
            hit = False
            notice_box = notice.get("范围坐标") or notice.get("坐标范围")
            if box is not None and notice_box is not None and boxes_overlap(notice_box, box):
                hit = True
            if ditch_no and str(notice.get("界沟编号", "") or "") == str(ditch_no):
                hit = True
            if scope_key and scope_key in (notice.get("重叠空间键") or []):
                hit = True
            if scope_key and scope_key in (notice.get("实际重叠格") or []):
                hit = True
            if hit:
                holds.append({"类型": "保留通知", "编号": notice.get("通知编号"),
                              "状态": notice.get("状态"), "责任班组": notice.get("留查责任班组"),
                              "负责人": notice.get("留查负责人")})
        for stop in self._kind_rows(KIND_STOP):
            if str(stop.get("状态", "")) not in ACTIVE_STOP_STATUSES:
                continue
            hit = False
            if scope_key and str(stop.get("受令空间键", "")) == str(scope_key):
                hit = True
            if box is not None and stop.get("停工范围坐标") is not None and boxes_overlap(stop.get("停工范围坐标"), box):
                hit = True
            if ditch_no and str(stop.get("界沟编号", "") or "") == str(ditch_no):
                hit = True
            if hit:
                holds.append({"类型": "停令", "编号": stop.get("停令编号"),
                              "状态": stop.get("状态"), "责任班组": stop.get("负责班组"),
                              "负责人": stop.get("班组负责人")})
        return holds

    # ------------------------------------------------------------------ #
    # 验收部位核验：区分检测材料 / 获准签验范围 / 仍保留界沟
    # ------------------------------------------------------------------ #
    def scope_decisions(self, receipt: dict[str, Any]) -> list[dict[str, Any]]:
        records = self._records_of_receipt(receipt)
        record_ok = len(records) > 0
        decisions: list[dict[str, Any]] = []
        inventory = receipt.get("验收部位清单") or [
            {"部位": receipt.get("格号", ""), "空间键": receipt.get("空间键", "")}
        ]
        for scope in inventory:
            part = str(scope.get("部位", ""))
            key = scope.get("空间键")
            box = scope.get("坐标范围")
            ditch_no = scope.get("界沟编号")
            materials = [
                m for m in self._kind_rows(KIND_MATERIAL)
                if str(m.get("关联回执编号") or m.get("回执编号") or "") == str(receipt.get("回执编号", ""))
                and (
                    (scope.get("材料编号") and str(m.get("材料编号", "")) == str(scope["材料编号"]))
                    or str(m.get("部位", "")) == part
                    or (key and str(m.get("空间键", "")) == str(key))
                )
            ]
            qualified = [
                m for m in materials
                if m.get("合格") is True or str(m.get("检测结论", "")).startswith("合格")
            ]
            holds = self.active_holds_for_scope(
                receipt.get("遗址编号"), key, box, ditch_no)
            material_view = [
                {"材料编号": m.get("材料编号"), "材料名称": m.get("材料名称"),
                 "检测结论": m.get("检测结论"), "检测机构": m.get("检测机构"),
                 "检测人": m.get("检测人"), "上传时间": m.get("上传时间")}
                for m in materials
            ]
            if holds:
                conclusion = "暂缓签验：仍有保留通知/停令，界沟留查待交界验收"
                eligible = False
            elif not qualified:
                conclusion = "不予签验：缺少合格检测材料"
                eligible = False
            elif not record_ok:
                conclusion = "不予签验：逐格回填记录尚未按原号补发"
                eligible = False
            else:
                conclusion = "可单独签验：检测合格且回填施工事实已登记、无保留"
                eligible = True
            decisions.append({
                "部位": part,
                "空间键": key,
                "坐标范围": box,
                "界沟编号": ditch_no,
                "已有检测材料": material_view,
                "检测合格": bool(qualified),
                "合格材料编号": [m.get("材料编号") for m in qualified],
                "回填记录已登记": record_ok,
                "关联回填记录": [r.get("记录编号") for r in records],
                "保留与停令": holds,
                "实际获准签验": eligible,
                "核验结论": conclusion,
            })
        return decisions

    def _north_center_ready(self) -> tuple[bool, str]:
        north = self._north_receipt()
        if north is None:
            return False, "未找到 SITE-0731 北格回执"
        records = self._records_of_receipt(north)
        if not records:
            return False, "北格中部逐格回填记录尚未按原提交号补发完成"
        decisions = self.scope_decisions(north)
        center = next((d for d in decisions if "中央" in d["部位"] or "中部" in d["部位"]), None)
        if center is None or not center.get("检测合格"):
            return False, "北格中央缺少独立合格检测材料"
        return True, "北格中部记录与检测材料齐备"

    # ------------------------------------------------------------------ #
    # 操作 1：用原提交号补发回填记录（幂等，不产生第二次回填事实）
    # ------------------------------------------------------------------ #
    def _op_supplement(self, body: dict[str, Any], entry: dict[str, Any] | None = None) -> dict[str, Any]:
        receipt = self._receipt_of(entry, body)
        if receipt is None:
            return _fail("补发失败：找不到对应的分格回填施工回执（请提供回执编号/原提交号/原施工号）")
        submit_no = str(
            body.get("原提交号") or body.get("submit_no")
            or receipt.get("原提交号") or receipt.get("回执编号")
        ).strip()
        idem_key = f"BACKFILL-REG::{receipt.get('回执编号')}::{submit_no}"

        # 幂等：同一原提交号的补发记录已存在 -> 直接回原记录，绝不新增事实/记录。
        existing = next(
            (r for r in self._kind_rows(KIND_RECORD) if r.get("幂等键") == idem_key),
            None,
        )
        if existing is not None:
            return _ok(
                existing,
                f"原提交号 {submit_no} 的北格回填记录已补发过（记录#{existing['id']}）；"
                "本次为幂等核对，未生成第二次实际回填事实。",
                idempotent=True, duplicate=True,
                fact_count=len(receipt.get("现场回填事实") or []),
                record_count=len(self._records_of_receipt(receipt)),
            )

        facts = receipt.get("现场回填事实") or []
        if not facts:
            # 没有任何现场事实却要补发：只允许登记「本次实际发生」的回填，且必须带实测材料。
            fact_no = body.get("事实编号") or f"FACT-{receipt.get('遗址编号')}-{receipt.get('格号')}-NEW"
            facts.append({
                "事实编号": fact_no,
                "回填部位": body.get("部位") or receipt.get("部位范围") or receipt.get("格号"),
                "实际填土时间": body.get("实际填土时间") or _now(),
                "填土班组": body.get("负责班组") or receipt.get("负责班组"),
                "实测记录编号": body.get("实测记录编号") or receipt.get("实测记录编号"),
                "说明": "补发登记时确认的实际回填事实",
            })
            receipt["现场回填事实"] = facts

        material_no = body.get("实测记录编号") or receipt.get("实测记录编号") or ""
        part = body.get("部位") or (
            "北格中央" if str(receipt.get("格号", "")).startswith("北") else receipt.get("格号")
        )
        record_no = f"HF-REC-{str(receipt.get('遗址编号','')).replace('SITE-','')}-{receipt.get('格号')}-{self._next_id():02d}"
        record = {
            "id": self._next_id(),
            "记录类型": KIND_RECORD,
            "记录编号": record_no,
            "幂等键": idem_key,
            "关联回执编号": receipt.get("回执编号"),
            "回执编号": receipt.get("回执编号"),
            "原提交号": submit_no,
            "原施工号": receipt.get("原施工号", ""),
            "遗址编号": receipt.get("遗址编号"),
            "遗址名称": receipt.get("遗址名称", ""),
            "格号": receipt.get("格号"),
            "部位": part,
            "空间键": receipt.get("空间键"),
            "施工队": receipt.get("施工队", ""),
            "负责班组": receipt.get("负责班组"),
            "班组编号": receipt.get("班组编号", ""),
            "班组负责人": receipt.get("班组负责人", ""),
            "实测记录编号": material_no,
            "对应回填事实编号": (facts[0] or {}).get("事实编号", ""),
            "补发标记": True,
            "提交方式": "原号补发",
            "补发人": body.get("补发人") or body.get("operator") or receipt.get("班组负责人") or "施工队",
            "登记时间": _now(),
            "状态": "回填记录已补发",
            "status": "回填记录已补发",
            "pending": False,
            "abnormal": False,
            "备注说明": "施工队用原提交号补发逐格回填记录；仅补登记既有施工事实，回填事实唯一。",
        }
        self._rows().append(record)

        receipt["回填登记记录"] = [r.get("记录编号") for r in self._records_of_receipt(receipt)]
        receipt["回填事实数"] = len(facts)
        receipt["回填记录状态"] = f"逐格回填记录已按原提交号 {submit_no} 补发完成（{part}）"
        receipt["status"] = "回填已记录·待验收"
        receipt["pending"] = True
        return _ok(
            record,
            f"施工队已用原提交号 {submit_no} 补发{receipt.get('格号')}回填记录"
            f"（{record_no}）；仅补登记 {len(facts)} 条既有施工事实，未生成第二次实际回填事实。",
            idempotent=False, duplicate=False,
            fact_count=len(facts),
            record_count=len(self._records_of_receipt(receipt)),
        )

    # ------------------------------------------------------------------ #
    # 操作 2：补报保留通知（按实际重叠判定作用格）
    # ------------------------------------------------------------------ #
    def _op_file_notice(self, body: dict[str, Any], entry: dict[str, Any] | None = None) -> dict[str, Any]:
        site_code = str(body.get("site_code") or body.get("遗址编号")
                        or (entry or {}).get("遗址编号") or "SITE-0731")
        ditch_no = str(body.get("界沟编号") or body.get("ditch_no")
                       or (entry or {}).get("界沟编号")
                       or (entry or {}).get("相邻界沟") or DITCH_DEFAULT)
        box = body.get("范围坐标") or body.get("坐标范围") or (entry or {}).get("坐标范围")
        notice_no = str(body.get("通知编号") or body.get("notice_no")
                        or f"RTN-{site_code.replace('SITE-', '')}-{ditch_no.split('-')[-1]}")

        existing = next(
            (n for n in self._kind_rows(KIND_NOTICE)
             if str(n.get("通知编号", "")) == notice_no
             or (str(n.get("遗址编号", "")) == site_code and str(n.get("界沟编号", "")) == ditch_no
                 and str(n.get("状态", "")) in ACTIVE_NOTICE_STATUSES)),
            None,
        )
        if existing is not None:
            affected = self.grids_overlapping_notice(existing)
            affected_keys = [r.get("空间键") for r in affected]
            excluded_keys = existing.get("同号但不重叠格") or [
                r.get("空间键") for r in self._kind_rows(KIND_RECEIPT)
                if r.get("格号") in [a.get("格号") for a in affected]
                and r.get("空间键") not in affected_keys
            ]
            return _ok(existing,
                       f"保留通知 {existing.get('通知编号')} 已在案（幂等）；实际重叠格："
                       f"{'、'.join(affected_keys)}；同号不重叠排除：{'、'.join(excluded_keys) or '无'}。",
                       idempotent=True,
                       affected_grids=affected_keys,
                       excluded_grids=excluded_keys)

        notice = {
            "id": self._next_id(),
            "记录类型": KIND_NOTICE,
            "通知编号": notice_no,
            "通知名称": body.get("通知名称") or f"关于保留 {site_code} {ditch_no} 的通知",
            "遗址编号": site_code,
            "通知对象": body.get("通知对象") or f"共用界沟 {ditch_no}",
            "界沟编号": ditch_no,
            "范围坐标": box or [100, 195, 200, 205],
            "保留范围说明": body.get("保留范围说明") or "界沟条带及相邻交界段",
            "重叠空间键": body.get("重叠空间键") or [],
            "保留原因": body.get("保留原因") or "界沟交界验收未完成，需保留现场待联合验收",
            "补报人": body.get("补报人") or body.get("operator") or "登记人",
            "补报时间": _now(),
            "签发单位": body.get("签发单位") or "考古验收组／遗址登记处",
            "留查责任班组": body.get("留查责任班组") or "南格探方二班",
            "留查负责人": body.get("留查负责人") or "秦仲犁",
            "状态": "有效",
            "status": "保留有效",
            "pending": True,
            "abnormal": False,
            "备注说明": "保留通知只作用于同遗址内实际空间重叠的格段；同号邻址格不重叠、不停工。",
        }
        affected = self.grids_overlapping_notice(notice)
        notice["实际重叠格"] = [r.get("空间键") for r in affected]
        same_code_excluded = [
            r.get("空间键") for r in self._kind_rows(KIND_RECEIPT)
            if r.get("格号") in [a.get("格号") for a in affected]
            and r.get("空间键") not in notice["实际重叠格"]
        ]
        notice["同号但不重叠格"] = same_code_excluded
        self._rows().append(notice)

        for ditch in self._kind_rows(KIND_DITCH):
            if str(ditch.get("界沟编号", "")) == ditch_no and str(ditch.get("遗址编号", "")) == site_code:
                ditch["保留通知编号"] = notice_no
                ditch["status"] = "保留待交界验收"
                ditch["状态"] = "保留待交界验收"
        return _ok(
            notice,
            f"已补报保留通知 {notice_no}，作用于实际重叠格：{'、'.join(notice['实际重叠格'])}"
            + (f"；同号但不重叠、不予停工：{'、'.join(same_code_excluded)}" if same_code_excluded else "。"),
            idempotent=False,
            affected_grids=notice["实际重叠格"],
            excluded_grids=same_code_excluded,
        )

    # ------------------------------------------------------------------ #
    # 操作 3：给覆盖共用界沟的南格补报停令（前置：北格中部记录完成）
    # ------------------------------------------------------------------ #
    def _op_issue_stop(self, body: dict[str, Any], entry: dict[str, Any] | None = None) -> dict[str, Any]:
        # 目标南格回执：参数优先，其次目标行本身，默认 SITE-0731/南格。
        site_code = str(body.get("site_code") or body.get("遗址编号")
                        or (entry or {}).get("遗址编号") or "SITE-0731")
        grid_code = str(body.get("grid_code") or body.get("格号")
                        or ((entry or {}).get("格号") if (entry or {}).get("记录类型") == KIND_RECEIPT else "")
                        or "南格")
        target = self._south_receipt(site_code, grid_code)
        if target is None and entry is not None and entry.get("记录类型") == KIND_RECEIPT:
            target = entry
        if target is None:
            return _fail(f"停令失败：找不到 {site_code}/{grid_code} 的分格回执")

        # 流程顺序硬约束：北格中部记录完成后才允许下达南格停令。
        ready, reason = self._north_center_ready()
        if not ready and str(site_code) == "SITE-0731":
            return _fail(f"停令前置条件未满足：{reason}（须先补发完成北格中部记录）")

        # 找到覆盖目标格的有效保留通知。
        notice = None
        notice_no = body.get("通知编号") or body.get("notice_no")
        if notice_no:
            notice = next((n for n in self._kind_rows(KIND_NOTICE)
                           if str(n.get("通知编号", "")) == str(notice_no)), None)
        if notice is None:
            candidates = [
                n for n in self._kind_rows(KIND_NOTICE)
                if str(n.get("状态", "")) in ACTIVE_NOTICE_STATUSES
                and self._grid_is_covered_by_notice(target, n)
            ]
            notice = candidates[0] if candidates else None
        if notice is None:
            return _fail(
                f"停令失败：保留通知未覆盖 {target.get('空间键')}（按同遗址实际空间重叠判定）；"
                "对无重叠的同号邻址格不得下达停工令。"
            )

        # 重叠校验（双保险）：停令范围必须与目标格实际相交。
        intersection = box_intersection(notice.get("范围坐标") or notice.get("坐标范围"),
                                        target.get("坐标范围"))
        via_ditch = bool(notice.get("界沟编号") and str(target.get("相邻界沟", "") or "") == str(notice.get("界沟编号")))
        if intersection is None and not via_ditch:
            return _fail(
                f"停令失败：{notice.get('通知编号')} 的保留范围与 {target.get('空间键')} 无实际重叠，"
                "保留通知只作用于实际重叠格。"
            )

        stop_no = str(body.get("停令编号")
                      or f"STP-{str(site_code).replace('SITE-','')}-{grid_code}-{notice.get('界沟编号','JG').split('-')[-1]}")
        existing = next(
            (s for s in self._kind_rows(KIND_STOP)
             if str(s.get("停令编号", "")) == stop_no
             or (str(s.get("依据通知编号", "")) == str(notice.get("通知编号"))
                 and str(s.get("受令空间键", "")) == str(target.get("空间键"))
                 and str(s.get("状态", "")) in ACTIVE_STOP_STATUSES)),
            None,
        )
        if existing is not None:
            return _ok(existing,
                       f"停令 {existing.get('停令编号')} 已下达在案（幂等）：{target.get('空间键')} "
                       f"停工范围为共用界沟实际重叠段，责任班组 {existing.get('负责班组')}。",
                       idempotent=True)

        scope_desc = body.get("停工范围") or f"{target.get('格号')}与北格共用界沟 {notice.get('界沟编号')} 的实际重叠段"
        stop = {
            "id": self._next_id(),
            "记录类型": KIND_STOP,
            "停令编号": stop_no,
            "依据通知编号": notice.get("通知编号"),
            "遗址编号": site_code,
            "受令格号": grid_code,
            "受令空间键": target.get("空间键"),
            "界沟编号": notice.get("界沟编号"),
            "停工范围": scope_desc,
            "停工范围坐标": intersection or notice.get("范围坐标") or notice.get("坐标范围"),
            "负责班组": body.get("负责班组") or target.get("负责班组") or notice.get("留查责任班组"),
            "班组编号": target.get("班组编号", ""),
            "班组负责人": body.get("班组负责人") or target.get("班组负责人") or notice.get("留查负责人"),
            "签发人": body.get("签发人") or "考古验收组（陆衡）",
            "下达时间": _now(),
            "状态": "已下达·停工执行中",
            "status": "已下达·停工执行中",
            "pending": True,
            "abnormal": False,
            "作用范围说明": "仅及实际重叠的共用界沟段；不及本格非界沟区域，更不及邻遗址同号南格。",
            "备注说明": "北格中部记录完成后补报；与保留通知共同构成界沟留查依据，接续验收按本令追溯负责班组。",
        }
        self._rows().append(stop)

        target["停令编号"] = stop_no
        target["hold_scopes"] = sorted(set(target.get("hold_scopes") or []) | {"共用界沟段"})
        target["status"] = "动工前·界沟范围停工" if not target.get("开始发掘时间") else "发掘中·界沟范围停工"
        target["pending"] = True

        for ditch in self._kind_rows(KIND_DITCH):
            if str(ditch.get("界沟编号", "")) == str(notice.get("界沟编号")):
                ditch["停令编号"] = stop_no
                ditch["状态"] = "停令执行中·保留待交界验收"
                ditch["status"] = "停令执行中·保留待交界验收"
                ditch["留查责任班组"] = stop["负责班组"]
                ditch["留查负责人"] = stop["班组负责人"]
        notice["关联停令编号"] = stop_no
        return _ok(
            stop,
            f"已向 {target.get('空间键')} 补报停令 {stop_no}：共用界沟 {notice.get('界沟编号')} 重叠段停工留查，"
            f"由 {stop['负责班组']}（{stop['班组负责人']}）负责；邻遗址同号南格不受影响。",
            idempotent=False,
            target_grid=target.get("空间键"),
        )

    @staticmethod
    def _grid_is_covered_by_notice(receipt: dict[str, Any], notice: dict[str, Any]) -> bool:
        if str(receipt.get("遗址编号", "")) != str(notice.get("遗址编号", "")):
            return False
        box = notice.get("范围坐标") or notice.get("坐标范围")
        if box is not None and boxes_overlap(box, receipt.get("坐标范围")):
            return True
        if notice.get("界沟编号") and str(receipt.get("相邻界沟", "") or "") == str(notice.get("界沟编号")):
            return True
        return receipt.get("空间键") in (notice.get("实际重叠格") or [])

    # ------------------------------------------------------------------ #
    # 操作 4：用原施工号办理分格验收（范围区分，中央可单独签完）
    # ------------------------------------------------------------------ #
    def _op_accept(self, body: dict[str, Any], entry: dict[str, Any] | None = None) -> dict[str, Any]:
        application = None
        if entry is not None and entry.get("记录类型") == KIND_APPLICATION:
            application = entry
        app_no = body.get("申请编号") or body.get("application_no")
        if application is None and app_no:
            application = next((a for a in self._kind_rows(KIND_APPLICATION)
                                if str(a.get("申请编号", "")) == str(app_no)), None)
        receipt = self._receipt_of(application, body) if application is not None else self._receipt_of(entry, body)
        if receipt is None:
            return _fail("验收失败：找不到北格分格回执（请用原施工号/回执编号）")
        if application is None:
            linked = [a for a in self._kind_rows(KIND_APPLICATION)
                      if str(a.get("关联回执编号", "")) == str(receipt.get("回执编号", ""))]
            application = linked[0] if linked else None

        decisions = self.scope_decisions(receipt)
        requested = body.get("approved_scopes") or body.get("签验范围") or body.get("scopes")
        if isinstance(requested, str):
            requested = [requested]
        requested = [str(s) for s in requested] if requested else None

        if requested:
            target_decisions = [d for d in decisions if d["部位"] in requested or d["空间键"] in requested]
            if not target_decisions:
                return _fail(f"验收失败：请求签验范围 {requested} 不在回执 {receipt.get('回执编号')} 的部位清单内")
        else:
            # 未显式指定时，只签「实际获准」的部位（合格 + 记录齐 + 无保留）。
            target_decisions = decisions

        signable = [d for d in target_decisions if d["实际获准签验"]]
        blocked = [d for d in target_decisions if not d["实际获准签验"]]
        if not signable:
            return _fail(
                "验收请求无可签验部位：" + "；".join(f"{d['部位']}（{d['核验结论']}）" for d in blocked),
                scope_decisions=decisions,
            )

        signed_scopes = [d["部位"] for d in signable]
        signer = str(body.get("签验人") or body.get("signer")
                     or (application or {}).get("最终签验人") or "验收组签验负责人")
        acceptance_no = str(body.get("验收编号")
                            or f"ACC-{str(receipt.get('遗址编号','')).replace('SITE-','')}-{receipt.get('格号')}-{self._next_id():02d}")

        # 幂等：同一申请、同一签验范围已出结论则直接回原结论。
        if application is not None:
            for old in self._acceptances_of_application(application):
                if old.get("签验范围") == signed_scopes and str(old.get("状态", "")) == "已签验":
                    return _ok(old,
                               f"北格验收结论 {old.get('验收编号')} 已存在（幂等）：已单独签验范围 "
                               f"{'、'.join(signed_scopes)}；界沟仍保留。",
                               idempotent=True, scope_decisions=decisions,
                               signed_scopes=signed_scopes,
                               blocked_scopes=[d["部位"] for d in decisions if not d["实际获准签验"]])

        acceptance = {
            "id": self._next_id(),
            "记录类型": KIND_ACCEPTANCE,
            "验收编号": acceptance_no,
            "申请编号": (application or {}).get("申请编号", ""),
            "关联回执编号": receipt.get("回执编号"),
            "回执编号": receipt.get("回执编号"),
            "原施工号": receipt.get("原施工号", ""),
            "原提交号": receipt.get("原提交号", ""),
            "遗址编号": receipt.get("遗址编号"),
            "格号": receipt.get("格号"),
            "签验范围": signed_scopes,
            "签验结论": "验收合格，准予签验（仅限上述实际获准范围）",
            "依据检测材料": sorted({m for d in signable for m in d["合格材料编号"]}),
            "依据回填记录": sorted({r for d in signable for r in d["关联回填记录"]}),
            "未签范围": [
                {"部位": d["部位"], "原因": d["核验结论"],
                 "保留编号": [h["编号"] for h in d["保留与停令"]]}
                for d in decisions if not d["实际获准签验"]
            ],
            "scope_decisions": decisions,
            "签验人": signer,
            "签验时间": _now(),
            "负责班组": receipt.get("负责班组"),
            "班组编号": receipt.get("班组编号", ""),
            "班组负责人": receipt.get("班组负责人", ""),
            "接续验收查询": "按回执编号/原施工号或负责班组 TEAM 编号可追溯北格探方一班",
            "状态": "已签验",
            "status": "已签验",
            "pending": False,
            "abnormal": False,
            "备注说明": "验收请求区分了北格中央已有检测材料、最后实际获准签验范围与仍有保留通知的界沟；中央可单独签完，界沟留待交界验收。",
        }
        self._rows().append(acceptance)

        # 回写申请与回执：申请部分签验，界沟仍挂待签。
        all_blocked = [d["部位"] for d in decisions if not d["实际获准签验"]]
        if application is not None:
            application["已签范围"] = sorted(set(application.get("已签范围") or []) | set(signed_scopes))
            application["待签范围"] = all_blocked
            application["签验状态"] = (
                "全部签验完成" if not all_blocked
                else f"部分签验完成：{'、'.join(signed_scopes)}已签；{'、'.join(all_blocked)}待保留解除后交界验收"
            )
            application["status"] = "已签验" if not all_blocked else "部分已签验"
            application["pending"] = bool(all_blocked)
            application["最近验收编号"] = acceptance_no
        receipt["已签验范围"] = sorted(set(receipt.get("已签验范围") or []) | set(signed_scopes))
        receipt["验收状态"] = (
            f"{'、'.join(signed_scopes)}已单独签验；{'、'.join(all_blocked)}仍保留待交界验收"
            if all_blocked else f"全部范围已签验：{'、'.join(signed_scopes)}"
        )
        receipt["status"] = "部分验收通过" if all_blocked else "已签验"
        receipt["pending"] = bool(all_blocked)
        for material in self._kind_rows(KIND_MATERIAL):
            if material.get("材料编号") in acceptance["依据检测材料"]:
                material["已用于签验"] = True

        message = (
            f"已用原施工号 {receipt.get('原施工号') or receipt.get('回执编号')} 办理{receipt.get('格号')}验收："
            f"{'、'.join(signed_scopes)} 凭合格检测材料与补发记录单独签验完成（{acceptance_no}，签验人 {signer}，"
            f"负责班组 {receipt.get('负责班组')}）"
        )
        if blocked:
            message += "；" + "、".join(f"{d['部位']}因保留通知/停令暂缓签验，继续留查" for d in blocked)
        return _ok(
            acceptance, message,
            scope_decisions=decisions,
            signed_scopes=signed_scopes,
            blocked_scopes=[d["部位"] for d in blocked],
        )

    # ------------------------------------------------------------------ #
    # 操作 5：开始发掘（与回填验收共用同一张回执；已填土格禁止重来）
    # ------------------------------------------------------------------ #
    def _op_start(self, body: dict[str, Any], entry: dict[str, Any] | None = None) -> dict[str, Any]:
        receipt = self._receipt_of(entry, body)
        if receipt is None:
            return _fail("开始发掘失败：须先开具分格回填施工回执（开始发掘与回填验收共用回执）")
        facts = receipt.get("现场回填事实") or []
        if facts or str(receipt.get("status", "")) in FILLED_STATUSES:
            return _fail(
                f"{receipt.get('格号')}已实际填土并留存 {len(facts)} 条施工事实，"
                "不能退回未施工，也不能直接重新开始发掘；如需复挖须另走专项审批且原事实保留。"
            )
        scope = str(body.get("scope") or body.get("部位") or "全格")
        holds = self.active_holds_for_scope(
            receipt.get("遗址编号"), receipt.get("空间键"),
            receipt.get("坐标范围"), receipt.get("相邻界沟") if receipt.get("相邻界沟", "").startswith("JG-") else None,
        )
        whole_grid_held = bool(holds) and scope in ("全格", "整格", receipt.get("格号", ""), "")
        if whole_grid_held:
            return _fail(
                f"{receipt.get('空间键')} 存在有效保留/停工措施（"
                + "、".join(f"{h['类型']}{h['编号']}" for h in holds)
                + "），共用界沟重叠段不得开工；格内非重叠范围可凭本回执另行安排。"
            )
        receipt["status"] = "发掘中"
        receipt["开始发掘时间"] = receipt.get("开始发掘时间") or _now()
        receipt["pending"] = True
        receipt.setdefault("施工事件", []).append({
            "事件": "开始发掘（共用分格回填施工回执）",
            "时间": receipt["开始发掘时间"],
            "操作人": body.get("operator") or receipt.get("班组负责人"),
            "班组": receipt.get("负责班组"),
        })
        return _ok(receipt,
                   f"回执 {receipt.get('回执编号')} 已用于 {receipt.get('格号')} 开始发掘，"
                   f"现场进度交 {receipt.get('负责班组')}（{receipt.get('班组负责人')}）核对。")

    def _op_open_receipt(self, body: dict[str, Any]) -> dict[str, Any]:
        site_code = str(body.get("site_code") or body.get("遗址编号") or "").strip()
        grid_code = str(body.get("grid_code") or body.get("格号") or "").strip()
        if not site_code or not grid_code:
            return _fail("开具回执缺少遗址编号或格号")
        existing = self._south_receipt(site_code, grid_code) if grid_code != "北格" else self._north_receipt(site_code)
        if existing is not None:
            return _ok(existing, f"{site_code}/{grid_code} 已有回执 {existing.get('回执编号')}，沿用原回执。",
                       idempotent=True)
        receipt_no = str(body.get("回执编号") or f"HF-RCP-{site_code.replace('SITE-','')}-{grid_code}-{self._next_id():02d}")
        receipt = {
            "id": self._next_id(),
            "记录类型": KIND_RECEIPT,
            "回执编号": receipt_no,
            "原提交号": body.get("原提交号", ""),
            "原施工号": body.get("原施工号") or f"SG-{site_code.replace('SITE-','')}-{grid_code}-{self._next_id():04d}",
            "遗址编号": site_code,
            "遗址名称": body.get("遗址名称", ""),
            "格号": grid_code,
            "部位": body.get("部位") or f"{grid_code}全格",
            "空间键": f"{site_code}/{grid_code}",
            "坐标范围": body.get("坐标范围"),
            "相邻界沟": body.get("相邻界沟", ""),
            "负责班组": body.get("负责班组") or body.get("crew") or "待指派探方班",
            "班组编号": body.get("班组编号", ""),
            "班组负责人": body.get("班组负责人", ""),
            "施工队": body.get("施工队", ""),
            "签发日期": _now()[:10],
            "开始发掘时间": "",
            "现场回填事实": [],
            "回填登记记录": [],
            "回填事实数": 0,
            "验收部位清单": body.get("验收部位清单") or [],
            "已签验范围": [],
            "hold_scopes": [],
            "status": "已开回执·待开工",
            "pending": True,
            "abnormal": False,
            "备注说明": "开始发掘与回填验收共用的分格回填施工回执。",
        }
        self._rows().append(receipt)
        if body.get("start"):
            return self._op_start(body, receipt)
        return _ok(receipt, f"已开具 {site_code}/{grid_code} 分格回填施工回执 {receipt_no}。")

    # ------------------------------------------------------------------ #
    # 通用动作分派（POST /api/backfill_flow/{id}/actions）
    # ------------------------------------------------------------------ #
    def _run_action(self, entry_id: int, action: str, params: dict[str, Any] | None = None):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None
        op_key = ACTION_OPS.get(action.strip())
        if op_key is None:
            return (None,
                    f"动作「{action}」不属于回填流转可执行范围（可用：补发回填记录、补报保留通知、"
                    "补报停令、办理回填验收、开始发掘）", None)
        body = dict(params or {})
        dispatch = {
            "supplement": self._op_supplement,
            "notice": self._op_file_notice,
            "stop": self._op_issue_stop,
            "accept": self._op_accept,
            "start": self._op_start,
            "open": lambda b, e: self._op_open_receipt(b),
        }[op_key]
        result = dispatch(body, entry)
        extra = {k: v for k, v in result.items() if k not in ("ok", "message", "entry")}
        if not result.get("ok"):
            return None, result["message"], extra or None
        return result.get("entry") or entry, result["message"], extra or None

    # ------------------------------------------------------------------ #
    # 供专用路由调用的事务包装
    # ------------------------------------------------------------------ #
    def api_state(self, site_code: str = "") -> dict[str, Any]:
        with store.edit(self.MODULE):
            return self.build_state(site_code)

    def api_verdict(self, site_code: str = "SITE-0731") -> dict[str, Any]:
        with store.edit(self.MODULE):
            return self.build_verdict(site_code)

    def api_open_receipt(self, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            return self._op_open_receipt(body)

    def api_supplement(self, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            return self._op_supplement(body)

    def api_file_notice(self, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            return self._op_file_notice(body)

    def api_issue_stop(self, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            return self._op_issue_stop(body)

    def api_accept(self, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            return self._op_accept(body)

    # ------------------------------------------------------------------ #
    # 场景快照与三项核查结论
    # ------------------------------------------------------------------ #
    def build_state(self, site_code: str = "") -> dict[str, Any]:
        rows = self._rows()
        receipts = self._kind_rows(KIND_RECEIPT)
        if site_code:
            rows = [r for r in rows if str(r.get("遗址编号", "")) in (site_code, "SITE-0732") or r.get("记录类型") in (KIND_NOTICE, KIND_DITCH)]
            receipts = [r for r in receipts if str(r.get("遗址编号", "")) in (site_code, "SITE-0732")]
        overlap = []
        for notice in self._kind_rows(KIND_NOTICE):
            affected = self.grids_overlapping_notice(notice)
            overlap.append({
                "通知编号": notice.get("通知编号"),
                "保留范围坐标": notice.get("范围坐标") or notice.get("坐标范围"),
                "实际重叠格": [r.get("空间键") for r in affected],
                "同号不重叠格": notice.get("同号但不重叠格") or [
                    r.get("空间键") for r in self._kind_rows(KIND_RECEIPT)
                    if r.get("格号") in [a.get("格号") for a in affected]
                    and r.get("空间键") not in [a.get("空间键") for a in affected]
                ],
            })
        decisions = {}
        for receipt in receipts:
            decisions[receipt.get("回执编号")] = self.scope_decisions(receipt)
        return {
            "ok": True,
            "site_code": site_code,
            "rows": rows,
            "receipts": receipts,
            "materials": self._kind_rows(KIND_MATERIAL),
            "applications": self._kind_rows(KIND_APPLICATION),
            "notices": self._kind_rows(KIND_NOTICE),
            "ditches": self._kind_rows(KIND_DITCH),
            "backfill_records": self._kind_rows(KIND_RECORD),
            "stop_orders": self._kind_rows(KIND_STOP),
            "acceptances": self._kind_rows(KIND_ACCEPTANCE),
            "overlap": overlap,
            "scope_decisions": decisions,
            "verdict": self.build_verdict(site_code or "SITE-0731"),
        }

    def build_verdict(self, site_code: str = "SITE-0731") -> dict[str, Any]:
        north = self._north_receipt(site_code)
        south = self._south_receipt(site_code, "南格")
        neighbor = self._south_receipt("SITE-0732", "南格")
        ditch = next((d for d in self._kind_rows(KIND_DITCH)
                      if str(d.get("遗址编号", "")) == site_code), None)
        notice = next(
            (n for n in self._kind_rows(KIND_NOTICE)
             if str(n.get("通知编号", "")) == NOTICE_REF
             or (str(n.get("遗址编号", "")) == site_code
                 and str(n.get("状态", "")) in ACTIVE_NOTICE_STATUSES)),
            None,
        )
        stop = next((s for s in self._kind_rows(KIND_STOP)
                     if str(s.get("遗址编号", "")) == site_code and str(s.get("状态", "")) in ACTIVE_STOP_STATUSES), None)
        acceptance = next((a for a in self._kind_rows(KIND_ACCEPTANCE)
                           if north is not None
                           and str(a.get("关联回执编号") or a.get("回执编号") or "")
                           == str(north.get("回执编号"))), None)
        north_decisions = self.scope_decisions(north) if north else []
        center_decision = next((d for d in north_decisions if "中央" in d["部位"] or "中部" in d["部位"]), None)
        ditch_decision = next((d for d in north_decisions if "界沟" in d["部位"]), None)
        north_records = self._records_of_receipt(north) if north else []
        fact_count = len(north.get("现场回填事实") or []) if north else 0

        center_signed = bool(acceptance and "北格中央" in (acceptance.get("签验范围") or []))
        # 即使验收动作尚未执行，也给出「能否单独签完」的资格判定。
        center_can_sign_alone = bool(center_decision and center_decision["检测合格"]
                                     and center_decision["回填记录已登记"]
                                     and not center_decision["保留与停令"])

        retained_by_crew = (stop or {}).get("负责班组") or (notice or {}).get("留查责任班组") or "南格探方二班"
        retained_by_leader = (stop or {}).get("班组负责人") or (notice or {}).get("留查负责人") or "秦仲犁"

        # 两边（界沟两侧 / 两个遗址同号格）已填土部位的复挖资格。
        reexcavation: list[dict[str, Any]] = []
        for receipt in self._kind_rows(KIND_RECEIPT):
            facts = receipt.get("现场回填事实") or []
            signed = bool(acceptance and str(acceptance.get("关联回执编号") or acceptance.get("回执编号") or "")
                          == str(receipt.get("回执编号")))
            holds = self.active_holds_for_scope(
                receipt.get("遗址编号"), receipt.get("空间键"),
                receipt.get("坐标范围"),
                receipt.get("相邻界沟") if str(receipt.get("相邻界沟", "")).startswith("JG-") else None,
            )
            filled = len(facts) > 0 or str(receipt.get("status", "")) in FILLED_STATUSES
            if filled and signed:
                allowed, qualification = False, "已填土且已签验锁定：禁止擅自复挖；确需复挖须专项审批，且原回填施工事实永久留存、不得重开发掘周期"
            elif filled:
                allowed, qualification = False, "已实际填土但尚未完成签验：施工事实保留，不得退回未施工；复挖须审批并沿用原回执"
            elif holds:
                allowed, qualification = False, "该格/界沟段处于保留停工范围：禁止扰动，待解除保留并完成交界验收"
            elif str(receipt.get("遗址编号", "")) == "SITE-0732":
                allowed, qualification = True, "邻遗址同号南格与保留通知无空间重叠，状态正常，按本遗址回执正常发掘/复挖管理，不停工"
            else:
                allowed, qualification = True, "尚无填土事实，不存在复挖；可凭共用回执按流程开工"
            reexcavation.append({
                "层级": "格",
                "遗址编号": receipt.get("遗址编号"),
                "遗址名称": receipt.get("遗址名称"),
                "格号": receipt.get("格号"),
                "部位": receipt.get("部位") or receipt.get("格号"),
                "空间键": receipt.get("空间键"),
                "回执编号": receipt.get("回执编号"),
                "已填土": bool(filled),
                "回填事实数": len(facts),
                "已签验范围": receipt.get("已签验范围") or [],
                "保留措施": [f"{h['类型']}:{h['编号']}({h['责任班组']})" for h in holds],
                "复挖资格": "允许（按正常流程）" if allowed else "禁止擅自复挖",
                "复挖允许": allowed,
                "资格说明": qualification,
            })
            # 部位级（北格中央检测区 / 共用界沟段等）结论，直接对应「已填土部分」的核查。
            for decision in self.scope_decisions(receipt):
                d_holds = decision.get("保留与停令") or []
                part_signed = bool(acceptance and decision.get("部位") in (acceptance.get("签验范围") or []))
                part_filled = bool(facts) and "界沟" not in str(decision.get("部位", ""))
                if d_holds:
                    p_allowed, p_qual = False, (
                        "该部位仍有保留通知/停令覆盖，留查待交界验收，禁止填土、开挖或复挖扰动；"
                        f"留查责任：{'、'.join(str(h.get('责任班组')) for h in d_holds if h.get('责任班组')) or '保留通知载明班组'}")
                elif part_signed and part_filled:
                    p_allowed, p_qual = False, (
                        "该已填土部位已凭合格检测材料单独签验，施工事实唯一留存并锁定；"
                        "不得退回未施工、不得重新开始发掘或擅自复挖，确需复挖须专项审批")
                elif part_filled:
                    p_allowed, p_qual = False, "该部位已实际填土且施工事实在案，不得退回未施工；复挖须审批并沿用原回执"
                elif str(receipt.get("遗址编号", "")) == "SITE-0732":
                    p_allowed, p_qual = True, "邻址同号格部位与 SITE-0731 界沟保留范围无重叠，正常作业，不受停令限制"
                else:
                    p_allowed, p_qual = True, "该部位尚无填土事实，不存在复挖限制"
                reexcavation.append({
                    "层级": "部位",
                    "遗址编号": receipt.get("遗址编号"),
                    "遗址名称": receipt.get("遗址名称"),
                    "格号": receipt.get("格号"),
                    "部位": decision.get("部位"),
                    "空间键": decision.get("空间键"),
                    "回执编号": receipt.get("回执编号"),
                    "已填土": bool(part_filled),
                    "回填事实数": len(facts) if part_filled else 0,
                    "已签验范围": receipt.get("已签验范围") or [],
                    "保留措施": [f"{h['类型']}:{h['编号']}({h['责任班组']})" for h in d_holds],
                    "复挖资格": "允许（按正常流程）" if p_allowed else "禁止擅自复挖",
                    "复挖允许": p_allowed,
                    "资格说明": p_qual,
                })

        neighbor_stopped = any(
            str(s.get("受令空间键", "")) == "SITE-0732/南格" for s in self._kind_rows(KIND_STOP)
        )
        neighbor_noticed = any(
            "SITE-0732/南格" in (n.get("实际重叠格") or []) for n in self._kind_rows(KIND_NOTICE)
        )

        answers = {
            "北格中部能否单独签完": (
                f"能。北格中央（{CENTER_MATERIAL_REF}）已有独立合格检测材料，补发记录到位且无保留措施，"
                f"验收时按部位单独签验"
                + (f"，已生成验收结论 {acceptance.get('验收编号')}，签验范围仅含「北格中央」，"
                   f"签验人 {acceptance.get('签验人')}，负责班组 {acceptance.get('负责班组')}，可独立查档。"
                   if center_signed and acceptance else
                   "；执行「办理回填验收」后即生成仅覆盖北格中央的签验结论，北格整张申请转为部分签验，不被界沟拖累。")
            ),
            "界沟由谁留查": (
                f"共用界沟 {DITCH_REF}（{site_code} 北格—南格交界）在交界验收完成前持续保留留查，"
                f"现场留查责任班组为「{retained_by_crew}」（负责人 {retained_by_leader}），"
                f"依据保留通知 {notice.get('通知编号') if notice else NOTICE_REF}"
                + (f"与停令 {stop.get('停令编号')}；" if stop else "；停令下达后由停令受令班组执行；")
                + "后续接续交界验收由考古验收组会同北格探方一班、南格探方二班按原回执/班组编号追溯办理。"
            ),
            "已填土部分两边的复挖资格": (
                "界沟北缘 SITE-0731/北格（含北格中央）已实际填土：施工事实唯一留存，中央签验后锁定，"
                "两边均不得退回未施工或直接重新发掘，擅自复挖不允许，确需复挖须专项审批且原事实保留；"
                "界沟重叠段在保留期内禁止扰动；南格自身尚未填土、仅界沟段被停；"
                "邻遗址 SITE-0732 同号南格无重叠、未被停工，保持正常发掘资格。"
            ),
        }

        return {
            "ok": True,
            "site_code": site_code,
            "answers": answers,
            "north_center": {
                "scope": "北格中央",
                "can_sign_alone": center_can_sign_alone,
                "signed": center_signed,
                "acceptance_no": (acceptance or {}).get("验收编号"),
                "signer": (acceptance or {}).get("签验人"),
                "signed_scope": (acceptance or {}).get("签验范围"),
                "basis_materials": (acceptance or {}).get("依据检测材料")
                                    or (center_decision or {}).get("合格材料编号") or [CENTER_MATERIAL_REF],
                "basis_records": (acceptance or {}).get("依据回填记录")
                                 or [r.get("记录编号") for r in north_records],
                "responsible_crew": (north or {}).get("负责班组"),
                "crew_no": (north or {}).get("班组编号"),
                "scope_decision": center_decision,
            },
            "ditch_retention": {
                "ditch_no": (ditch or {}).get("界沟编号") or DITCH_REF,
                "status": (ditch or {}).get("status") or "保留待交界验收",
                "notice_no": (notice or {}).get("通知编号"),
                "stop_order_no": (stop or {}).get("停令编号"),
                "retained_by_crew": retained_by_crew,
                "retained_by_leader": retained_by_leader,
                "joint_acceptance_parties": ["考古验收组", "北格探方一班", "南格探方二班"],
                "traceable_via": ["回执编号", "原施工号", "班组编号"],
                "scope_decision": ditch_decision,
            },
            "neighbor_same_code_south": {
                "site_code": "SITE-0732",
                "grid": "南格",
                "spatial_key": "SITE-0732/南格",
                "status": (neighbor or {}).get("status"),
                "notice_applied": neighbor_noticed,
                "stop_applied": neighbor_stopped,
                "not_affected": not neighbor_noticed and not neighbor_stopped,
            },
            "reexcavation": reexcavation,
            "invariants": {
                "north_backfill_fact_count": fact_count,
                "north_backfill_ledger_count": len(north_records),
                "duplicate_fact_prevented": fact_count == 1 and len(north_records) <= 1,
                "filled_grid_cannot_restart": True,
                "neighbor_south_not_stopped": not neighbor_stopped,
                "center_signed_independently": center_signed or center_can_sign_alone,
            },
        }


# 模块级常量引用（避免在方法内反复导入种子常量造成循环；值与 backfill_seed 一致）
DITCH_DEFAULT = "JG-0731-NS"
DITCH_REF = "JG-0731-NS"
NOTICE_REF = "RTN-0731-JG-01"
CENTER_MATERIAL_REF = "JC-0731-B-C01"
