# -*- coding: utf-8 -*-
"""
场次结束统一上报的测试（v1.8.5）。

规则：不再「抢到即报」，而是每场结束时刻各报一次：
    上午场 09:00–10:00 → 10:00 上报
    晚上场 20:00–21:00 → 21:00 上报
一场只有一条记录；同一场里多次武装不能把已成功的结果冲掉。

运行：
    python test_session_report.py
"""

import os
import tempfile
import unittest
from datetime import datetime

from scheduler import sale_window_bounds, session_end_text
from status_reporter import StatusStore, session_due


class WindowTest(unittest.TestCase):
    """场次边界与结束时刻。"""

    def test_inside_morning(self):
        moment = datetime(2026, 12, 11, 9, 5, 0)
        start, end = sale_window_bounds(moment)
        self.assertEqual(start, datetime(2026, 12, 11, 9, 0, 0))
        self.assertEqual(end, datetime(2026, 12, 11, 10, 0, 0))
        self.assertEqual(
            session_end_text(moment), u"2026-12-11 10:00:00"
        )

    def test_inside_evening(self):
        moment = datetime(2026, 12, 11, 20, 35, 0)
        self.assertEqual(
            session_end_text(moment), u"2026-12-11 21:00:00"
        )

    def test_before_morning(self):
        self.assertEqual(
            session_end_text(datetime(2026, 12, 11, 8, 50, 0)),
            u"2026-12-11 10:00:00",
        )

    def test_between_windows(self):
        self.assertEqual(
            session_end_text(datetime(2026, 12, 11, 15, 0, 0)),
            u"2026-12-11 21:00:00",
        )

    def test_after_evening_goes_to_next_morning(self):
        self.assertEqual(
            session_end_text(datetime(2026, 12, 11, 22, 0, 0)),
            u"2026-12-12 10:00:00",
        )

    def test_outside_returns_none(self):
        self.assertIsNone(
            sale_window_bounds(datetime(2026, 12, 11, 12, 0, 0))
        )


class StoreTest(unittest.TestCase):
    """本地待报状态：同一场不重置、换场才重置。"""

    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=u".json")
        os.close(handle)
        os.remove(self.path)
        self.store = StatusStore(path=self.path)

    def tearDown(self):
        try:
            os.remove(self.path)
        except OSError:
            pass

    def test_new_session_starts_at_zero(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.assertEqual(self.store.snapshot()[u"status"], 0)
        self.assertTrue(self.store.has_pending())
        self.assertEqual(
            self.store.window_end(), u"2026-12-11 10:00:00"
        )

    def test_same_session_keeps_success(self):
        """09:00 成功后再武装 09:05，不能把 status 冲回 0。"""
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.mark_start(u"09:05:00", u"C1", u"2026-12-11 10:00:00")
        self.assertEqual(self.store.snapshot()[u"status"], 1)
        self.assertEqual(
            self.store.snapshot()[u"scheduled_time"], u"09:05:00"
        )

    def test_next_session_resets(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.mark_start(u"20:00:00", u"C1", u"2026-12-11 21:00:00")
        self.assertEqual(self.store.snapshot()[u"status"], 0)
        self.assertEqual(
            self.store.window_end(), u"2026-12-11 21:00:00"
        )

    def test_clear_empties_pending(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.clear()
        self.assertFalse(self.store.has_pending())
        self.assertEqual(self.store.snapshot()[u"status"], 0)

    def test_payload_format(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success(6)
        text = self.store.build_payload(
            u"DEV1", u"C1", datetime(2026, 12, 11, 10, 0, 0)
        )
        self.assertEqual(
            text,
            u"DEV1;C1;1;2026-12-11 10:00:00.000;09:00:00;抢购成功;6瓶",
        )

    def test_failure_payload_is_explicit_zero_bottles(self):
        self.store.mark_start(u"20:00:00.000", u"C1", u"2026-12-11 21:00:00")
        text = self.store.build_payload(
            u"DEV1", u"C1", datetime(2026, 12, 11, 21, 0, 0)
        )
        self.assertEqual(
            text,
            u"DEV1;C1;0;2026-12-11 21:00:00.000;20:00:00.000;抢购失败;0瓶",
        )

    def test_success_with_two_bottles_reports_two(self):
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success(2)
        text = self.store.build_payload(
            u"DEV1", u"C1", datetime(2026, 12, 11, 10, 0, 0)
        )
        self.assertEqual(
            text,
            u"DEV1;C1;1;2026-12-11 10:00:00.000;09:00:00.000;抢购成功;2瓶",
        )

    def test_success_with_unreadable_quantity_is_not_fabricated(self):
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success(0)
        text = self.store.build_payload(
            u"DEV1", u"C1", datetime(2026, 12, 11, 10, 0, 0)
        )
        self.assertTrue(text.endswith(u";抢购成功;瓶数未知"))

    def test_quantity_survives_restart_and_new_session_resets_it(self):
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success(6)
        restored = StatusStore(path=self.path)
        self.assertEqual(restored.snapshot()[u"quantity"], 6)
        restored.mark_start(u"20:00:00.000", u"C1", u"2026-12-11 21:00:00")
        self.assertEqual(restored.snapshot()[u"quantity"], 0)
        pending = restored.next_pending(due_only=False)
        self.assertEqual(pending[u"status"], 1)
        self.assertEqual(pending[u"quantity"], 6)

    def test_pending_charge_is_independent(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.set_pending_charge(u"C1")
        self.store.clear()
        self.assertEqual(self.store.pending_charge(), u"C1")
        self.store.clear_pending_charge()
        self.assertEqual(self.store.pending_charge(), u"")

    def test_before_today_morning_end_is_not_due(self):
        """登录或轮询发生在 09:59 时，不得提前上传上午场。"""
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.assertIsNone(self.store.next_pending(
            datetime(2026, 12, 11, 9, 59, 59, 999000), due_only=True
        ))
        record = self.store.next_pending(
            datetime(2026, 12, 11, 10, 0, 0), due_only=True
        )
        self.assertEqual(record[u"window_end"], u"2026-12-11 10:00:00")

    def test_unreported_morning_survives_evening_arm(self):
        """上午未报成功时，晚上武装必须排队保留，不能覆盖。"""
        morning_end = u"2026-12-11 10:00:00"
        evening_end = u"2026-12-11 21:00:00"
        self.store.mark_start(u"09:00:00.000", u"C1", morning_end)
        self.store.mark_success()
        self.store.mark_start(u"20:00:00.000", u"C1", evening_end)
        self.assertEqual(self.store.pending_window_ends(), [
            morning_end, evening_end,
        ])

        # 晚上 20:30 只允许补上午场；晚上场还未到 21:00。
        record = self.store.next_pending(
            datetime(2026, 12, 11, 20, 30, 0), due_only=True
        )
        self.assertEqual(record[u"window_end"], morning_end)
        self.assertEqual(record[u"status"], 1)
        self.store.clear(morning_end)
        self.assertIsNone(self.store.next_pending(
            datetime(2026, 12, 11, 20, 30, 0), due_only=True
        ))

        # 到 21:00 后晚上场独立上报，状态不被上午成功污染。
        evening = self.store.next_pending(
            datetime(2026, 12, 11, 21, 0, 0), due_only=True
        )
        self.assertEqual(evening[u"window_end"], evening_end)
        self.assertEqual(evening[u"status"], 0)
        self.assertEqual(evening[u"scheduled_time"], u"20:00:00.000")

    def test_overdue_reports_follow_session_order(self):
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_start(u"20:00:00.000", u"C1", u"2026-12-11 21:00:00")
        now = datetime(2026, 12, 12, 8, 0, 0)
        first = self.store.next_pending(now, due_only=True)
        self.assertEqual(first[u"window_end"], u"2026-12-11 10:00:00")
        self.store.clear(first[u"window_end"])
        second = self.store.next_pending(now, due_only=True)
        self.assertEqual(second[u"window_end"], u"2026-12-11 21:00:00")

    def test_next_day_same_end_clock_is_a_new_session(self):
        """日期属于场次键：昨天 10:00 与今天 10:00 不是同一场。"""
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.clear(u"2026-12-11 10:00:00")
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-12 10:00:00")
        self.assertEqual(self.store.snapshot()[u"status"], 0)
        self.assertEqual(self.store.pending_window_ends(), [
            u"2026-12-12 10:00:00",
        ])

    def test_restoring_queued_session_does_not_drop_current_one(self):
        morning_end = u"2026-12-11 10:00:00"
        evening_end = u"2026-12-11 21:00:00"
        self.store.mark_start(u"09:00:00.000", u"C1", morning_end)
        self.store.mark_start(u"20:00:00.000", u"C1", evening_end)
        self.store.mark_start(u"09:05:00.000", u"C1", morning_end)
        ends = self.store.pending_window_ends()
        self.assertEqual(len(ends), 2)
        self.assertIn(morning_end, ends)
        self.assertIn(evening_end, ends)

    def test_two_pending_sessions_survive_restart(self):
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.mark_start(u"20:00:00.000", u"C1", u"2026-12-11 21:00:00")
        reloaded = StatusStore(path=self.path)
        self.assertEqual(reloaded.pending_window_ends(), [
            u"2026-12-11 10:00:00", u"2026-12-11 21:00:00",
        ])
        morning = reloaded.next_pending(
            datetime(2026, 12, 11, 21, 0, 0), due_only=True
        )
        self.assertEqual(morning[u"status"], 1)

    def test_two_failed_charges_are_counted_separately(self):
        self.store.set_pending_charge(u"C1")
        self.store.set_pending_charge(u"C1")
        self.assertEqual(self.store.pending_charge_count(), 2)
        self.store.clear_pending_charge()
        self.assertEqual(self.store.pending_charge_count(), 1)
        self.assertEqual(self.store.pending_charge(), u"C1")
        self.store.clear_pending_charge()
        self.assertEqual(self.store.pending_charge_count(), 0)
        self.assertEqual(self.store.pending_charge(), u"")

    def test_invalid_session_end_is_never_early(self):
        self.assertFalse(session_due(u"not-a-date", datetime.now()))
        self.assertFalse(session_due(u"", datetime.now()))
        self.assertTrue(session_due(
            u"2026-12-11 21:00:00", datetime(2026, 12, 11, 21, 0, 0)
        ))


if __name__ == "__main__":
    unittest.main()
# -*- coding: utf-8 -*-
"""
场次结束统一上报的测试（v1.8.5）。

规则：不再「抢到即报」，而是每场结束时刻各报一次：
    上午场 09:00–10:00 → 10:00 上报
    晚上场 20:00–21:00 → 21:00 上报
一场只有一条记录；同一场里多次武装不能把已成功的结果冲掉。

运行：
    python test_session_report.py
"""

import os
import tempfile
import unittest
from datetime import datetime

from scheduler import sale_window_bounds, session_end_text
from status_reporter import StatusStore, session_due


class WindowTest(unittest.TestCase):
    """场次边界与结束时刻。"""

    def test_inside_morning(self):
        moment = datetime(2026, 12, 11, 9, 5, 0)
        start, end = sale_window_bounds(moment)
        self.assertEqual(start, datetime(2026, 12, 11, 9, 0, 0))
        self.assertEqual(end, datetime(2026, 12, 11, 10, 0, 0))
        self.assertEqual(
            session_end_text(moment), u"2026-12-11 10:00:00"
        )

    def test_inside_evening(self):
        moment = datetime(2026, 12, 11, 20, 35, 0)
        self.assertEqual(
            session_end_text(moment), u"2026-12-11 21:00:00"
        )

    def test_before_morning(self):
        self.assertEqual(
            session_end_text(datetime(2026, 12, 11, 8, 50, 0)),
            u"2026-12-11 10:00:00",
        )

    def test_between_windows(self):
        self.assertEqual(
            session_end_text(datetime(2026, 12, 11, 15, 0, 0)),
            u"2026-12-11 21:00:00",
        )

    def test_after_evening_goes_to_next_morning(self):
        self.assertEqual(
            session_end_text(datetime(2026, 12, 11, 22, 0, 0)),
            u"2026-12-12 10:00:00",
        )

    def test_outside_returns_none(self):
        self.assertIsNone(
            sale_window_bounds(datetime(2026, 12, 11, 12, 0, 0))
        )


class StoreTest(unittest.TestCase):
    """本地待报状态：同一场不重置、换场才重置。"""

    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=u".json")
        os.close(handle)
        os.remove(self.path)
        self.store = StatusStore(path=self.path)

    def tearDown(self):
        try:
            os.remove(self.path)
        except OSError:
            pass

    def test_new_session_starts_at_zero(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.assertEqual(self.store.snapshot()[u"status"], 0)
        self.assertTrue(self.store.has_pending())
        self.assertEqual(
            self.store.window_end(), u"2026-12-11 10:00:00"
        )

    def test_same_session_keeps_success(self):
        """09:00 成功后再武装 09:05，不能把 status 冲回 0。"""
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.mark_start(u"09:05:00", u"C1", u"2026-12-11 10:00:00")
        self.assertEqual(self.store.snapshot()[u"status"], 1)
        self.assertEqual(
            self.store.snapshot()[u"scheduled_time"], u"09:05:00"
        )

    def test_next_session_resets(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.mark_start(u"20:00:00", u"C1", u"2026-12-11 21:00:00")
        self.assertEqual(self.store.snapshot()[u"status"], 0)
        self.assertEqual(
            self.store.window_end(), u"2026-12-11 21:00:00"
        )

    def test_clear_empties_pending(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.clear()
        self.assertFalse(self.store.has_pending())
        self.assertEqual(self.store.snapshot()[u"status"], 0)

    def test_payload_format(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        text = self.store.build_payload(
            u"DEV1", u"C1", datetime(2026, 12, 11, 10, 0, 0)
        )
        self.assertEqual(text, u"DEV1;C1;1;2026-12-11 10:00:00.000;09:00:00")

    def test_pending_charge_is_independent(self):
        self.store.mark_start(u"09:00:00", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.set_pending_charge(u"C1")
        self.store.clear()
        self.assertEqual(self.store.pending_charge(), u"C1")
        self.store.clear_pending_charge()
        self.assertEqual(self.store.pending_charge(), u"")

    def test_before_today_morning_end_is_not_due(self):
        """登录或轮询发生在 09:59 时，不得提前上传上午场。"""
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.assertIsNone(self.store.next_pending(
            datetime(2026, 12, 11, 9, 59, 59, 999000), due_only=True
        ))
        record = self.store.next_pending(
            datetime(2026, 12, 11, 10, 0, 0), due_only=True
        )
        self.assertEqual(record[u"window_end"], u"2026-12-11 10:00:00")

    def test_unreported_morning_survives_evening_arm(self):
        """上午未报成功时，晚上武装必须排队保留，不能覆盖。"""
        morning_end = u"2026-12-11 10:00:00"
        evening_end = u"2026-12-11 21:00:00"
        self.store.mark_start(u"09:00:00.000", u"C1", morning_end)
        self.store.mark_success()
        self.store.mark_start(u"20:00:00.000", u"C1", evening_end)
        self.assertEqual(self.store.pending_window_ends(), [
            morning_end, evening_end,
        ])

        # 晚上 20:30 只允许补上午场；晚上场还未到 21:00。
        record = self.store.next_pending(
            datetime(2026, 12, 11, 20, 30, 0), due_only=True
        )
        self.assertEqual(record[u"window_end"], morning_end)
        self.assertEqual(record[u"status"], 1)
        self.store.clear(morning_end)
        self.assertIsNone(self.store.next_pending(
            datetime(2026, 12, 11, 20, 30, 0), due_only=True
        ))

        # 到 21:00 后晚上场独立上报，状态不被上午成功污染。
        evening = self.store.next_pending(
            datetime(2026, 12, 11, 21, 0, 0), due_only=True
        )
        self.assertEqual(evening[u"window_end"], evening_end)
        self.assertEqual(evening[u"status"], 0)
        self.assertEqual(evening[u"scheduled_time"], u"20:00:00.000")

    def test_overdue_reports_follow_session_order(self):
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_start(u"20:00:00.000", u"C1", u"2026-12-11 21:00:00")
        now = datetime(2026, 12, 12, 8, 0, 0)
        first = self.store.next_pending(now, due_only=True)
        self.assertEqual(first[u"window_end"], u"2026-12-11 10:00:00")
        self.store.clear(first[u"window_end"])
        second = self.store.next_pending(now, due_only=True)
        self.assertEqual(second[u"window_end"], u"2026-12-11 21:00:00")

    def test_next_day_same_end_clock_is_a_new_session(self):
        """日期属于场次键：昨天 10:00 与今天 10:00 不是同一场。"""
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.clear(u"2026-12-11 10:00:00")
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-12 10:00:00")
        self.assertEqual(self.store.snapshot()[u"status"], 0)
        self.assertEqual(self.store.pending_window_ends(), [
            u"2026-12-12 10:00:00",
        ])

    def test_restoring_queued_session_does_not_drop_current_one(self):
        morning_end = u"2026-12-11 10:00:00"
        evening_end = u"2026-12-11 21:00:00"
        self.store.mark_start(u"09:00:00.000", u"C1", morning_end)
        self.store.mark_start(u"20:00:00.000", u"C1", evening_end)
        self.store.mark_start(u"09:05:00.000", u"C1", morning_end)
        ends = self.store.pending_window_ends()
        self.assertEqual(len(ends), 2)
        self.assertIn(morning_end, ends)
        self.assertIn(evening_end, ends)

    def test_two_pending_sessions_survive_restart(self):
        self.store.mark_start(u"09:00:00.000", u"C1", u"2026-12-11 10:00:00")
        self.store.mark_success()
        self.store.mark_start(u"20:00:00.000", u"C1", u"2026-12-11 21:00:00")
        reloaded = StatusStore(path=self.path)
        self.assertEqual(reloaded.pending_window_ends(), [
            u"2026-12-11 10:00:00", u"2026-12-11 21:00:00",
        ])
        morning = reloaded.next_pending(
            datetime(2026, 12, 11, 21, 0, 0), due_only=True
        )
        self.assertEqual(morning[u"status"], 1)

    def test_two_failed_charges_are_counted_separately(self):
        self.store.set_pending_charge(u"C1")
        self.store.set_pending_charge(u"C1")
        self.assertEqual(self.store.pending_charge_count(), 2)
        self.store.clear_pending_charge()
        self.assertEqual(self.store.pending_charge_count(), 1)
        self.assertEqual(self.store.pending_charge(), u"C1")
        self.store.clear_pending_charge()
        self.assertEqual(self.store.pending_charge_count(), 0)
        self.assertEqual(self.store.pending_charge(), u"")

    def test_invalid_session_end_is_never_early(self):
        self.assertFalse(session_due(u"not-a-date", datetime.now()))
        self.assertFalse(session_due(u"", datetime.now()))
        self.assertTrue(session_due(
            u"2026-12-11 21:00:00", datetime(2026, 12, 11, 21, 0, 0)
        ))


if __name__ == "__main__":
    unittest.main()
