"""复测任务领域服务：校准超限复核单只发出一个有效复测任务。

任务关联具体设备与实际观测时段；原任务可继续回查，新界限要求重测时，
通过「申请改派」生成挂新标定的新任务，并核派给申请人。
一次复核下同一时刻只允许一个处于执行链路（已领单/采样中/待登记）的任务。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.calibration_work import parse_time
from app.store import store


class RetestTaskService(BaseModuleService):
    MODULE = "retest_task"
    ENTITY = "复测任务"
    OPERATION_TERM = "派出任务"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "任务编号", "关联复核单", "设备编号", "复验受理号",
        "观测时段开始", "观测时段结束", "适用标定", "领单人", "领取时间",
        "采样开始时间", "登记时间", "备注说明",
    ]
    REQUIRED_FIELDS = ["关联复核单", "设备编号", "观测时段开始", "观测时段结束", "适用标定"]
    STATUS_ORDER = ["待领取", "已领单", "采样中", "待登记", "已登记", "已改派"]
    ACTION_RULES = {
        "领取复测": "已领单",
        "出发采样": "采样中",
        "登记结果": "待登记",
        "确认登记": "已登记",
        "申请改派": "已改派",
    }
    NEGATIVE_ACTIONS = []
    ACTIVE_STATUSES = ("待领取", "已领单", "采样中", "待登记")

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit(self.MODULE):
            return self._create_entry(values)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        review_no = str(values["关联复核单"])
        review = next(
            (row for row in store.rows("calibration_review")
             if row.get("复核单号") == review_no),
            None,
        )
        if review is None:
            return None, ["关联复核单不存在，不能派出复测任务"]
        # 同一笔复核只能有一个有效复测任务，避免两次复核撞车后重复派单。
        conflict = next(
            (row for row in store.rows(self.MODULE)
             if row.get("关联复核单") == review_no and row.get("status") in self.ACTIVE_STATUSES),
            None,
        )
        if conflict is not None:
            return None, [
                f"复核单{review_no}已有有效复测任务{conflict.get('任务编号')}"
                f"（{conflict.get('status')}），不能重复派出"
            ]
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = "待领取"
        entry["pending"] = True
        entry["abnormal"] = False
        if not entry.get("任务编号"):
            entry["任务编号"] = self._next_task_no()
        rows.append(entry)

        review["关联复测任务"] = entry["任务编号"]
        store.commit_other_module("calibration_review")
        return entry, []

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        actor = str(self._actor or "").strip()
        if action == "领取复测":
            if entry["status"] != "待领取":
                return None, f"任务{entry['任务编号']}当前为{entry['status']}，不能重复领取"
            entry["领单人"] = actor or "现场值班员"
            entry["领取时间"] = self._now_text()
        elif action == "出发采样":
            if entry["status"] != "已领单":
                return None, f"任务{entry['任务编号']}须先领取且停在出发前，当前{entry['status']}"
            entry["采样开始时间"] = self._now_text()
        elif action == "登记结果":
            if entry["status"] != "采样中":
                return None, (
                    f"任务{entry['任务编号']}尚未出发采样（当前{entry['status']}），"
                    "停在出发前的任务不能登记结果"
                )
            entry["登记时间"] = self._now_text()
        elif action == "确认登记":
            if entry["status"] != "待登记":
                return None, f"任务{entry['任务编号']}须先登记结果，当前{entry['status']}"
            entry["登记时间"] = entry.get("登记时间") or self._now_text()
        elif action == "申请改派":
            return self._reassign(entry, actor)

        entry["status"] = target
        entry["pending"] = target != "已登记"
        return entry, f"{self.ENTITY}{entry['任务编号']}已{action}"

    def _reassign(
        self, entry: dict[str, Any], actor: str
    ) -> tuple[dict[str, Any] | None, str]:
        if entry["status"] not in ("已领单", "采样中", "待登记"):
            return None, f"任务{entry['任务编号']}当前{entry['status']}，不允许改派"
        review = next(
            (row for row in store.rows("calibration_review")
             if row.get("复核单号") == entry.get("关联复核单")),
            None,
        )
        if review is None:
            return None, "关联复核单缺失，无法改派"
        device_code = entry.get("设备编号", "")
        observed_at = entry.get("观测时段开始")
        parsed = parse_time(observed_at)
        if parsed is None:
            return None, "观测时段开始时间格式错误，无法按新边界核派"

        from app.services.calibration_work import pick_applicable_calibration

        calibration, reason = pick_applicable_calibration(
            store.rows("device_calibration"), device_code, parsed
        )
        if calibration is None:
            return None, f"新界限无法核派：{reason}"
        if calibration["标定编号"] == entry.get("适用标定"):
            return None, "当前任务适用标定未变化，不满足新界限重测条件"

        entry["status"] = "已改派"
        entry["pending"] = False
        entry["备注说明"] = (
            f"{entry.get('备注说明', '')}｜新界限重测改派，原任务可继续回查"
        ).strip("｜")

        rows = store.rows(self.MODULE)
        new_entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        new_entry.update({field: entry.get(field, "") for field in self.LIST_FIELDS})
        new_entry["任务编号"] = self._next_task_no()
        new_entry["适用标定"] = calibration["标定编号"]
        new_entry["复验受理号"] = calibration.get("复验受理号") or entry.get("复验受理号", "")
        new_entry["领单人"] = actor or "待指派监测员"
        new_entry["领取时间"] = self._now_text()
        new_entry["采样开始时间"] = ""
        new_entry["登记时间"] = ""
        new_entry["status"] = "已领单"
        new_entry["pending"] = True
        new_entry["abnormal"] = False
        new_entry["备注说明"] = (
            f"按新标定{calibration['标定编号']}重测，核派给{new_entry['领单人']}；"
            f"原任务{entry['任务编号']}保留回查"
        )
        rows.append(new_entry)

        review["关联复测任务"] = new_entry["任务编号"]
        review["适用标定"] = calibration["标定编号"]
        review["标定生效时间"] = calibration.get("标定生效时间", "")
        review["标定失效时间"] = calibration.get("标定失效时间", "")
        review["速率边界"] = calibration.get("速率边界", "")
        review["超限结论"] = (
            f"新界限要求重测：已改派{new_entry['任务编号']}给{new_entry['领单人']}，"
            f"适用{calibration['标定编号']}（{calibration.get('标定生效时间', '')}起）"
        )
        store.commit_other_module("calibration_review")
        return new_entry, (
            f"已按新标定{calibration['标定编号']}核派重测任务{new_entry['任务编号']}"
            f"给{new_entry['领单人']}；原任务{entry['任务编号']}保留可回查"
        )

    def _next_task_no(self) -> str:
        existing = [
            str(row.get("任务编号", "")) for row in store.rows(self.MODULE)
            if row.get("任务编号")
        ]
        sequence = len(existing) + 1
        while f"RT-{sequence:04d}" in existing:
            sequence += 1
        return f"RT-{sequence:04d}"

    @staticmethod
    def _now_text() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M")
