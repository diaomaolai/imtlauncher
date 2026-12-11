# -*- coding: utf-8 -*-
"""非阻塞切年份子状态机的阶段、等待、失败与兼容行为测试。"""

import unittest

import flow_core
from config import YEAR_CHOICES, YEAR_TARGET_TEXT
from flow_core import (
    DONE,
    RAPID_BUY,
    READ_DETAIL,
    REFRESH_YEAR,
    SELECT_QTY,
    FlowCore,
)


class RefreshBridge(object):
    """只模拟年份点击和详情标签，记录动作顺序。"""

    def __init__(self):
        self.year_clicks = []
        self.years_available = True
        self.detail_visible = True
        self.back_count = 0

    def is_connected(self):
        return True

    def click_text_in_px_region(self, text, region):
        if text not in YEAR_CHOICES:
            return False
        self.year_clicks.append(text)
        return self.years_available

    def click_text(self, text):
        return False

    def text_exists(self, text):
        return text == u"数量" and self.detail_visible

    def text_exists_in_px_region(self, text, region):
        return False

    def back(self):
        self.back_count += 1
        return True


class YearRefreshTest(unittest.TestCase):

    def setUp(self):
        self.bridge = RefreshBridge()
        self.flow = FlowCore(self.bridge, None)
        self.flow.year_target = YEAR_TARGET_TEXT
        self.flow.state = RAPID_BUY
        self.other = self.flow._other_year(YEAR_TARGET_TEXT)

    def run_until(self, state, limit=200):
        for _ in range(limit):
            if self.flow.state == state:
                return
            self.flow.update(0.02, None)
        self.assertEqual(self.flow.state, state)

    def test_round_trip_never_calls_blocking_sleep(self):
        original_sleep = flow_core.time.sleep

        def forbidden(_seconds):
            raise AssertionError(u"非阻塞刷新不得调用 time.sleep")

        flow_core.time.sleep = forbidden
        try:
            self.assertTrue(self.flow._refresh_detail_in_place(u"测试刷新"))
            self.assertEqual(self.flow.state, REFRESH_YEAR)
            self.run_until(SELECT_QTY)
        finally:
            flow_core.time.sleep = original_sleep
        self.assertEqual(self.bridge.year_clicks, [self.other, YEAR_TARGET_TEXT])
        self.assertFalse(self.flow._left_target_year)
        self.assertEqual(self.bridge.back_count, 0)

    def test_settle_wait_is_split_across_ticks(self):
        self.flow._refresh_detail_in_place(u"分拍等待")
        self.flow.update(0.02, None)
        self.assertEqual(self.bridge.year_clicks, [self.other])
        self.flow.update(0.02, None)
        self.assertEqual(self.flow.state, REFRESH_YEAR)
        self.assertNotIn(YEAR_TARGET_TEXT, self.bridge.year_clicks)
        self.run_until(SELECT_QTY)
        self.assertEqual(
            self.bridge.year_clicks, [self.other, YEAR_TARGET_TEXT]
        )

    def test_duplicate_start_does_not_restart_inflight_refresh(self):
        self.flow._refresh_detail_in_place(u"第一次")
        self.flow.update(0.02, None)
        self.assertTrue(self.flow._refresh_detail_in_place(u"重复请求"))
        self.assertEqual(self.bridge.year_clicks, [self.other])
        self.assertEqual(self.flow._refresh_reason, u"第一次")

    def test_soldout_refresh_failure_finishes_after_retries(self):
        self.bridge.years_available = False
        self.flow.state = READ_DETAIL
        self.flow._soldout_pending = True
        self.assertTrue(self.flow._refresh_detail_in_place(u"售罄复核"))
        self.run_until(DONE)
        self.assertTrue(self.flow.success)
        self.assertEqual(len(self.bridge.year_clicks), 2)
        self.assertEqual(self.bridge.back_count, 0)

    def test_rapid_refresh_failure_returns_to_read(self):
        self.bridge.years_available = False
        self.flow._refresh_detail_in_place(u"连点达阈值，刷新 SKU")
        self.run_until(READ_DETAIL)
        self.assertEqual(self.bridge.back_count, 0)

    def test_left_detail_during_confirm_is_retried(self):
        self.bridge.detail_visible = False
        self.flow._refresh_detail_in_place(u"确认详情")
        self.run_until(READ_DETAIL)
        # 两轮都完成邻格→目标点击，但详情确认均失败。
        self.assertEqual(
            self.bridge.year_clicks,
            [self.other, YEAR_TARGET_TEXT, self.other, YEAR_TARGET_TEXT],
        )


if __name__ == "__main__":
    unittest.main()
