# 考古发掘资料管理系统

考古学家、发掘技师和文物修复师共同管理考古发掘探方，记录出土遗物遗存，鉴定修复后按发掘规程编制报告归档。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              19个业务模块配置（含回填流转）
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 遗址登记 | `site_register` | 遗址档案 | 遗址编号、遗址名称、所属年代 |
| 探方布设 | `trench_layout` | 探方档案 | 探方编号、所属遗址、边长尺寸 |
| 地层记录 | `stratum_record` | 地层档案 | 所属探方、层位编号、土层描述 |
| 遗物登记 | `artifact_register` | 遗物档案 | 遗物编号、出土地点、出土层位 |
| 遗迹记录 | `feature_record` | 遗迹档案 | 遗迹编号、所属探方、遗迹类型 |
| 摄影记录 | `photography_log` | 照片档案 | 拍摄对象、拍摄类型、拍摄角度 |
| 绘图档案 | `drawing_archive` | 绘图记录 | 绘图编号、绘图对象、绘图类型 |
| 土样采集 | `soil_sample_tag` | 土样档案 | 样品编号、取样探方、取样层位 |
| 测年鉴定 | `dating_test` | 测年记录 | 送检样品、测年方法、测年结果 |
| 文物修复 | `restoration_record` | 修复档案 | 修复对象、病害类型、修复方法 |
| 保存环境 | `conservation_env` | 环境记录 | 保存空间、温度读数、湿度读数 |
| 陶器类型学 | `ceramic_typology` | 类型记录 | 器物编号、器型类型、纹饰描述 |
| 发掘日志 | `daily_journal` | 日志档案 | 发掘日期、所属探方、工作内容 |
| 测绘记录 | `survey_mapping` | 测绘数据 | 测绘对象、测绘方法、控制点数量 |
| 田野报告 | `field_report` | 报告档案 | 报告编号、所属遗址、报告章节 |
| 学术论文 | `academic_paper` | 论文档案 | 论文标题、研究遗址、作者团队 |
| 合作团队 | `cooperation_team` | 团队档案 | 团队名称、所属机构、参与人员 |
| 公众传播 | `public_outreach` | 传播资料 | 资料名称、传播主题、目标受众 |
| 回填流转 | `backfill_flow` | 分格回填施工回执 | 回执编号/原提交号/原施工号、遗址与格号、空间键与坐标范围、负责班组、检测材料、保留通知、停令、验收结论 |

## 回填流转（SITE-0731 分格回填专项）

`backfill_flow` 模块用同一张**分格回填施工回执**贯穿「探方开始发掘」与「逐格回填验收」，
模块内以 `记录类型` 区分回执、实测检测材料、验收申请、保留通知、界沟档案、
回填登记记录、停令、回填验收结论八类记录。种子数据内置 SITE-0731 场景：

- SITE-0731 北格已实际填土（唯一施工事实 `FACT-0731-B-ORIG-01`）且北格中央
  `JC-0731-B-C01` 独立检测合格；北格验收申请 `APP-0731-B-01` 仍待最终签验；
- 北格—南格共用界沟 `JG-0731-NS` 未做交界验收，保留通知 `RTN-0731-JG-01` 有效，
  留查责任班组为南格探方二班；
- 邻遗址 SITE-0732 存在同号「南格」`SITE-0732/南格`，与界沟坐标不相交，
  保留通知与停令均不得作用于该格。

规定办理顺序（服务端有前置与幂等校验）：

1. 施工队用**原提交号** `TJ-0731-BG-2026-1124-03` 补发北格回填记录
   （`补发回填记录`）：同一原号重复提交幂等，只补登记、不生成第二次回填事实；
   已填土格调用 `开始发掘` 会被拒绝，不能退回未施工或重新发掘。
2. 北格中部记录完成后，对覆盖共用界沟的 SITE-0731/南格下达 `补报停令`
   （`STP-0731-南格-NS`）：停令范围按同遗址实际空间重叠计算，
   对 SITE-0732/南格 的同类请求直接拒绝。
3. 用**原施工号** `SG-0731-BG-2026-0117` 办理 `办理回填验收`：
   验收按部位输出核验明细，北格中央凭合格材料与补发记录**单独签验**
   （结论 `ACC-0731-北格-10`），南缘共用界沟段因保留通知/停令暂缓，
   申请转为「部分已签验」，界沟留待两格联合交界验收；全程可按回执/班组编号追溯。

接口：

- 通用资源接口：`GET/POST /api/backfill_flow`、`POST /api/backfill_flow/{id}/actions`
  （动作名见前端模块配置；动作体可带 `params` 结构化参数，响应新增可选 `data`）。
  注册了 `backfill_receipt`、`backfill_record`、`grid_backfill`、`回填流转` 等兼容别名，
  均分派到同一服务与同一份数据。
- 专用流转接口：`POST /api/backfill-flow/receipts|backfill-records|retention-notices|stop-orders|acceptances`，
  以及只读核查 `GET /api/backfill-flow/state`、`GET /api/backfill-flow/verdict`
  （返回三项核查结论与每个格/部位的复挖资格）。

端到端核查脚本（仅用 Python 标准库，会自启两次临时数据库的 uvicorn）：

```bash
cd backend
.venv/bin/python scripts/verify_backfill_flow.py
```

脚本覆盖初始守卫、规定顺序、幂等、邻址隔离、三项核查结论与全部不变量，
当前为 62 项检查全部通过。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
