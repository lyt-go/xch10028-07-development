#!/usr/bin/env python3
"""回填流转 SITE-0731 场景端到端核查脚本（仅用标准库）。

用法：
    cd backend
    .venv/bin/python scripts/verify_backfill_flow.py

脚本会：
1. 用临时 WORKBENCH_DB 启动两次真实 uvicorn（8123/8124）；
2. 阶段一在「初始种子态」验证顺序守卫与邻址隔离；
3. 阶段二严格按任务规定顺序执行：原号补发北格记录（重复提交幂等）
   -> 给覆盖共用界沟的南格补报停令 -> 用原施工号办理北格验收；
4. 调用 /api/backfill-flow/verdict 核查三个结论与全部不变量；
5. 打印逐项 PASS/FAIL 与总结，有失败时退出码为 1。
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
VENV_PY = BACKEND_DIR / ".venv" / "bin" / "python"
PY = str(VENV_PY if VENV_PY.exists() else sys.executable)

FAILURES: list[str] = []
PASSED = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASSED
    if condition:
        PASSED += 1
        print(f"  PASS  {name}" + (f"  — {detail}" if detail else ""))
    else:
        FAILURES.append(f"{name} :: {detail}")
        print(f"  FAIL  {name}  — {detail}")


class Client:
    def __init__(self, base: str):
        self.base = base

    def call(self, method: str, path: str, body=None, raw_path: bool = False):
        url = self.base + (path if raw_path else urllib.parse.quote(path, safe="/?=&%"))
        data = None
        headers = {"Content-Type": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            except Exception:
                return exc.code, {"_raw": str(exc)}
        except Exception as exc:  # 连接失败等
            return 0, {"_error": repr(exc)}

    def get(self, path: str):
        return self.call("GET", path)

    def post(self, path: str, body: dict):
        return self.call("POST", path, body)


def wait_health(client: Client, timeout: float = 45.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, data = client.get("/api/health")
        if status == 200 and data.get("ok"):
            return True
        time.sleep(0.5)
    return False


def free_port(preferred: int) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return sock.getsockname()[1]
            except OSError:
                continue
    return preferred


class Server:
    def __init__(self, port: int, db_path: Path):
        self.port = port
        self.db_path = db_path
        self.proc: subprocess.Popen | None = None

    def start(self) -> Client:
        env = dict(os.environ)
        env["WORKBENCH_DB"] = str(self.db_path)
        env["PYTHONUNBUFFERED"] = "1"
        self.proc = subprocess.Popen(
            [PY, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=str(BACKEND_DIR), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        client = Client(f"http://127.0.0.1:{self.port}")
        if not wait_health(client):
            out = self.proc.stdout.read(4000).decode("utf-8", "replace") if self.proc.stdout else ""
            raise RuntimeError(f"服务器未就绪，输出:\n{out}")
        return client

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=10)
            except Exception:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except Exception:
                    pass
        self.proc = None


def list_module(client: Client, key: str = "backfill_flow") -> list[dict]:
    _, data = client.get(f"/api/{key}?size=200")
    return data.get("items", [])


def find(rows: list[dict], **kw) -> dict | None:
    for row in rows:
        if all(str(row.get(k)) == str(v) for k, v in kw.items()):
            return row
    return None


def data_of(res: dict) -> dict:
    """通用动作响应把领域附加结果放在 data；专用路由则平铺在顶层。"""
    return res.get("data") if isinstance(res.get("data"), dict) else res


def phase_guards(client: Client) -> None:
    print("\n=== 阶段一：初始种子态 / 顺序守卫 / 邻址隔离 ===")
    _, health = client.get("/api/health")
    check("健康检查", health.get("ok") is True, f"modules={health.get('modules')}")
    check("新模块已注册（19 个模块）", int(health.get("modules", 0)) >= 19, str(health.get("modules")))

    rows = list_module(client)
    check("回填流转种子 7 行", len(rows) == 7, f"actual={len(rows)}")
    north = find(rows, 回执编号="HF-RCP-0731-B-01")
    south = find(rows, 回执编号="HF-RCP-0731-S-01")
    neighbor = find(rows, 回执编号="HF-RCP-0732-S-01")
    material = find(rows, 材料编号="JC-0731-B-C01")
    application = find(rows, 申请编号="APP-0731-B-01")
    notice = find(rows, 通知编号="RTN-0731-JG-01")
    ditch = find(rows, 记录类型="界沟档案", 界沟编号="JG-0731-NS")
    check("北格回执存在且仅有 1 条现场回填事实",
          north is not None and north.get("回填事实数") == 1
          and len(north.get("现场回填事实") or []) == 1,
          str(north and north.get("回填事实数")))
    check("初始无逐格回填登记记录",
          not [r for r in rows if r.get("记录类型") == "回填登记记录"])
    check("北格中央材料独立检测合格",
          material is not None and material.get("检测结论") == "合格" and material.get("合格") is True)
    check("北格验收申请仍待签验（签验人未办完）",
          application is not None and application.get("status") == "待签验"
          and "陆衡" in str(application.get("最终签验人", "")))
    check("保留通知初始有效且覆盖两格",
          notice is not None and notice.get("status") == "保留有效"
          and "SITE-0731/北格" in (notice.get("实际重叠格") or [])
          and "SITE-0731/南格" in (notice.get("实际重叠格") or [])
          and "SITE-0732/南格" in (notice.get("同号但不重叠格") or []))
    check("界沟档案保留待交界验收",
          ditch is not None and "保留" in str(ditch.get("status", "")))
    check("邻遗址同号南格保持发掘中",
          neighbor is not None and neighbor.get("status") == "发掘中",
          str(neighbor and neighbor.get("status")))

    # 顺序守卫：北格记录未补发前，不允许下达南格停令。
    status, res = client.post(f"/api/backfill_flow/{south['id']}/actions",
                              {"action": "补报停令"})
    check("记录完成前下达停令被拒", status == 200 and res.get("ok") is False
          and "前置条件" in res.get("message", ""), res.get("message", ""))

    # 顺序/材料守卫：补发前办理验收不可签。
    status, res = client.post(f"/api/backfill_flow/{application['id']}/actions",
                              {"action": "办理回填验收"})
    check("记录未补发时北格验收不可签", status == 200 and res.get("ok") is False
          and ("补发" in res.get("message", "") or "无可签验" in res.get("message", "")),
          res.get("message", ""))

    # 邻址隔离：对 SITE-0732/南格下停令必须被拒。
    status, res = client.post("/api/backfill-flow/stop-orders",
                              {"site_code": "SITE-0732", "grid_code": "南格"})
    check("对邻遗址同号南格下停令被拒", res.get("ok") is False, res.get("message", ""))

    rows2 = list_module(client)
    neighbor2 = find(rows2, 回执编号="HF-RCP-0732-S-01")
    check("被拒后邻址南格仍为发掘中且无停令",
          neighbor2 is not None and neighbor2.get("status") == "发掘中"
          and not [r for r in rows2 if r.get("记录类型") == "停令"
                   and r.get("受令空间键") == "SITE-0732/南格"])

    # 别名路由兼容（按可能的模块 key / 中文名分派到同一服务与数据）。
    for alias in ("backfill_receipt", "backfill_record", "grid_backfill", "回填流转"):
        _, data = client.get(f"/api/{alias}?size=5")
        check(f"模块别名可访问：{alias}", isinstance(data.get("items"), list) and data.get("total", 0) >= 7,
              f"total={data.get('total')}")

    # 既有模块与跨模块链路未受影响。
    _, sites = client.get("/api/site_register?keyword=SITE-0731")
    check("遗址登记可查到 SITE-0731", sites.get("total", 0) >= 1, f"total={sites.get('total')}")
    _, grid = client.get("/api/trench-grid?site_code=SITE-0731")
    codes = {c.get("code") for c in grid.get("grid", [])}
    check("探方布局图含 SITE-0731 北格/南格",
          {"T0731-北格", "T0731-南格"} <= codes, str(sorted(codes)))
    _, old = client.get("/api/trench_layout?size=5")
    check("既有 trench_layout 模块正常", old.get("total", 0) >= 21, f"total={old.get('total')}")


def phase_sequence(client: Client) -> None:
    print("\n=== 阶段二：规定顺序执行 + 三项核查 ===")
    rows = list_module(client)
    north = find(rows, 回执编号="HF-RCP-0731-B-01")
    south = find(rows, 回执编号="HF-RCP-0731-S-01")
    application = find(rows, 申请编号="APP-0731-B-01")

    # 1) 施工队用原提交号补发北格记录（通用动作，仅 action）。
    status, res = client.post(f"/api/backfill_flow/{north['id']}/actions",
                              {"action": "补发回填记录"})
    check("原号补发北格记录成功", res.get("ok") is True, res.get("message", ""))
    first_record = (res.get("entry") or {}).get("id")
    record_no = (res.get("entry") or {}).get("记录编号")
    extra = data_of(res)
    check("补发返回幂等/事实计数", extra.get("fact_count") == 1 and extra.get("record_count") == 1,
          f"facts={extra.get('fact_count')} records={extra.get('record_count')}")

    # 重复补发：必须幂等，不产生第二次回填事实/第二条登记。
    status, res2 = client.post(f"/api/backfill_flow/{north['id']}/actions",
                                {"action": "补发回填记录"})
    extra2 = data_of(res2)
    check("重复原号补发幂等", res2.get("ok") is True and extra2.get("idempotent") is True,
          res2.get("message", ""))
    check("幂等返回同一条登记记录", (res2.get("entry") or {}).get("id") == first_record,
          f"first={first_record} second={(res2.get('entry') or {}).get('id')}")

    rows = list_module(client)
    north_now = find(rows, 回执编号="HF-RCP-0731-B-01")
    records = [r for r in rows if r.get("记录类型") == "回填登记记录"
               and r.get("关联回执编号") == "HF-RCP-0731-B-01"]
    check("北格回填登记记录恰有 1 条", len(records) == 1, f"count={len(records)}")
    check("北格现场回填事实仍恰有 1 条（无第二次事实）",
          north_now.get("回填事实数") == 1 and len(north_now.get("现场回填事实") or []) == 1,
          str(north_now.get("回填事实数")))
    check("补发记录沿用原提交号", records[0].get("原提交号") == "TJ-0731-BG-2026-1124-03"
          and records[0].get("对应回填事实编号") == "FACT-0731-B-ORIG-01",
          f"submit={records[0].get('原提交号')} fact={records[0].get('对应回填事实编号')}")

    # 已填土格不得重新开始发掘。
    status, res = client.post(f"/api/backfill_flow/{north['id']}/actions",
                              {"action": "开始发掘"})
    check("已填土北格重新开始发掘被拒", res.get("ok") is False
          and "实际填土" in res.get("message", "") and "重新开始发掘" in res.get("message", ""),
          res.get("message", ""))

    # 2) 北格中部记录完成后，给覆盖共用界沟的南格补报停令。
    status, res = client.post(f"/api/backfill_flow/{south['id']}/actions",
                             {"action": "补报停令"})
    check("南格共用界沟停令下达成功", res.get("ok") is True, res.get("message", ""))
    stop = res.get("entry") or {}
    stop_no = stop.get("停令编号")
    check("停令范围限定共用界沟重叠段且责任班组为南格探方二班",
          stop.get("受令空间键") == "SITE-0731/南格"
          and stop.get("负责班组") == "南格探方二班"
          and "界沟" in str(stop.get("停工范围", "")),
          f"no={stop_no} crew={stop.get('负责班组')}")

    status, res = client.post(f"/api/backfill_flow/{south['id']}/actions",
                              {"action": "补报停令"})
    check("重复下达停令幂等", res.get("ok") is True
          and data_of(res).get("idempotent") is True
          and (res.get("entry") or {}).get("停令编号") == stop_no, res.get("message", ""))

    rows = list_module(client)
    south_now = find(rows, 回执编号="HF-RCP-0731-S-01")
    ditch_now = find(rows, 记录类型="界沟档案", 界沟编号="JG-0731-NS")
    neighbor_now = find(rows, 回执编号="HF-RCP-0732-S-01")
    check("南格回执进入界沟范围停工态", "停工" in str(south_now.get("status")), str(south_now.get("status")))
    check("界沟档案挂上停令并由南格二班留查",
          ditch_now.get("停令编号") == stop_no and ditch_now.get("留查责任班组") == "南格探方二班"
          and "停令" in str(ditch_now.get("status", "")),
          f"stop={ditch_now.get('停令编号')} by={ditch_now.get('留查责任班组')}")
    check("邻址同号南格全程未被停工", neighbor_now.get("status") == "发掘中"
          and not [r for r in rows if r.get("记录类型") == "停令"
                   and r.get("受令空间键") == "SITE-0732/南格"])

    # 3) 用原施工号办北格验收（通用动作作用于验收申请）。
    status, res = client.post(f"/api/backfill_flow/{application['id']}/actions",
                              {"action": "办理回填验收"})
    check("北格验收办理成功", res.get("ok") is True, res.get("message", ""))
    acceptance = res.get("entry") or {}
    check("验收结论仅签北格中央（单独签完）",
          acceptance.get("记录类型") == "回填验收结论"
          and acceptance.get("签验范围") == ["北格中央"],
          f"scope={acceptance.get('签验范围')} no={acceptance.get('验收编号')}")
    check("验收依据区分检测材料与补发记录",
          acceptance.get("依据检测材料") == ["JC-0731-B-C01"]
          and bool(acceptance.get("依据回填记录")),
          f"mats={acceptance.get('依据检测材料')} recs={acceptance.get('依据回填记录')}")
    decisions = acceptance.get("scope_decisions") or []
    center_d = next((d for d in decisions if d.get("部位") == "北格中央"), None)
    ditch_d = next((d for d in decisions if "界沟" in str(d.get("部位"))), None)
    check("核验明细：北格中央实际获准签验", center_d is not None and center_d.get("实际获准签验") is True
          and center_d.get("检测合格") is True)
    check("核验明细：界沟段仍有保留措施、不予签验",
          ditch_d is not None and ditch_d.get("实际获准签验") is False
          and ditch_d.get("保留与停令"),
          json.dumps(ditch_d and ditch_d.get("保留与停令"), ensure_ascii=False))
    check("验收记录可追溯负责班组", acceptance.get("负责班组") == "北格探方一班"
          and acceptance.get("班组编号") == "TEAM-0731-N1" and "陆衡" in str(acceptance.get("签验人")),
          f"signer={acceptance.get('签验人')} crew={acceptance.get('负责班组')}")

    status, res = client.post(f"/api/backfill_flow/{application['id']}/actions",
                              {"action": "办理回填验收"})
    check("重复验收幂等（不另出结论）", res.get("ok") is True
          and data_of(res).get("idempotent") is True
          and (res.get("entry") or {}).get("验收编号") == acceptance.get("验收编号"),
          res.get("message", ""))

    rows = list_module(client)
    app_now = find(rows, 申请编号="APP-0731-B-01")
    north_after = find(rows, 回执编号="HF-RCP-0731-B-01")
    acceptances = [r for r in rows if r.get("记录类型") == "回填验收结论"]
    check("验收结论只有 1 份", len(acceptances) == 1, f"count={len(acceptances)}")
    check("北格申请转为部分签验且界沟待签",
          app_now.get("status") == "部分已签验"
          and app_now.get("已签范围") == ["北格中央"]
          and "界沟" in "、".join(app_now.get("待签范围") or []),
          f"status={app_now.get('status')} signed={app_now.get('已签范围')} pending={app_now.get('待签范围')}")
    check("北格回执记录中央已签、界沟保留",
          north_after.get("status") == "部分验收通过"
          and north_after.get("已签验范围") == ["北格中央"], str(north_after.get("status")))

    # 显式参数的富接口：用原提交号补发（幂等）+ 用原施工号请求含界沟的范围。
    status, res = client.post("/api/backfill-flow/backfill-records",
                               {"原提交号": "TJ-0731-BG-2026-1124-03",
                                "遗址编号": "SITE-0731", "格号": "北格"})
    check("富接口按原提交号补发幂等", res.get("ok") is True and res.get("idempotent") is True,
          res.get("message", ""))

    status, res = client.post("/api/backfill-flow/acceptances",
                               {"receipt_no": "SG-0731-BG-2026-0117",
                                "approved_scopes": ["北格中央", "南缘共用界沟段"],
                                "签验人": "陆衡（考古验收组签验负责人）"})
    check("富接口验收请求区分范围且只签中央",
          res.get("ok") is True and res.get("signed_scopes") == ["北格中央"]
          and res.get("blocked_scopes") == ["南缘共用界沟段"],
          res.get("message", ""))

    # 富接口对邻址的停令仍被拒。
    status, res = client.post("/api/backfill-flow/stop-orders",
                               {"site_code": "SITE-0732", "grid_code": "南格"})
    check("富接口拒绝对邻址同号南格停工", res.get("ok") is False, res.get("message", ""))

    # 4) 三项核查结论。
    status, verdict = client.get("/api/backfill-flow/verdict?site_code=SITE-0731")
    check("verdict 接口 ok", status == 200 and verdict.get("ok") is True)
    nc = verdict.get("north_center") or {}
    dr = verdict.get("ditch_retention") or {}
    nb = verdict.get("neighbor_same_code_south") or {}
    inv = verdict.get("invariants") or {}
    reexc = {item["空间键"]: item for item in verdict.get("reexcavation") or []}

    print("\n  ---- 核查结论（系统生成） ----")
    for key, text in (verdict.get("answers") or {}).items():
        print(f"  【{key}】{text}")
    print("  ------------------------------")

    check("结论1：北格中央可单独签完且已签",
          nc.get("can_sign_alone") is True and nc.get("signed") is True
          and nc.get("signed_scope") == ["北格中央"] and bool(nc.get("acceptance_no"))
          and nc.get("responsible_crew") == "北格探方一班",
          f"acceptance={nc.get('acceptance_no')}")
    check("结论2：界沟由南格探方二班留查，通知+停令可追溯",
          dr.get("ditch_no") == "JG-0731-NS"
          and dr.get("retained_by_crew") == "南格探方二班"
          and bool(dr.get("notice_no")) and bool(dr.get("stop_order_no"))
          and "交界验收" in str(dr.get("status")),
          f"by={dr.get('retained_by_crew')} notice={dr.get('notice_no')} stop={dr.get('stop_order_no')}")
    check("结论3a：邻址同号南格未受影响",
          nb.get("not_affected") is True and nb.get("status") == "发掘中"
          and nb.get("notice_applied") is False and nb.get("stop_applied") is False,
          str(nb))
    north_center_re = reexc.get("SITE-0731/北格/北格中央") or {}
    north_grid_re = reexc.get("SITE-0731/北格") or {}
    south_grid_re = reexc.get("SITE-0731/南格") or {}
    neighbor_re = reexc.get("SITE-0732/南格") or {}
    check("结论3b：北格已填土中央禁止擅自复挖（事实留存/签验锁定）",
          north_center_re.get("已填土") is True and north_center_re.get("复挖允许") is False,
          north_center_re.get("资格说明", ""))
    check("结论3c：北格整体（含已填土）复挖资格被锁定",
          north_grid_re.get("已填土") is True and north_grid_re.get("复挖允许") is False)
    check("结论3d：南格未填土、界沟保留措施在案",
          south_grid_re.get("已填土") is False and bool(south_grid_re.get("保留措施")),
          str(south_grid_re.get("保留措施")))
    check("结论3e：邻址南格保有正常发掘资格",
          neighbor_re.get("复挖允许") is True and neighbor_re.get("复挖资格") == "允许（按正常流程）")
    check("不变量：北格事实数=1、登记数=1、邻址未停工、中央独立签验",
          inv.get("north_backfill_fact_count") == 1
          and inv.get("north_backfill_ledger_count") == 1
          and inv.get("duplicate_fact_prevented") is True
          and inv.get("filled_grid_cannot_restart") is True
          and inv.get("neighbor_south_not_stopped") is True
          and inv.get("center_signed_independently") is True,
          json.dumps(inv, ensure_ascii=False))


def phase_rich_sequence(client: Client) -> None:
    print("\n=== 阶段三：纯结构化富接口顺序（全新库，模拟外部脚本直调） ===")
    # 1) 用原提交号补发（receipt_no 传原提交号，服务端三种编号均可解析）。
    _, res = client.post("/api/backfill-flow/backfill-records",
                         {"receipt_no": "TJ-0731-BG-2026-1124-03",
                          "operator": "北格探方一班"})
    check("富流程-原号补发成功且为首条事实登记",
          res.get("ok") is True and res.get("idempotent") is False
          and res.get("fact_count") == 1 and res.get("record_count") == 1,
          res.get("message", ""))

    # 2) 补报保留通知（种子通知已在案 -> 幂等，并返回重叠/排除判定）。
    _, res = client.post("/api/backfill-flow/retention-notices",
                         {"site_code": "SITE-0731", "界沟编号": "JG-0731-NS"})
    check("富流程-保留通知重叠判定正确、邻址同号格被排除",
          res.get("ok") is True
          and "SITE-0731/北格" in (res.get("affected_grids") or [])
          and "SITE-0731/南格" in (res.get("affected_grids") or [])
          and "SITE-0732/南格" in (res.get("excluded_grids") or []),
          res.get("message", ""))

    # 3) 北格中部记录完成后，给覆盖共用界沟的南格补报停令。
    _, res = client.post("/api/backfill-flow/stop-orders",
                         {"site_code": "SITE-0731", "grid_code": "南格"})
    check("富流程-南格共用界沟停令成功",
          res.get("ok") is True and res.get("target_grid") == "SITE-0731/南格"
          and (res.get("entry") or {}).get("负责班组") == "南格探方二班",
          res.get("message", ""))

    # 4) 用原施工号办验收，请求范围含界沟；服务只签合格中央，界沟保留。
    _, res = client.post("/api/backfill-flow/acceptances",
                         {"receipt_no": "SG-0731-BG-2026-0117",
                          "approved_scopes": ["北格中央", "南缘共用界沟段"],
                          "signer": "陆衡（考古验收组签验负责人）"})
    check("富流程-验收区分范围：只签北格中央、界沟阻塞",
          res.get("ok") is True and res.get("signed_scopes") == ["北格中央"]
          and res.get("blocked_scopes") == ["南缘共用界沟段"],
          res.get("message", ""))

    # 5) 核查结论与不变量。
    _, verdict = client.get("/api/backfill-flow/verdict?site_code=SITE-0731")
    inv = verdict.get("invariants") or {}
    nc = verdict.get("north_center") or {}
    dr = verdict.get("ditch_retention") or {}
    nb = verdict.get("neighbor_same_code_south") or {}
    check("富流程-终态：中央已单独签验、界沟有停令留查、邻址未停工、事实唯一",
          inv.get("north_backfill_fact_count") == 1
          and inv.get("north_backfill_ledger_count") == 1
          and inv.get("neighbor_south_not_stopped") is True
          and nc.get("signed") is True and nc.get("signed_scope") == ["北格中央"]
          and bool(dr.get("stop_order_no")) and dr.get("retained_by_crew") == "南格探方二班"
          and nb.get("not_affected") is True,
          json.dumps(inv, ensure_ascii=False))


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="bf-verify-"))
    port1 = free_port(8124)
    port2 = free_port(8123)
    port3 = free_port(8122)
    server1 = Server(port1, tmp / "phase1.sqlite3")
    server2 = Server(port2, tmp / "phase2.sqlite3")
    server3 = Server(port3, tmp / "phase3.sqlite3")
    try:
        print(f"[setup] 临时数据库目录：{tmp}")
        client1 = server1.start()
        phase_guards(client1)
        server1.stop()

        client2 = server2.start()
        phase_sequence(client2)
        server2.stop()

        client3 = server3.start()
        phase_rich_sequence(client3)
    finally:
        server1.stop()
        server2.stop()
        server3.stop()

    print(f"\n==== 结果：{PASSED} 项通过，{len(FAILURES)} 项失败 ====")
    if FAILURES:
        print("失败项：")
        for item in FAILURES:
            print(" -", item)
        return 1
    print("全部场景核查通过：北格中央可单独签完；界沟由南格探方二班留查待交界验收；"
          "已填土部分复挖资格锁定且无第二次回填事实；邻址同号南格未被停工。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
