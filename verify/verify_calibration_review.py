"""校准超限复核业务闭环端到端验证（场景脚本，非生产代码）。

覆盖题目要求的全部规则：
1. 速率换算保留符号：0.9cm/d -> 9mm/d，方向相反的值不能合成一条读数；
2. 采集时间核对：送达时间不能替代采集时间；
3. 每个读数说明适用标定及有效时间；其他设备标定（DS-519）不能用于 MD-371；
   无可靠标定依据的读数挂「需补证」；
4. 复核单只发出一个有效复测任务，关联设备和实际观测时段；
5. 同一笔读数两次复核碰撞拦截；
6. 原现场员凭 DS-518 原标定受理号领取 RT-371-01 并停在出发前；
7. 维修席补报边界提前五分钟 -> 确认新边界 -> 第二位监测员申请按新边界重测改派；
8. 两人各尝试登记结果：核谁负责、哪项采样能并入正式复验、旧签采用标定留痕；
9. 一次复核不能同时确认两个不同采样为正式值。
"""
from __future__ import annotations

import os
import sys
import traceback

os.environ.setdefault("WORKBENCH_DB", "/tmp/wb-verify.sqlite3")

sys.path.insert(0, "/workspace/backend")

from app.services import SERVICES  # noqa: E402
from app.services.calibration_work import (  # noqa: E402
    format_rate_mm_per_day,
    is_opposite_sign,
    normalize_rate_mm_per_day,
    parse_time,
)
from app.store import store  # noqa: E402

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


def expect_fail(label: str, result, fragment: str) -> None:
    entry, message = result
    if isinstance(message, (list, tuple)):
        joined = "；".join(str(item) for item in message)
    else:
        joined = str(message)
    ok = entry is None and fragment in joined
    check(label, ok, f"got entry={entry}, message={joined}")


def main() -> int:
    review_svc = SERVICES["calibration_review"]
    task_svc = SERVICES["retest_task"]
    sample_svc = SERVICES["retest_sample"]
    calib_svc = SERVICES["device_calibration"]
    disp_svc = SERVICES["displacement_data"]

    print("== 0. 种子数据核对 ==")
    devices = {r["设备编号"]: r for r in store.rows("monitor_device")}
    check("MD-371 与 MD-372 已建档", "MD-371" in devices and "MD-372" in devices)
    calibs = store.rows("device_calibration")
    by_no = {r["标定编号"]: r for r in calibs}
    check("DS-518 原标定V1仍有效待边界替换、新标定V2待确认",
          by_no["DS-518-V1"]["status"] == "有效" and by_no["DS-518-V2"]["status"] == "待确认")
    check("DS-519 独立有效且属于MD-372",
          by_no["DS-519-V1"]["status"] == "有效" and by_no["DS-519-V1"]["设备编号"] == "MD-372")
    seeded_review = store.rows("calibration_review")[0]
    seeded_task = store.rows("retest_task")[0]
    check("种子复核单 CR-371-01 关联读数6、旧签采用DS-518-V1",
          seeded_review["复核单号"] == "CR-371-01"
          and seeded_review["位移数据ID"] == 6
          and seeded_review["旧签采用标定"] == "DS-518-V1")
    check("种子复测任务 RT-371-01 已由赵现场领单、未采样",
          seeded_task["任务编号"] == "RT-371-01"
          and seeded_task["领单人"] == "赵现场"
          and seeded_task["status"] == "已领单"
          and not seeded_task["采样开始时间"])

    print("== 1. 速率换算保留符号 ==")
    check("0.9cm/d 换算为 9mm/d",
          normalize_rate_mm_per_day("0.9cm/d") == 9.0
          and format_rate_mm_per_day(normalize_rate_mm_per_day("0.9cm/d")) == "9mm/d")
    check("-0.4cm/d 换算为 -4mm/d（符号保留）",
          normalize_rate_mm_per_day("-0.4cm/d") == -4.0)
    check("方向相反判定：9mm/d 与 -9mm/d 反向",
          is_opposite_sign("0.9cm/d", "-0.9cm/d"))
    check("同方向不判定为反向", not is_opposite_sign("9mm/d", "4mm/d"))

    print("== 2. 位移读数登记：符号与时间校验 ==")
    ok_entry, missing = disp_svc.create_entry({
        "关联设备": "MD-371", "水平位移": "1.1cm/d", "垂直位移": "-0.2cm/d",
        "采集时间": "2026-12-01 10:00", "送达时间": "2026-12-01 10:30",
    })
    check("带符号cm/d读数登记时自动换算为mm/d",
          ok_entry is not None and ok_entry["水平位移"] == "11mm/d"
          and ok_entry["垂直位移"] == "-2mm/d", str(missing))
    expect_fail("无法解析的速率被拒绝",
                disp_svc.create_entry({
                    "关联设备": "MD-371", "水平位移": "很快", "垂直位移": "-1mm/d",
                    "采集时间": "2026-12-01 10:00",
                }), "速率格式")

    print("== 3. 生成复核单：换算、采集时间、标定窗口 ==")
    # 3.1 正常复核（用读数6的字段重新构造一笔新读数，避免与种子单碰撞）
    new_reading, _ = disp_svc.create_entry({
        "关联设备": "MD-371", "水平位移": "0.9cm/d", "垂直位移": "-0.4cm/d",
        "采集时间": "2026-12-02 08:00", "送达时间": "2026-12-02 09:00",
    })
    # 先确认 V2，使 12-02 时刻存在有效标定
    v2 = next(r for r in calibs if r["标定编号"] == "DS-518-V2")
    # 注意：正式场景中确认新边界在第6步；这里先复原——改用尚未确认前的窗口测试需补证
    print("  -- 3.1 新边界未确认时，采集时刻无有效标定 -> 需补证")
    entry, message = review_svc.create_entry({
        "设备编号": "MD-371", "位移数据ID": new_reading["id"],
        "采集时间": "2026-12-02 08:00", "送达时间": "2026-12-02 09:00",
        "原始水平速率": "0.9cm/d", "原始垂直速率": "-0.4cm/d",
    }, actor="设备管理员")
    check("无可靠标定依据时复核单挂需补证并留痕",
          entry is not None and entry["status"] == "需补证" and "需补证" in str(message), str(message))
    pending = [r for r in store.rows("calibration_review") if r["status"] == "需补证"]
    check("补证单已留痕且换算仍保留符号",
          bool(pending) and pending[-1]["换算水平速率"] == "9mm/d"
          and pending[-1]["换算垂直速率"] == "-4mm/d")

    print("  -- 3.2 送达时间不能替代采集时间")
    expect_fail("送达时间早于采集时间被拦截",
                review_svc.create_entry({
                    "设备编号": "MD-371", "位移数据ID": new_reading["id"],
                    "采集时间": "2026-12-02 08:00", "送达时间": "2026-12-01 08:00",
                    "原始水平速率": "0.9cm/d", "原始垂直速率": "-0.4cm/d",
                }), "送达时间")
    expect_fail("采集时间与读数实际采集时间不符被拦截",
                review_svc.create_entry({
                    "设备编号": "MD-371", "位移数据ID": new_reading["id"],
                    "采集时间": "2026-12-02 08:30",
                    "原始水平速率": "0.9cm/d", "原始垂直速率": "-0.4cm/d",
                }), "实际采集时间")

    print("  -- 3.3 其他设备标定不能用于 MD-371")
    # 构造一笔 MD-372 的读数，复核时尝试挂 DS-518（MD-371 的标定）
    md372_reading, _ = disp_svc.create_entry({
        "关联设备": "MD-372", "水平位移": "0.7cm/d", "垂直位移": "-0.1cm/d",
        "采集时间": "2026-12-02 08:00", "送达时间": "2026-12-02 08:20",
    })
    entry_372, msg_372 = review_svc.create_entry({
        "设备编号": "MD-372", "位移数据ID": md372_reading["id"],
        "采集时间": "2026-12-02 08:00", "送达时间": "2026-12-02 08:20",
        "原始水平速率": "0.7cm/d", "原始垂直速率": "-0.1cm/d",
    }, actor="设备管理员")
    check("MD-372 复核自动适用本设备DS-519而非DS-518",
          entry_372 is not None and entry_372["适用标定"] == "DS-519-V1", msg_372)

    print("  -- 3.4 同一分量轴方向相反的两条读数不能合成一条")
    opposite_reading, _ = disp_svc.create_entry({
        "关联设备": "MD-372", "水平位移": "-0.7cm/d", "垂直位移": "0.1cm/d",
        "采集时间": "2026-12-02 10:00", "送达时间": "2026-12-02 10:20",
    })
    expect_fail("水平轴反向读数复核被拒绝合并",
                review_svc.create_entry({
                    "设备编号": "MD-372", "位移数据ID": opposite_reading["id"],
                    "采集时间": "2026-12-02 10:00", "送达时间": "2026-12-02 10:20",
                    "原始水平速率": "-0.7cm/d", "原始垂直速率": "0.1cm/d",
                }), "方向相反")

    print("== 4. 同一笔读数两次复核碰撞 ==")
    # 种子 CR-371-01 已占用读数6
    expect_fail("读数6重复生成复核单被拦截",
                review_svc.create_entry({
                    "设备编号": "MD-371", "位移数据ID": 6,
                    "采集时间": "2026-12-01 08:00", "送达时间": "2026-12-01 09:10",
                    "原始水平速率": "0.9cm/d", "原始垂直速率": "-0.4cm/d",
                }), "重复生成复核单")

    print("== 5. 一份复核单只能发出一个有效复测任务 ==")
    expect_fail("CR-371-01 已有 RT-371-01，重复派单被拦截",
                review_svc.run_action(1, "派出复测"), "一个有效复测任务")
    # 复核单走完闭环后允许再次派单：先模拟无任务在途的新复核单派单链路
    fresh_reading, _ = disp_svc.create_entry({
        "关联设备": "MD-372", "水平位移": "0.65cm/d", "垂直位移": "-0.2cm/d",
        "采集时间": "2026-12-02 14:00", "送达时间": "2026-12-02 14:10",
    })
    fresh_review, msg = review_svc.create_entry({
        "设备编号": "MD-372", "位移数据ID": fresh_reading["id"],
        "采集时间": "2026-12-02 14:00", "送达时间": "2026-12-02 14:10",
        "原始水平速率": "0.65cm/d", "原始垂直速率": "-0.2cm/d",
    }, actor="设备管理员")
    check("MD-372新复核单生成并适用DS-519",
          fresh_review is not None and fresh_review["适用标定"] == "DS-519-V1", msg)
    dispatched, msg = review_svc.run_action(fresh_review["id"], "派出复测")
    check("复核单可派出唯一复测任务，带设备与观测时段",
          dispatched is not None and dispatched["关联复测任务"]
          and dispatched["status"] == "复测中", msg)
    check("任务关联设备与实际观测时段",
          seeded_task["设备编号"] == "MD-371"
          and seeded_task["观测时段开始"] == "2026-12-01 08:00"
          and seeded_task["观测时段结束"] == "2026-12-01 12:00")

    print("== 6. 原现场员领取 DS-518 复测并停在出发前 ==")
    # 种子任务已由赵现场领单；验证非领单人不能操作、出发前状态约束
    expect_fail("非领单人孙监测不能领取赵现场的任务",
                task_svc.run_action(1, "领取复测", actor="孙监测"), "不能重复领取")
    check("任务停在出发前（已领单、无采样开始时间）",
          seeded_task["status"] == "已领单" and not seeded_task["采样开始时间"])
    expect_fail("未出发不能登记结果",
                task_svc.run_action(1, "登记结果", actor="赵现场"), "尚未出发采样")

    print("== 7. 维修席确认新边界（提前五分钟），第二位监测员申请重测 ==")
    v2_before = store.find("device_calibration", 2)
    check("确认前 V2 待确认、无复验受理号",
          v2_before["status"] == "待确认" and not v2_before["复验受理号"])
    entry, msg = calib_svc.run_action(2, "确认新边界", actor="设备管理员")
    v1_after = store.find("device_calibration", 1)
    check("V2 生效并取得复验受理号",
          entry is not None and entry["status"] == "有效" and bool(entry["复验受理号"]), msg)
    check("V1 失效时间提前到 07:55（新边界生效时刻）",
          v1_after["status"] == "已废止" and v1_after["标定失效时间"] == "2026-12-01 07:55")
    check("读数6采集时刻08:00落在V2窗口、不再被V1覆盖",
          parse_time("2026-12-01 08:00") >= parse_time(v2_before["标定生效时间"]))

    print("  -- 7.1 新标定生效后，此前需补证的复核单可恢复（重新生成）")
    entry_re, msg_re = review_svc.create_entry({
        "设备编号": "MD-371", "位移数据ID": new_reading["id"],
        "采集时间": "2026-12-02 08:00", "送达时间": "2026-12-02 09:00",
        "原始水平速率": "0.9cm/d", "原始垂直速率": "-0.4cm/d",
    }, actor="设备管理员")
    check("新边界确认后复核单适用 DS-518-V2",
          entry_re is not None and entry_re["适用标定"] == "DS-518-V2", msg_re)

    print("  -- 7.2 第二位监测员孙监测申请按新边界重测（改派）")
    entry, msg = task_svc.run_action(1, "申请改派", actor="孙监测")
    check("改派生成新任务并核派给孙监测",
          entry is not None and entry["领单人"] == "孙监测"
          and entry["适用标定"] == "DS-518-V2"
          and entry["status"] == "已领单", msg)
    old_task = store.find("retest_task", 1)
    check("原任务 RT-371-01 标记已改派但保留回查",
          old_task["status"] == "已改派")
    review_row = store.find("calibration_review", 1)
    check("复核单改指向新任务且记录新边界结论",
          review_row["关联复测任务"] == entry["任务编号"]
          and "DS-518-V2" in review_row["适用标定"])
    new_task_no = entry["任务编号"]
    new_task_id = entry["id"]

    print("  -- 7.3 标定未变化时改派被拒绝")
    expect_fail("按同一标定再次改派被拦截",
                task_svc.run_action(new_task_id, "申请改派", actor="孙监测"),
                "标定未变化")

    print("== 8. 两人各尝试登记结果，核谁负责、哪项采样可并入正式复验 ==")
    # 赵现场仍持旧任务（已改派），尝试登记：旧任务可回查但不再接受采样
    expect_fail("赵现场登记已改派旧任务被拒绝",
                sample_svc.create_entry({
                    "关联任务": "RT-371-01", "设备编号": "MD-371",
                    "采样时间": "2026-12-01 09:00", "送达时间": "2026-12-01 09:30",
                    "水平速率": "0.85cm/d", "垂直速率": "-0.35cm/d",
                    "适用标定": "DS-518-V2", "登记人": "赵现场",
                }), "不在可登记状态")

    # 孙监测是新任务领单人：先出发
    entry, msg = task_svc.run_action(new_task_id, "出发采样", actor="孙监测")
    check("孙监测带队出发，新任务进入采样中",
        entry is not None and entry["status"] == "采样中", msg)

    print("  -- 8.1 采样窗口/标定/设备校验")
    expect_fail("采样时间超出观测时段被拒绝",
                sample_svc.create_entry({
                    "关联任务": new_task_no, "设备编号": "MD-371",
                    "采样时间": "2026-12-01 13:00",
                    "水平速率": "0.85cm/d", "垂直速率": "-0.35cm/d",
                    "适用标定": "DS-518-V2", "登记人": "孙监测",
                }), "观测时段")
    expect_fail("用 MD-372 的 DS-519 登记 MD-371 采样被拒绝",
                sample_svc.create_entry({
                    "关联任务": new_task_no, "设备编号": "MD-371",
                    "采样时间": "2026-12-01 09:00",
                    "水平速率": "0.85cm/d", "垂直速率": "-0.35cm/d",
                    "适用标定": "DS-519-V1", "登记人": "孙监测",
                }), "不能用于MD-371")
    expect_fail("非领单人赵现场抢登记被拒绝",
                sample_svc.create_entry({
                    "关联任务": new_task_no, "设备编号": "MD-371",
                    "采样时间": "2026-12-01 09:00",
                    "水平速率": "0.85cm/d", "垂直速率": "-0.35cm/d",
                    "适用标定": "DS-518-V2", "登记人": "赵现场",
                }), "不能登记")

    print("  -- 8.2 孙监测登记合规采样并受理为正式复验")
    sample_entry, missing = sample_svc.create_entry({
        "关联任务": new_task_no, "设备编号": "MD-371",
        "采样时间": "2026-12-01 09:00", "送达时间": "2026-12-01 09:25",
        "水平速率": "0.85cm/d", "垂直速率": "-0.35cm/d",
        "适用标定": "DS-518-V2", "登记人": "孙监测",
    })
    check("合规采样登记成功且换算保留符号",
          sample_entry is not None and sample_entry["水平速率"] == "8.5mm/d"
          and sample_entry["垂直速率"] == "-3.5mm/d", str(missing))
    entry, msg = sample_svc.run_action(sample_entry["id"], "受理采样", actor="设备管理员")
    check("先登记者采样受理并入正式复验",
          entry is not None and entry["status"] == "已受理", msg)
    review_row = store.find("calibration_review", 1)
    check("复核单正式采样编号回写、旧签标定DS-518-V1留痕",
          review_row["正式采样编号"] == sample_entry["采样编号"]
          and review_row["旧签采用标定"] == "DS-518-V1"
          and review_row["适用标定"] == "DS-518-V2")
    task_row = store.find("retest_task", new_task_id)
    check("新任务随采样受理转为已登记", task_row["status"] == "已登记")

    print("  -- 8.3 赵现场随后再尝试登记：一次复核只能有一个正式值")
    # 路径一：任务随首笔受理转为已登记，第二笔在任务状态关口即被拦下
    expect_fail("正式值已占后第二笔采样在任务关口被拦截",
                sample_svc.create_entry({
                    "关联任务": new_task_no, "设备编号": "MD-371",
                    "采样时间": "2026-12-01 09:30",
                    "水平速率": "0.8cm/d", "垂直速率": "-0.3cm/d",
                    "适用标定": "DS-518-V2", "登记人": "孙监测",
                }), "不在可登记状态")
    # 路径二：入口守卫单测——在途任务 + 复核单已有正式采样时，create 入口直接驳回。
    # 用 section 5 派出的 MD-372 在途任务，领取并出发后，人为给其复核单挂正式采样。
    md372_task = next(
        r for r in store.rows("retest_task")
        if r["设备编号"] == "MD-372" and r["status"] == "待领取"
    )
    task_svc.run_action(md372_task["id"], "领取复测", actor="钱监测")
    task_svc.run_action(md372_task["id"], "出发采样", actor="钱监测")
    md372_review_no = md372_task["关联复核单"]
    with store.edit("calibration_review"):
        # 必须在事务内重新取记录，事务外的对象与事务快照不是同一个列表。
        target = next(
            r for r in store.rows("calibration_review")
            if r["复核单号"] == md372_review_no
        )
        target["正式采样编号"] = "RS-SEED"
    expect_fail("在途任务但复核单已有正式采样，入口直接驳回第二笔",
                sample_svc.create_entry({
                    "关联任务": md372_task["任务编号"], "设备编号": "MD-372",
                    "采样时间": md372_task["观测时段开始"],
                    "水平速率": "0.6cm/d", "垂直速率": "-0.2cm/d",
                    "适用标定": "DS-519-V1", "登记人": "钱监测",
                }), "一次复核不能同时确认")
    check("正式采样唯一：CR-371-01 仅有一笔已受理采样",
          sum(1 for r in store.rows("retest_sample")
              if r.get("关联复核单") == "CR-371-01" and r.get("status") == "已受理") == 1)

    print("== 9. 复核单确认正式值 ==")
    entry, msg = review_svc.run_action(1, "确认正式值", actor="设备管理员")
    check("复核单确认正式采样后闭环",
          entry is not None and entry["status"] == "已确认", msg)
    reading6 = store.find("displacement_data", 6)
    check("原始读数6回写适用标定V2、质量已复核确认",
          reading6["适用标定"] == "DS-518-V2" and reading6["数据质量"] == "已复核确认")

    print(f"\n结果：通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        raise SystemExit(2)
