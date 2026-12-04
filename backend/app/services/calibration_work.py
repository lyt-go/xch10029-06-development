"""校准超限复核共享规则：速率换算（保留符号）、采集时间核对、标定适用窗口判断。

规则要点：
- 位移速率换算必须保留方向符号，0.9cm/d 对应 9mm/d，反向值不得并入同一条读数。
- 采集时间以现场实际采集时刻为准，送达时间只能用于追溯，不能替代采集时间。
- 每笔读数只能适用本设备在采集时刻处于有效窗口内的标定，其他设备的标定一律拒绝。
- 标定窗口为左闭右开：生效时间 <= 采集时间 < 失效时间；无失效时间视为持续有效。
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

RATE_PATTERN = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*(cm|mm|m)\s*/\s*([a-z月年])\s*$",
    re.IGNORECASE,
)
UNIT_TO_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0}


def parse_time(value: Any) -> datetime | None:
    """解析 'YYYY-MM-DD HH:MM' 或 'YYYY-MM-DD'；无法解析返回 None。"""
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def normalize_rate_mm_per_day(value: Any) -> float | None:
    """把 '0.9cm/d'、'-4mm/d' 等换算为 mm/d 的带符号数值；无法解析返回 None。

    保留正负号；年/月单位按 365 天、30 天折算。
    """
    text = str(value or "").strip()
    match = RATE_PATTERN.match(text)
    if not match:
        return None
    amount = float(match.group(1))
    unit = match.group(2).lower()
    period = match.group(3).lower()
    mm_value = amount * UNIT_TO_MM[unit]
    if period == "月":
        mm_value /= 30.0
    elif period == "年":
        mm_value /= 365.0
    return round(mm_value, 6)


def format_rate_mm_per_day(value: float) -> str:
    """带符号输出 mm/d，消除 -0。"""
    if value == 0:
        value = 0.0
    text = f"{value:g}"
    return f"{text}mm/d"


def rate_sign(value: Any) -> int:
    """返回速率方向符号：正 1、负 -1、零或不可解析 0。"""
    number = normalize_rate_mm_per_day(value)
    if number is None or math.isclose(number, 0.0):
        return 0
    return 1 if number > 0 else -1


def is_opposite_sign(left: Any, right: Any) -> bool:
    """两个非零速率方向相反时为 True；任一为零/不可解析时不构成反向。"""
    left_sign, right_sign = rate_sign(left), rate_sign(right)
    return left_sign != 0 and right_sign != 0 and left_sign != right_sign


def calibration_covers(calibration: dict[str, Any], observed_at: datetime) -> bool:
    """判断标定窗口是否覆盖采集时刻（左闭右开）。"""
    start = parse_time(calibration.get("标定生效时间"))
    end = parse_time(calibration.get("标定失效时间"))
    if start is not None and observed_at < start:
        return False
    if end is not None and observed_at >= end:
        return False
    return True


def pick_applicable_calibration(
    calibrations: list[dict[str, Any]],
    device_code: str,
    observed_at: datetime,
) -> tuple[dict[str, Any] | None, str]:
    """选出指定设备在采集时刻适用的有效标定。

    仅状态为「有效」的标定可适用；「待确认」标定须先经设备管理员确认，
    「已废止」标定不得再用于新读数。返回 (标定记录, 不适用原因)。
    """
    for calibration in calibrations:
        if calibration.get("设备编号") != device_code:
            continue
        if calibration.get("status") != "有效":
            continue
        if calibration_covers(calibration, observed_at):
            return calibration, ""
    same_device = [c for c in calibrations if c.get("设备编号") == device_code]
    if not same_device:
        return None, f"设备{device_code}没有任何标定档案，留不下可靠标定依据，需补证"
    covering = [c for c in same_device if calibration_covers(c, observed_at)]
    if not covering:
        return None, f"设备{device_code}在采集时刻{observed_at:%Y-%m-%d %H:%M}无标定窗口覆盖，需补证"
    return None, "覆盖采集时刻的标定尚待确认或已废止，不能作为可靠标定依据"
