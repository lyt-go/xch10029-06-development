"""复测采样领域服务：登记复测结果前把采集时间、标定窗口、方向符号全部核住。

校验规则：
1. 必须关联一个处于执行链路的复测任务，且登记人即任务领单人；
2. 采样时间必须落在任务实际观测时段内，送达时间不能替代采样时间；
3. 采样时刻必须被任务适用标定（本设备标定）的有效窗口覆盖，其他设备标定拒绝；
4. 速率换算保留符号，同一条采样内出现方向相反的分量或与已登记采样符号相反的，
   不允许并入同一条读数，必须分别登记；
5. 一笔复核只确认一个正式采样：先成功登记者占位，第二次登记直接驳回。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.calibration_work import (
    calibration_covers,
    format_rate_mm_per_day,
    is_opposite_sign,
    normalize_rate_mm_per_day,
    parse_time,
)
from app.store import store


class RetestSampleService(BaseModuleService):
    MODULE = "retest_sample"
    ENTITY = "复测采样"
    OPERATION_TERM = "登记采样"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "采样编号", "关联任务", "关联复核单", "设备编号", "采样时间", "送达时间",
        "水平速率", "垂直速率", "适用标定", "登记人", "登记时间", "备注说明",
    ]
    REQUIRED_FIELDS = [
        "关联任务", "设备编号", "采样时间", "水平速率", "垂直速率", "适用标定", "登记人",
    ]
    STATUS_ORDER = ["待受理", "已受理", "已驳回"]
    ACTION_RULES = {"受理采样": "已受理", "驳回采样": "已驳回"}
    NEGATIVE_ACTIONS = ["驳回采样"]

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

        task_no = str(values["关联任务"])
        task = next(
            (row for row in store.rows("retest_task") if row.get("任务编号") == task_no),
            None,
        )
        if task is None:
            return None, [f"复测任务{task_no}不存在，采样无法登记"]
        if task.get("status") not in ("已领单", "采样中", "待登记"):
            return None, [f"复测任务{task_no}当前{task.get('status')}，不在可登记状态"]

        actor = str(values.get("登记人", "")).strip()
        if task.get("领单人") and actor != task.get("领单人"):
            return None, [
                f"任务{task_no}已由{task.get('领单人')}领取，{actor}不能登记该任务的采样"
            ]

        device_code = str(values["设备编号"])
        if device_code != task.get("设备编号"):
            return None, [f"采样设备{device_code}与任务关联设备{task.get('设备编号')}不一致"]

        sampled_at = parse_time(values.get("采样时间"))
        if sampled_at is None:
            return None, ["采样时间缺失或格式错误，不能以送达时间替代采集时间"]
        delivered_at = parse_time(values.get("送达时间"))
        if delivered_at is not None and delivered_at < sampled_at:
            return None, ["送达时间早于采样时间，时间链路不合理，需补证"]

        window_start = parse_time(task.get("观测时段开始"))
        window_end = parse_time(task.get("观测时段结束"))
        if window_start is not None and sampled_at < window_start:
            return None, [
                f"采样时间{values['采样时间']}早于实际观测时段开始{task.get('观测时段开始')}"
            ]
        if window_end is not None and sampled_at > window_end:
            return None, [
                f"采样时间{values['采样时间']}超出实际观测时段结束{task.get('观测时段结束')}"
            ]

        calibration_no = str(values["适用标定"])
        calibration = next(
            (row for row in store.rows("device_calibration")
             if row.get("标定编号") == calibration_no),
            None,
        )
        if calibration is None:
            return None, [f"标定{calibration_no}不存在，留不下可靠标定依据，需补证"]
        if calibration.get("设备编号") != device_code:
            return None, [
                f"标定{calibration_no}属于设备{calibration.get('设备编号')}，"
                f"不能用于{device_code}"
            ]
        if calibration.get("status") != "有效":
            return None, [f"标定{calibration_no}当前{calibration.get('status')}，不能作为正式依据"]
        if not calibration_covers(calibration, sampled_at):
            return None, [
                f"采样时间{values['采样时间']}不在标定{calibration_no}有效窗口"
                f"（{calibration.get('标定生效时间')} ~ "
                f"{calibration.get('标定失效时间') or '至今'}）内"
            ]
        if calibration_no != task.get("适用标定"):
            return None, [
                f"任务{task_no}要求按{task.get('适用标定')}采样，"
                f"不能改用{calibration_no}"
            ]

        horizontal_raw = values.get("水平速率")
        vertical_raw = values.get("垂直速率")
        horizontal = normalize_rate_mm_per_day(horizontal_raw)
        vertical = normalize_rate_mm_per_day(vertical_raw)
        if horizontal is None or vertical is None:
            return None, ["速率格式无法换算，需形如 0.9cm/d 或 -4mm/d，符号需保留"]
        # 水平、垂直是同一条矢量读数的两个独立分量轴，互不判反向；
        # 反向拦截只针对同一分量轴上的不同采样。

        review_no = task.get("关联复核单", "")
        review = next(
            (row for row in store.rows("calibration_review")
             if row.get("复核单号") == review_no),
            None,
        )
        if review is not None and review.get("正式采样编号"):
            return None, [
                f"复核单{review_no}已确认正式采样{review.get('正式采样编号')}，"
                "一次复核不能同时确认两个不同采样作为正式值"
            ]
        accepted = [
            row for row in store.rows(self.MODULE)
            if row.get("关联复核单") == review_no and row.get("status") == "已受理"
        ]
        if accepted:
            return None, [
                f"复核单{review_no}已有正式采样{accepted[0].get('采样编号')}，"
                "一次复核不能同时确认两个不同采样作为正式值"
            ]
        for earlier in store.rows(self.MODULE):
            if earlier.get("关联复核单") != review_no or earlier.get("status") == "已驳回":
                continue
            if is_opposite_sign(earlier.get("水平速率"), horizontal_raw):
                return None, [
                    f"与已登记采样{earlier.get('采样编号')}的水平速率方向相反，"
                    "同一分量轴上的反向值不能合成一条读数，需另案处理"
                ]
        # 新采样继承任务的复核单号，保证后续正式值唯一性判断可追溯。
        values = dict(values)
        values["关联复核单"] = review_no

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field, "") for field in self.LIST_FIELDS})
        entry["水平速率"] = format_rate_mm_per_day(horizontal)
        entry["垂直速率"] = format_rate_mm_per_day(vertical)
        entry["采样编号"] = values.get("采样编号") or self._next_sample_no()
        entry["登记时间"] = values.get("登记时间") or self._now_text()
        entry["status"] = "待受理"
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "受理采样":
            review_no = entry.get("关联复核单", "")
            already = next(
                (row for row in store.rows(self.MODULE)
                 if row.get("关联复核单") == review_no
                 and row.get("status") == "已受理"
                 and row.get("id") != entry.get("id")),
                None,
            )
            if already is not None:
                return None, (
                    f"复核单{review_no}已确认正式采样{already.get('采样编号')}，"
                    "一次复核只能确认一个正式值"
                )
            entry["status"] = "已受理"
            entry["pending"] = False
            self._promote_sample(entry)
            return entry, f"采样{entry['采样编号']}已并入正式复验"

        entry["status"] = target
        entry["pending"] = False
        entry["abnormal"] = True
        return entry, f"采样{entry.get('采样编号')}已驳回"

    def _promote_sample(self, entry: dict[str, Any]) -> None:
        """受理后回写任务与复核单：任务转已登记，复核单记录正式采样与旧签标定。"""
        task = next(
            (row for row in store.rows("retest_task")
             if row.get("任务编号") == entry.get("关联任务")),
            None,
        )
        if task is not None:
            task["status"] = "已登记"
            task["pending"] = False
            task["登记时间"] = entry.get("登记时间", self._now_text())
            store.commit_other_module("retest_task")
        review = next(
            (row for row in store.rows("calibration_review")
             if row.get("复核单号") == entry.get("关联复核单")),
            None,
        )
        if review is not None:
            review["正式采样编号"] = entry["采样编号"]
            review["适用标定"] = entry.get("适用标定", review.get("适用标定"))
            review["备注说明"] = (
                f"{review.get('备注说明', '')}｜正式复验采用{entry['采样编号']}，"
                f"由{entry.get('登记人')}登记；旧签采用标定{review.get('旧签采用标定')}"
            ).strip("｜")
            store.commit_other_module("calibration_review")

    def _next_sample_no(self) -> str:
        existing = [
            str(row.get("采样编号", "")) for row in store.rows(self.MODULE)
            if row.get("采样编号")
        ]
        sequence = len(existing) + 1
        while f"RS-{sequence:04d}" in existing:
            sequence += 1
        return f"RS-{sequence:04d}"

    @staticmethod
    def _now_text() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M")
