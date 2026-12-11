# -*- coding: utf-8 -*-
"""
时间解析模块

职责：
1. 解析 UI 中填写的时间字符串（如 "08:00:01"）；
2. 计算目标时刻（只填时分秒时默认今天，今天已过则顺延到明天）；
3. 把时间格式化为 HH:MM:SS.mmm，并把剩余时间格式化为
   HH:MM:SS.mmm 供界面倒计时显示。

本模块不依赖 Kivy，方便在电脑端直接单元测试。
"""

from datetime import datetime, timedelta

# 支持的时间格式，按顺序尝试解析
TIME_FORMATS = (
    "%H:%M:%S.%f",  # 08:00:01.5  （含小数秒）
    "%H:%M:%S",     # 08:00:01
    "%H:%M",        # 08:00
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
)

# strptime 只解析时分秒时，年份会是 1900，以此判断"纯时间"输入
_TIME_ONLY_MARKER_YEAR = 1900


def sale_window_bounds(moment):
    """
    返回 moment 所在的抢购窗口 (开始, 结束)；不在窗口内返回 None。

    窗口口径来自 config.SALE_WINDOWS：09:00–10:00、20:00–21:00。
    上报按「场次结束时刻」触发，所以需要拿到窗口的结束时间。
    """
    from config import SALE_WINDOWS

    for start_h, start_m, end_h, end_m in SALE_WINDOWS:
        start = moment.replace(
            hour=start_h, minute=start_m, second=0, microsecond=0
        )
        end = moment.replace(
            hour=end_h, minute=end_m, second=0, microsecond=0
        )
        if start <= moment < end:
            return start, end
    return None


def session_end_text(moment):
    """
    返回 moment 所在场次的结束时刻文本（"YYYY-MM-DD HH:MM:SS"）。

    不在窗口内时：上午场之前的时刻归到上午场，其余归到晚上场，
    保证任何一次武装都能算出一个"该在哪一刻上报"。
    """
    bounds = sale_window_bounds(moment)
    if bounds is not None:
        return bounds[1].strftime(u"%Y-%m-%d %H:%M:%S")
    from config import SALE_WINDOWS

    morning_end = moment.replace(
        hour=SALE_WINDOWS[0][2], minute=SALE_WINDOWS[0][3],
        second=0, microsecond=0,
    )
    if moment < morning_end:
        return morning_end.strftime(u"%Y-%m-%d %H:%M:%S")
    evening_end = moment.replace(
        hour=SALE_WINDOWS[-1][2], minute=SALE_WINDOWS[-1][3],
        second=0, microsecond=0,
    )
    if moment >= evening_end:
        # 晚上场已过 → 下一场是明天上午，结束时刻即明天 10:00
        return (morning_end + timedelta(days=1)).strftime(
            u"%Y-%m-%d %H:%M:%S"
        )
    return evening_end.strftime(u"%Y-%m-%d %H:%M:%S")


def parse_target_time(text, now=None):
    """
    解析时间字符串，返回目标 datetime。

    - "08:00:01"：今天 08:00:01；若此刻已过，则自动顺延到明天；
    - "2026-10-01 08:00:01"：必须是未来时间，否则抛 ValueError。

    解析失败或时间已过（完整日期写法）时抛 ValueError，并带中文说明。
    """
    now = now if now is not None else datetime.now()
    raw = (text or "").strip()
    if not raw:
        raise ValueError(u"时间不能为空，请填写 HH:MM:SS，例如 08:00:01")

    parsed = None
    for fmt in TIME_FORMATS:
        try:
            parsed = datetime.strptime(raw, fmt)
            break
        except ValueError:
            continue

    if parsed is None:
        raise ValueError(
            u"时间格式不正确，请填写 HH:MM:SS，例如 08:00:01"
        )

    if parsed.year == _TIME_ONLY_MARKER_YEAR:
        # 只填了时分秒：补成今天的日期
        target = parsed.replace(
            year=now.year, month=now.month, day=now.day
        )
        if target <= now:
            # 今天的这个时刻已经过去，顺延到明天，避免"设了不触发"
            target += timedelta(days=1)
        return target

    if parsed <= now:
        raise ValueError(u"目标时间已过，请填写一个未来的时间")

    return parsed


def format_time_ms(moment):
    """格式化为 HH:MM:SS.mmm，固定保留三位毫秒。"""
    return moment.strftime(u"%H:%M:%S.%f")[:-3]


def format_datetime_ms(moment):
    """格式化为 YYYY-MM-DD HH:MM:SS.mmm，固定保留三位毫秒。"""
    return moment.strftime(u"%Y-%m-%d %H:%M:%S.%f")[:-3]


def format_remaining(seconds):
    """把剩余秒数格式化为 HH:MM:SS（兼容原调用方）。"""
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return u"%02d:%02d:%02d" % (hours, minutes, secs)


def format_remaining_ms(seconds):
    """把剩余秒数格式化为 HH:MM:SS.mmm，负数按零处理。"""
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    total_seconds, millis = divmod(total_ms, 1000)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return u"%02d:%02d:%02d.%03d" % (hours, minutes, secs, millis)


def next_slot(now=None):
    """
    返回下一个场次整点（今天剩余场次优先，否则明天第一场）。

    用于运行期重校后重新武装：旧目标可能早已过去，不能再用它。
    """
    from config import MORNING_SLOTS, EVENING_SLOTS
    now = now if now is not None else datetime.now()
    slots = list(MORNING_SLOTS) + list(EVENING_SLOTS)
    candidates = []
    for text in slots:
        hour_text, minute_text = text.split(u":")
        candidate = now.replace(
            hour=int(hour_text), minute=int(minute_text),
            second=0, microsecond=0,
        )
        if candidate > now:
            candidates.append(candidate)
        else:
            candidates.append(candidate + timedelta(days=1))
    return min(candidates) if candidates else now + timedelta(minutes=5)


def next_two_minute_mark(now=None):
    """
    计算"下一个两分钟整点"（分钟为偶数、秒和微秒为 0 的时刻）。
    用于"点按钮自动设置时间"：不再手动填写。

    例（实拍口径）：
      14:04:05 → 14:06:00
      14:04:00 → 14:06:00（整点当下也取下一个）
      14:03:30 → 14:04:00
      14:05:59 → 14:06:00
      23:59:30 → 次日 00:00:00
    """
    now = now if now is not None else datetime.now()
    minute = now.minute
    if now.second > 0 or now.microsecond > 0:
        minute += 1
    minute += minute % 2  # 奇数分进到偶数分
    target = now.replace(hour=now.hour, minute=0, second=0, microsecond=0) \
        + timedelta(minutes=minute)
    if target <= now:
        target += timedelta(minutes=2)
    return target


