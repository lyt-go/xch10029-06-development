"""校准超限复核单领域服务：位移监测结合设备校准期的超限复核入口。

一份复核单必须说清每笔读数：
- 原始速率（如 0.9cm/d）与保留符号的换算结果（9mm/d），反向读数不得并入；
- 实际采集时间与送达时间分别登记，禁止拿送达时间替代采集时间；
- 适用的设备标定编号及其有效时间窗口；其他设备的标定、无窗口覆盖的读数一律退回补证。
复核单通过「派出复测」只发出一个有效复测任务，关联设备与实际观测时段。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.calibration_work import (
    format_rate_mm_per_day,
    is_opposite_sign,
    normalize_rate_mm_per_day,
    parse_time,
    pick_applicable_calibration,
)
from app.store import store


class CalibrationReviewService(BaseModuleService):
    MODULE = "calibration_review"
    ENTITY = "校准超限复核单"
    OPERATION_TERM = "生成复核单"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "复核单号", "设备编号", "位移数据ID", "采集时间", "送达时间",
        "原始水平速率", "原始垂直速率", "换算水平速率", "换算垂直速率",
        "适用标定", "标定生效时间", "标定失效时间", "速率边界", "超限结论",
        "受理人", "受理时间", "关联复测任务", "正式采样编号", "旧签采用标定", "备注说明",
    ]
    REQUIRED_FIELDS = ["设备编号", "位移数据ID", "采集时间", "原始水平速率", "原始垂直速率"]
    STATUS_ORDER = ["待受理", "已受理", "复测中", "待确认", "已确认", "需补证"]
    ACTION_RULES = {
        "生成复核单": "已受理",
        "派出复测": "复测中",
        "标记待确认": "待确认",
        "确认正式值": "已确认",
        "退回补证": "需补证",
    }
    NEGATIVE_ACTIONS = ["退回补证"]

    def create_entry(self, values: dict[str, Any], **kwargs: Any) -> tuple[dict[str, Any] | None, list[str]]:
        self._actor = kwargs.get("actor", "")
        self._extra = kwargs.get("extra", {}) or {}
        with store.edit(self.MODULE):
            return self._create_entry(values)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        device_code = str(values["设备编号"])
        device = next(
            (row for row in store.rows("monitor_device")
             if row.get("设备编号") == device_code),
            None,
        )
        if device is None:
            return None, [f"设备{device_code}不存在，不能发起校准超限复核"]

        # 采集时间核对：必须能解析，且与原始读数登记的采集时间一致；送达时间不得替代。
        observed_at = parse_time(values.get("采集时间"))
        if observed_at is None:
            return None, ["采集时间缺失或格式错误，不能以送达时间替代采集时间"]
        delivered = parse_time(values.get("送达时间"))
        if delivered is not None and delivered < observed_at:
            return None, ["送达时间早于采集时间，时间链路不合理，需补证"]

        data_id_raw = values.get("位移数据ID")
        try:
            data_id = int(data_id_raw)
        except (TypeError, ValueError):
            return None, ["位移数据ID必须为整数"]
        reading = next(
            (row for row in store.rows("displacement_data") if row.get("id") == data_id),
            None,
        )
        if reading is None:
            return None, [f"位移数据{data_id}不存在，复核没有原始读数依据"]
        if str(reading.get("关联设备", "")) != device_code:
            return None, [f"位移数据{data_id}不属于设备{device_code}，设备与读数不匹配"]
        reading_collected = parse_time(reading.get("采集时间"))
        if reading_collected is not None and reading_collected != observed_at:
            return None, [
                f"复核采集时间{values['采集时间']}与读数实际采集时间"
                f"{reading.get('采集时间')}不一致，不能用送达时间顶替"
            ]

        horizontal_raw = values["原始水平速率"]
        vertical_raw = values["原始垂直速率"]
        horizontal = normalize_rate_mm_per_day(horizontal_raw)
        vertical = normalize_rate_mm_per_day(vertical_raw)
        if horizontal is None or vertical is None:
            return None, ["速率格式无法换算，需形如 0.9cm/d 或 -4mm/d，符号需保留"]
        # 注意：水平与垂直是同一条矢量读数的两个分量轴，方向各自独立，
        # 不做互为反向判断；反向拦截只发生在同一分量轴的不同读数之间。

        # 同一设备、同一分量轴上方向相反的读数不能合成一条，须分别复核。
        for earlier in store.rows(self.MODULE):
            if earlier.get("设备编号") != device_code or earlier.get("status") == "需补证":
                continue
            if is_opposite_sign(earlier.get("原始水平速率"), horizontal_raw):
                return None, [
                    f"与复核单{earlier.get('复核单号')}（读数{earlier.get('位移数据ID')}）"
                    "的水平速率方向相反，反向值不能合成一条读数，须分别复核"
                ]

        # 同一笔读数的两次复核碰撞：非补证状态的复核单已存在时，阻止再生成新单。
        collision = next(
            (row for row in store.rows(self.MODULE)
             if row.get("位移数据ID") == data_id
             and row.get("设备编号") == device_code
             and row.get("status") not in ("需补证",)),
            None,
        )
        if collision is not None:
            return None, [
                f"读数{data_id}已存在复核单{collision.get('复核单号')}"
                f"（{collision.get('status')}），同一笔读数不能重复生成复核单"
            ]

        calibration, reason = pick_applicable_calibration(
            store.rows("device_calibration"), device_code, observed_at
        )
        if calibration is None:
            entry = self._build_entry(
                values, data_id, observed_at, delivered, horizontal, vertical,
                calibration=None,
            )
            entry["status"] = "需补证"
            entry["pending"] = True
            entry["abnormal"] = True
            entry["超限结论"] = reason
            store.rows(self.MODULE).append(entry)
            # 挂起单据仍返回给设备管理员，错误原因随第二个返回值提示补证。
            return entry, [f"{reason}；复核单{entry['复核单号']}已挂起为需补证"]

        entry = self._build_entry(
            values, data_id, observed_at, delivered, horizontal, vertical,
            calibration=calibration,
        )
        boundary = normalize_rate_mm_per_day(calibration.get("速率边界"))
        if boundary is not None and abs(horizontal) > boundary:
            entry["超限结论"] = (
                f"换算水平速率{format_rate_mm_per_day(horizontal)}超过标定"
                f"{calibration['标定编号']}边界{calibration.get('速率边界')}，触发超限复核"
            )
            entry["abnormal"] = True
        else:
            entry["超限结论"] = (
                f"换算水平速率{format_rate_mm_per_day(horizontal)}未超过标定"
                f"{calibration['标定编号']}边界{calibration.get('速率边界')}，留存复核依据"
            )
        entry["status"] = "待受理"
        store.rows(self.MODULE).append(entry)

        reading["适用标定"] = calibration["标定编号"]
        reading["数据质量"] = "复核中"
        store.commit_other_module("displacement_data")
        return entry, []

    def _build_entry(
        self,
        values: dict[str, Any],
        data_id: int,
        observed_at: datetime,
        delivered: datetime | None,
        horizontal: float,
        vertical: float,
        calibration: dict[str, Any] | None,
    ) -> dict[str, Any]:
        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        }
        entry.update({field: values.get(field, "") for field in self.LIST_FIELDS})
        entry["复核单号"] = values.get("复核单号") or self._next_review_no()
        entry["位移数据ID"] = data_id
        entry["采集时间"] = observed_at.strftime("%Y-%m-%d %H:%M")
        entry["送达时间"] = delivered.strftime("%Y-%m-%d %H:%M") if delivered else values.get("送达时间", "")
        entry["换算水平速率"] = format_rate_mm_per_day(horizontal)
        entry["换算垂直速率"] = format_rate_mm_per_day(vertical)
        if calibration is not None:
            entry["适用标定"] = calibration["标定编号"]
            entry["标定生效时间"] = calibration.get("标定生效时间", "")
            entry["标定失效时间"] = calibration.get("标定失效时间", "")
            entry["速率边界"] = calibration.get("速率边界", "")
            entry["旧签采用标定"] = calibration["标定编号"]
        else:
            entry["适用标定"] = ""
            entry["旧签采用标定"] = entry.get("旧签采用标定", "")
        entry["受理人"] = values.get("受理人") or self._actor or "设备管理员"
        entry["受理时间"] = values.get("受理时间") or self._now_text()
        entry["关联复测任务"] = entry.get("关联复测任务", "")
        entry["正式采样编号"] = entry.get("正式采样编号", "")
        entry["pending"] = True
        entry["abnormal"] = False
        return entry

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "派出复测":
            return self._dispatch_retest(entry)
        if action == "确认正式值":
            return self._confirm_official(entry)

        entry["status"] = target
        entry["pending"] = target not in ("已确认",)
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}{entry.get('复核单号')}已{action}"

    def _dispatch_retest(
        self, entry: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") not in ("已受理", "待受理", "复测中"):
            return None, f"复核单{entry.get('复核单号')}当前{entry.get('status')}，不能派出复测"
        if not entry.get("适用标定"):
            return None, "缺少可靠标定依据，先退回补证后才能派出复测"
        active = next(
            (row for row in store.rows("retest_task")
             if row.get("关联复核单") == entry.get("复核单号")
             and row.get("status") in ("待领取", "已领单", "采样中", "待登记")),
            None,
        )
        if active is not None:
            return None, (
                f"复核单{entry['复核单号']}已有有效复测任务{active.get('任务编号')}"
                f"（{active.get('status')}），一份复核单只能发出一个有效复测任务"
            )

        observed_at = parse_time(entry.get("采集时间"))
        window_end = self._window_end(observed_at)
        task_rows = store.rows("retest_task")
        task = {
            "id": max((int(row.get("id", 0)) for row in task_rows), default=0) + 1,
            "任务编号": self._next_task_no(),
            "关联复核单": entry["复核单号"],
            "设备编号": entry["设备编号"],
            "复验受理号": self._accept_no_for(entry["适用标定"]),
            "观测时段开始": entry["采集时间"],
            "观测时段结束": window_end,
            "适用标定": entry["适用标定"],
            "领单人": "",
            "领取时间": "",
            "采样开始时间": "",
            "登记时间": "",
            "status": "待领取",
            "pending": True,
            "abnormal": False,
            "备注说明": f"由复核单{entry['复核单号']}派出，关联设备{entry['设备编号']}与实际观测时段",
        }
        task_rows.append(task)
        store.commit_other_module("retest_task")
        entry["关联复测任务"] = task["任务编号"]
        entry["status"] = "复测中"
        entry["pending"] = True
        return entry, (
            f"复测任务{task['任务编号']}已派出：设备{entry['设备编号']}，"
            f"观测时段{entry['采集时间']} ~ {window_end}，适用标定{entry['适用标定']}"
        )

    def _confirm_official(
        self, entry: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") not in ("待确认", "复测中"):
            return None, f"复核单{entry.get('复核单号')}当前{entry.get('status')}，不能确认正式值"
        sample_no = entry.get("正式采样编号")
        if not sample_no:
            return None, "尚无已受理的复测采样，不能确认正式值"
        sample = next(
            (row for row in store.rows("retest_sample")
             if row.get("采样编号") == sample_no),
            None,
        )
        if sample is None or sample.get("status") != "已受理":
            return None, f"采样{sample_no}未受理，不能作为正式复验值"
        others = [
            row for row in store.rows("retest_sample")
            if row.get("关联复核单") == entry.get("复核单号")
            and row.get("采样编号") != sample_no
            and row.get("status") == "已受理"
        ]
        if others:
            return None, "一次复核不能同时确认两个不同采样作为正式值"
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["超限结论"] = (
            f"正式复验值采用{sample_no}（{sample.get('适用标定')}），"
            f"旧签采用标定{entry.get('旧签采用标定')}留痕"
        )
        reading = next(
            (row for row in store.rows("displacement_data")
             if row.get("id") == entry.get("位移数据ID")),
            None,
        )
        if reading is not None:
            reading["适用标定"] = sample.get("适用标定")
            reading["数据质量"] = "已复核确认"
            store.commit_other_module("displacement_data")
        return entry, f"复核单{entry['复核单号']}已确认正式采样{sample_no}"

    def _accept_no_for(self, calibration_no: str) -> str:
        calibration = next(
            (row for row in store.rows("device_calibration")
             if row.get("标定编号") == calibration_no),
            None,
        )
        return str(calibration.get("复验受理号", "")) if calibration else ""

    @staticmethod
    def _window_end(observed_at: datetime | None) -> str:
        if observed_at is None:
            return ""
        from datetime import timedelta

        return (observed_at + timedelta(hours=4)).strftime("%Y-%m-%d %H:%M")

    def _next_review_no(self) -> str:
        existing = [
            str(row.get("复核单号", "")) for row in store.rows(self.MODULE)
            if row.get("复核单号")
        ]
        sequence = len(existing) + 1
        while f"CR-{sequence:04d}" in existing:
            sequence += 1
        return f"CR-{sequence:04d}"

    def _next_task_no(self) -> str:
        existing = [
            str(row.get("任务编号", "")) for row in store.rows("retest_task")
            if row.get("任务编号")
        ]
        sequence = len(existing) + 1
        while f"RT-{sequence:04d}" in existing:
            sequence += 1
        return f"RT-{sequence:04d}"

    @staticmethod
    def _now_text() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M")
