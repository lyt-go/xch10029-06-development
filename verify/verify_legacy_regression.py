"""原有 18 个模块的通用流程回归：列表、登记、动作、跨模块聚合端点依赖的 store 行为。

改造点（store.edit 跨模块缓存、commit_other_module、base 的 actor/extra）
不能影响任何既有模块的登记与状态流转。
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("WORKBENCH_DB", "/tmp/wb-regress.sqlite3")
sys.path.insert(0, "/workspace/backend")

from app.services import SERVICES  # noqa: E402
from app.store import store  # noqa: E402

NEW_MODULES = {"device_calibration", "calibration_review", "retest_task", "retest_sample"}
PASS = 0
FAIL = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ✅ {label}")
    else:
        FAIL += 1
        print(f"  ❌ {label} {detail}")


def main() -> int:
    legacy = [key for key in SERVICES if key not in NEW_MODULES]
    check("既有模块仍是18个", len(legacy) == 18)

    print("== 1. 每个既有模块都能列表读取 ==")
    for key in legacy:
        svc = SERVICES[key]
        items, total = svc.list_entries(page=1, size=5)
        check(f"{key} 列表可读(total={total})", isinstance(items, list) and total >= 0)

    print("== 2. 通用登记 + 动作流转（抽查4个模块） ==")
    # 隐患点
    hp, missing = SERVICES["hazard_point"].create_entry({
        "隐患点编号": "HP-T-01", "灾害类型": "滑坡", "地理位置": "回归测试点",
    }, actor="回归员")
    check("隐患点登记成功并记录初始状态", hp is not None and hp["status"] == "待登记", str(missing))
    entry, msg = SERVICES["hazard_point"].run_action(hp["id"], "确认登记", actor="回归员")
    check("隐患点确认登记流转", entry is not None and entry["status"] == "已登记", msg)

    # 监测设备
    dev, missing = SERVICES["monitor_device"].create_entry({
        "设备编号": "MD-T-01", "设备类型": "GNSS位移计", "安装位置": "回归墩",
    })
    check("监测设备登记成功", dev is not None, str(missing))
    entry, msg = SERVICES["monitor_device"].run_action(dev["id"], "安装注册")
    check("监测设备安装注册流转", entry is not None and entry["status"] == "正常运行", msg)

    # 位移数据：新速率换算对既有模块同样生效
    disp, missing = SERVICES["displacement_data"].create_entry({
        "关联设备": "MD-T-01", "水平位移": "1.2cm/d", "垂直位移": "-0.3cm/d",
        "采集时间": "2026-12-03 08:00",
    })
    check("位移数据登记并自动换算保留符号",
          disp is not None and disp["水平位移"] == "12mm/d" and disp["垂直位移"] == "-3mm/d",
          str(missing))

    # 降雨记录
    rain, missing = SERVICES["rainfall_record"].create_entry({
        "监测站点": "回归站", "小时雨量": "5mm", "日累计雨量": "12mm",
    })
    check("降雨记录登记成功", rain is not None, str(missing))
    entry, msg = SERVICES["rainfall_record"].run_action(rain["id"], "录入数据")
    check("降雨记录动作流转", entry is not None and entry["status"] == "正常降雨", msg)

    print("== 3. 跨模块聚合仍可用（store 改造后） ==")
    chain = store.cross_module_chain("HP-25001")
    check("HP-25001 数据链路聚合非空", bool(chain) and "monitor_device" in chain)
    overview = store.overview()
    check("overview 卡片与模块统计正常",
          len(overview["cards"]) == 4 and len(overview["modules"]) == 22)
    dashboard = store.risk_dashboard()
    check("风险仪表板聚合正常", "risk_distribution" in dashboard and "abnormal_devices" in dashboard)

    print("== 4. 非法动作仍被拒绝 ==")
    entry, msg = SERVICES["hazard_point"].run_action(hp["id"], "不存在的动作")
    check("未知动作被拒绝", entry is None and "可执行范围" in msg)

    print("== 5. 缺必填字段仍被拒绝 ==")
    entry, missing = SERVICES["monitor_device"].create_entry({"设备类型": "裂缝计"})
    check("缺必填字段登记失败", entry is None and "设备编号" in missing)

    print(f"\n结果：通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
