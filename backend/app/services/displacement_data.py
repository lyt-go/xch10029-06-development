"""位移监测领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

校准期超限复核要求读数同时保留采集时间与送达时间：
采集时间是现场实际观测时刻，用于标定窗口判断；送达时间只做追溯，不能替代采集时间。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.calibration_work import (
    format_rate_mm_per_day,
    normalize_rate_mm_per_day,
)


class DisplacementDataService(BaseModuleService):
    MODULE = "displacement_data"
    ENTITY = "位移数据"
    OPERATION_TERM = "采集录入"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "关联设备", "水平位移", "垂直位移", "合位移", "方向角", "采集时间",
        "送达时间", "适用标定", "数据质量", "备注说明",
    ]
    REQUIRED_FIELDS = ["关联设备", "水平位移", "垂直位移", "采集时间"]
    STATUS_ORDER = ["已采集", "正常范围", "加速变形", "临滑预警"]
    ACTION_RULES = {"采集录入": "正常范围", "标记正常": "加速变形", "加速警报": "临滑预警", "临滑预警": "已采集"}
    NEGATIVE_ACTIONS = []

    def _create_entry(self, values):
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        horizontal = normalize_rate_mm_per_day(values.get("水平位移"))
        vertical = normalize_rate_mm_per_day(values.get("垂直位移"))
        if horizontal is None or vertical is None:
            return None, ["水平位移/垂直位移速率格式无法换算，需保留符号，如 0.9cm/d、-4mm/d"]
        values = dict(values)
        values["水平位移"] = format_rate_mm_per_day(horizontal)
        values["垂直位移"] = format_rate_mm_per_day(vertical)
        return super()._create_entry(values)
