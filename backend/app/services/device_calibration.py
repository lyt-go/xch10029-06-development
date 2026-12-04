"""设备标定领域服务：管理每台设备各版本标定的有效时间窗口与边界变更。

边界变更（维修席补报标定边界提前五分钟）不允许直接改老记录了事，
必须通过「确认新边界」动作：老标定按补报边界提前废止，新版本标定转为有效，
并向新版本发放独立的复验受理号，全过程在两张标定记录上都留痕。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.calibration_work import parse_time
from app.store import store


class DeviceCalibrationService(BaseModuleService):
    MODULE = "device_calibration"
    ENTITY = "设备标定"
    OPERATION_TERM = "标定登记"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "标定编号", "设备编号", "标定版本", "标定名称", "标定依据",
        "标定生效时间", "标定失效时间", "速率边界", "标定单位", "标定人",
        "复验受理号", "标定时间", "备注说明",
    ]
    REQUIRED_FIELDS = ["标定编号", "设备编号", "标定生效时间", "速率边界"]
    STATUS_ORDER = ["待确认", "有效", "已废止"]
    ACTION_RULES = {"提交确认": "有效", "废止标定": "已废止", "确认新边界": "有效"}
    NEGATIVE_ACTIONS = ["废止标定"]

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "确认新边界":
            return self._confirm_new_boundary(entry)

        entry["status"] = target
        entry["pending"] = False
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "提交确认" and not entry.get("复验受理号"):
            entry["复验受理号"] = self._next_accept_no()
        return entry, f"{self.ENTITY}已{action}"

    def _confirm_new_boundary(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") != "待确认":
            return None, "只有待确认的新标定才能执行确认新边界"
        device_code = entry.get("设备编号", "")
        new_start = parse_time(entry.get("标定生效时间"))
        if new_start is None:
            return None, "新标定生效时间缺失或格式错误，无法确认边界"

        device = next(
            (row for row in store.rows("monitor_device") if row.get("设备编号") == device_code),
            None,
        )
        if device is None:
            return None, f"设备{device_code}不存在，标定不能挂接"

        # 同一设备上一版本标定按补报边界提前废止：失效时间对齐新标定生效时间。
        previous = [
            row for row in store.rows(self.MODULE)
            if row.get("设备编号") == device_code
            and row.get("标定编号") != entry.get("标定编号")
            and row.get("status") == "有效"
        ]
        if not previous:
            return None, f"设备{device_code}没有处于有效状态的原标定，无法确认边界替换"
        for old in previous:
            old["status"] = "已废止"
            old["标定失效时间"] = entry["标定生效时间"]
            old["abnormal"] = True
            old["备注说明"] = (
                f"{old.get('备注说明', '')}｜维修席补报边界，{entry['标定生效时间']}起提前废止"
            ).strip("｜")

        entry["status"] = "有效"
        entry["pending"] = False
        entry["abnormal"] = False
        if not entry.get("复验受理号"):
            entry["复验受理号"] = self._next_accept_no()
        return entry, (
            f"新边界已确认：{device_code}原标定{ '、'.join(old['标定编号'] for old in previous) }"
            f"于{entry['标定生效时间']}提前废止，{entry['标定编号']}生效，"
            f"复验受理号{entry['复验受理号']}"
        )

    def _next_accept_no(self) -> str:
        existing = [
            str(row.get("复验受理号", ""))
            for row in store.rows(self.MODULE)
            if row.get("复验受理号")
        ]
        sequence = 1
        for value in existing:
            match = value.rsplit("-", 1)
            if len(match) == 2 and match[1].isdigit():
                sequence = max(sequence, int(match[1]) + 1)
        return f"FY-{sequence:04d}"

    def applicable_calibration(
        self, device_code: str, observed_at: Any
    ) -> tuple[dict[str, Any] | None, str]:
        from app.services.calibration_work import pick_applicable_calibration

        parsed = parse_time(observed_at)
        if parsed is None:
            return None, "采集时间缺失或格式错误，不能以送达时间替代"
        return pick_applicable_calibration(store.rows(self.MODULE), device_code, parsed)
