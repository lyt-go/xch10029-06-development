# 地质灾害隐患点管理系统

地质工程师、监测员和应急指挥员共同管理地质灾害隐患点巡查监测，记录变形数据和触发因素，核验预警等级后启动应急响应方案。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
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
| 隐患点登记 | `hazard_point` | 隐患点 | 隐患点编号、灾害类型、地理位置 |
| 监测设备 | `monitor_device` | 仪器档案 | 设备编号、设备类型、安装位置 |
| 设备标定 | `device_calibration` | 设备标定 | 标定编号、设备编号、标定有效时间、速率边界、复验受理号 |
| 位移监测 | `displacement_data` | 位移数据 | 关联设备、水平/垂直位移、采集时间、送达时间、适用标定 |
| 校准超限复核 | `calibration_review` | 校准超限复核单 | 复核单号、换算速率、采集/送达时间、适用标定及有效期、正式采样 |
| 复测任务 | `retest_task` | 复测任务 | 任务编号、关联设备、观测时段、适用标定、领单人 |
| 复测采样 | `retest_sample` | 复测采样 | 采样编号、采样时间、带符号速率、适用标定、登记人 |
| 降雨记录 | `rainfall_record` | 降雨数据 | 监测站点、小时雨量、日累计雨量 |
| 巡查路线 | `patrol_route` | 巡查方案 | 路线名称、途经隐患点、巡查周期 |
| 现场检查 | `site_inspect` | 检查记录 | 检查隐患点、检查项目、检查结果 |
| 应急方案 | `emergency_plan` | 应急预案 | 方案名称、适用灾种、响应级别 |
| 疏散演练 | `evacuation_drill` | 演练记录 | 演练方案、演练区域、参与人数 |
| 预警发布 | `early_warning` | 预警信息 | 预警编号、隐患点、预警等级 |
| 避让搬迁 | `relocate_record` | 搬迁档案 | 隐患点、受威胁户数、受威胁人数 |
| 地质调查 | `geology_survey` | 调查报告 | 调查区域、地层岩性、构造特征 |
| 专家评审 | `expert_review` | 评审意见 | 评审项目、评审专家、评审意见 |
| 工程治理 | `engineering_treat` | 治理工程 | 关联隐患点、工程类型、承建单位 |
| 资金拨付 | `fund_allocate` | 资金台账 | 项目名称、资金来源、申请金额 |
| 无人机巡查 | `drone_survey` | 航拍任务 | 任务区域、飞行路线、拍摄分辨率 |
| 卫星InSAR | `satellite_insar` | 形变分析 | 分析区域、数据源、形变速率 |
| 科普宣传 | `public_education` | 宣传活动 | 活动主题、宣传形式、受众群体 |
| 值班安排 | `duty_schedule` | 值班记录 | 值班人员、值班时段、值班区域 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
- 跨模块写回必须在同一事务内经 `store.commit_other_module()` 落库，禁止嵌套 `store.edit()`，
  否则先提交的模块会被外层事务的旧快照覆盖。

## 校准超限复核业务规则

位移监测结合设备校准期做超限复核，入口在「校准超限复核」模块：

- **速率换算保留符号**：`0.9cm/d` 换算为 `9mm/d`，负号随分量保留；同一分量轴上方向相反的
  两条读数不能合成一条，必须分别复核（水平、垂直分量互不判反向）。
- **采集时间不可替代**：采集时间以现场实际观测时刻为准，用于标定窗口判断；送达时间只做追溯，
  早于采集时间或与原始读数采集时间不一致的复核直接退回。
- **标定适用判定**：每笔读数必须说明适用的本设备标定编号及有效时间窗口（左闭右开）；
  其他设备的标定（如 DS-519 不能用于 MD-371）一律拒绝；无有效窗口覆盖的读数挂「需补证」。
- **复核单唯一任务**：一份复核单只发出一个有效复测任务，关联设备与实际观测时段；
  同一笔读数重复生成复核单会被碰撞拦截。
- **边界变更留痕**：维修席补报新边界后，由设备管理员执行「确认新边界」，原标定按新边界
  提前废止、新标定生效并发放复验受理号；第二位监测员可凭新标定「申请改派」，
  原任务标记已改派但保留回查。
- **正式采样唯一**：只有任务领单人能登记采样，采样须落在观测时段且被适用标定窗口覆盖；
  先成功受理者占位为正式复验值，一次复核不能同时确认两个不同采样。

验证脚本位于 `verify/`（使用独立临时库，`python -I` 运行）：

```bash
WORKBENCH_DB=/tmp/wb-verify.sqlite3 python -I verify/verify_calibration_review.py
WORKBENCH_DB=/tmp/wb-regress.sqlite3 python -I verify/verify_legacy_regression.py
```
