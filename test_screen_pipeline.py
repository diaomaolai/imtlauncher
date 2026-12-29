# -*- coding: utf-8 -*-
"""独立节点采样与纯页面识别的边界测试。"""

import time
import unittest
from datetime import datetime

from config import PRODUCT_FULL_TEXTS
from flow_core import FlowCore
from screen_recognition import (
    ScreenRecognizer,
    ScreenSnapshot,
    freeze_nodes,
    order_quantity_from_nodes,
)
from screen_sampler import ScreenSampler


def node(text=u"", description=u"", bounds=(0, 0, 100, 40)):
    """构造 Android dump 格式的测试节点。"""
    return {u"t": text, u"d": description, u"b": list(bounds)}


class ScreenRecognitionTest(unittest.TestCase):

    def setUp(self):
        self.recognizer = ScreenRecognizer()

    def recognize(self, nodes):
        return self.recognizer.recognize(freeze_nodes(nodes))

    def test_detail_and_all_button_semantics(self):
        result = self.recognize([
            node(u"数量"),
            node(u"立即购买"),
            node(u"填字"),
            node(u"提交订单"),
            node(u"当前人数过多"),
        ])
        self.assertEqual(result.page, u"detail")
        self.assertEqual(result.buy_text, u"立即购买")
        self.assertTrue(result.verify_popup)
        self.assertTrue(result.order_page)
        self.assertTrue(result.soft_hint)

    def test_exact_sale_time_ignores_explanation(self):
        result = self.recognize([
            node(u"每日09:00、20:00投放"),
            node(description=u"补货中 ~ 09:25投放"),
        ])
        self.assertEqual(result.sale_time, u"09:25")

    def test_list_requires_classic_and_full_product_name(self):
        product = self.recognize([
            node(u"经典"), node(PRODUCT_FULL_TEXTS[0], bounds=(10, 20, 110, 80)),
        ])
        self.assertEqual(product.page, u"list")
        self.assertEqual(product.product_center, (60, 50))
        igou = self.recognize([node(u"经典"), node(u"鼓乐飞天")])
        self.assertEqual(igou.page, u"igou")

    def test_home_and_unknown(self):
        self.assertEqual(self.recognize([node(u"i购")]).page, u"home")
        self.assertEqual(self.recognize([]).page, u"unknown")

    def test_order_quantity_accepts_only_explicit_formats(self):
        cases = (
            ([node(u"提交订单"), node(u"商品数量：2瓶")], 2),
            ([node(u"立即支付"), node(u"数量×6")], 6),
            ([node(u"飞天53%vol 500ml"), node(u"×2")], 2),
            ([node(u"共2件")], 2),
            ([node(u"2 瓶")], 2),
        )
        for nodes, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(
                    order_quantity_from_nodes(freeze_nodes(nodes)), expected
                )

    def test_order_quantity_rejects_prices_ids_and_conflicts(self):
        self.assertEqual(order_quantity_from_nodes(freeze_nodes([
            node(u"提交订单"), node(u"￥1399.00"), node(u"500ml"),
            node(u"订单号20261229214000001"), node(u"2026-12-29 21:40:00"),
        ])), 0)
        self.assertEqual(order_quantity_from_nodes(freeze_nodes([
            node(u"数量：2"), node(u"数量：6"),
        ])), 0)

    def test_frozen_nodes_do_not_follow_raw_dict_mutation(self):
        raw = [node(u"数量")]
        frozen = freeze_nodes(raw)
        raw[0][u"t"] = u"i购"
        raw[0][u"b"][0] = 900
        self.assertEqual(frozen[0].text, u"数量")
        self.assertEqual(frozen[0].bounds, (0, 0, 100, 40))
        with self.assertRaises(AttributeError):
            frozen[0].text = u"改不动"


class OrderQuantityBridge(object):
    """只提供成功页节点，验证成功处理不会要求任何点击能力。"""

    def __init__(self, nodes):
        self.nodes = nodes

    def dump_nodes(self):
        return self.nodes


class OrderPageQuantityTest(unittest.TestCase):

    def _run_success(self, nodes, detail_quantity):
        flow = FlowCore(OrderQuantityBridge(nodes), None)
        flow.purchase_quantity = detail_quantity
        reported = []
        flow.on_popup_success = lambda: reported.append(flow.purchase_quantity)
        flow._on_order_page()
        self.assertTrue(flow.success)
        self.assertEqual(reported, [flow.purchase_quantity])
        return flow.purchase_quantity

    def test_order_page_quantity_overrides_detail_value(self):
        self.assertEqual(self._run_success([
            node(u"提交订单"), node(u"商品数量：2瓶"),
        ], 6), 2)

    def test_unreadable_order_quantity_falls_back_to_detail(self):
        self.assertEqual(self._run_success([
            node(u"立即支付"), node(u"￥1399.00"), node(u"500ml"),
        ], 6), 6)

    def test_both_unreadable_remain_unknown(self):
        self.assertEqual(self._run_success([
            node(u"立即支付"), node(u"订单号20261229214000001"),
        ], 0), 0)


class DumpBridge(object):
    """只提供 dump_nodes；若采样器尝试点击会直接 AttributeError。"""

    def __init__(self):
        self.calls = 0
        self.nodes = [node(u"数量"), node(u"09:00投放")]

    def dump_nodes(self):
        self.calls += 1
        return self.nodes


class ScreenSamplerTest(unittest.TestCase):

    def setUp(self):
        self.sampler = None

    def tearDown(self):
        if self.sampler is not None:
            self.sampler.stop()

    def _wait_sequence(self, sequence):
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            snapshot = self.sampler.latest(max_age=None)
            if snapshot is not None and snapshot.sequence >= sequence:
                return snapshot
            time.sleep(0.002)
        self.fail(u"采样器未在 1 秒内发布序号 %d" % sequence)

    def test_single_thread_publishes_sequenced_immutable_snapshots(self):
        bridge = DumpBridge()
        self.sampler = ScreenSampler(bridge, interval=0.001)
        self.assertTrue(self.sampler.start())
        self.assertFalse(self.sampler.start(), u"重复 start 不得再开线程")
        first = self._wait_sequence(1)
        second = self._wait_sequence(2)
        self.assertGreater(second.sequence, first.sequence)
        self.assertGreaterEqual(second.started_at, first.sampled_at)
        self.assertEqual(second.recognition.page, u"detail")
        self.assertEqual(second.recognition.sale_time, u"09:00")
        self.assertGreaterEqual(second.duration, 0.0)

    def test_old_snapshot_is_not_changed_by_later_raw_data(self):
        bridge = DumpBridge()
        self.sampler = ScreenSampler(bridge, interval=0.001)
        self.sampler.start()
        old = self._wait_sequence(1)
        bridge.nodes = [node(u"i购")]
        self._wait_sequence(old.sequence + 1)
        self.assertEqual(old.recognition.page, u"detail")

    def test_expired_snapshot_falls_back_to_none(self):
        bridge = DumpBridge()
        self.sampler = ScreenSampler(bridge, interval=0.001)
        self.sampler.start()
        self._wait_sequence(1)
        self.assertIsNone(self.sampler.latest(max_age=-1.0))

    def test_stop_is_idempotent(self):
        self.sampler = ScreenSampler(DumpBridge(), interval=0.001)
        self.sampler.start()
        self._wait_sequence(1)
        self.assertTrue(self.sampler.stop())
        self.assertTrue(self.sampler.stop())
        self.assertFalse(self.sampler.is_alive)


class StaticSampler(object):
    """向 FlowCore 发布一张可控快照。"""

    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.stop_calls = 0
        self.is_alive = True

    def latest(self, max_age=0.25):
        return self.snapshot

    def stop(self):
        self.stop_calls += 1
        self.is_alive = False
        return True


class FlowSnapshotBoundaryTest(unittest.TestCase):

    def setUp(self):
        recognition = ScreenRecognizer().recognize(
            freeze_nodes([node(u"数量"), node(u"立即抢购")])
        )
        self.snapshot = ScreenSnapshot(7, 10.0, 10.01, 0.01, recognition)
        self.sampler = StaticSampler(self.snapshot)
        self.flow = FlowCore(object(), None)
        self.flow._screen_sampler = self.sampler

    def test_snapshot_sequence_and_start_time_filter_preclick_data(self):
        self.assertIs(
            self.flow._latest_screen_snapshot(after_sequence=6), self.snapshot
        )
        self.assertIsNone(
            self.flow._latest_screen_snapshot(after_sequence=7)
        )
        self.assertIsNone(
            self.flow._latest_screen_snapshot(started_after=10.0)
        )
        self.assertIs(
            self.flow._latest_screen_snapshot(started_after=9.9), self.snapshot
        )

    def test_current_page_uses_pure_snapshot(self):
        # object() 没有任何文字桥接方法；命中快照就不应回退访问它。
        self.assertEqual(self.flow._current_page(), u"detail")

    def test_reset_and_finish_each_stop_old_sampler(self):
        self.flow.reset(datetime(2026, 12, 11, 9, 0, 0))
        self.assertEqual(self.sampler.stop_calls, 1)
        self.assertIsNone(self.flow._screen_sampler)
        second = StaticSampler(self.snapshot)
        self.flow._screen_sampler = second
        self.flow._finish(True, u"测试结束")
        self.assertEqual(second.stop_calls, 1)
        self.assertIsNone(self.flow._screen_sampler)


if __name__ == "__main__":
    unittest.main()
# -*- coding: utf-8 -*-
"""独立节点采样与纯页面识别的边界测试。"""

import time
import unittest
from datetime import datetime

from config import PRODUCT_FULL_TEXTS
from flow_core import FlowCore
from screen_recognition import ScreenRecognizer, ScreenSnapshot, freeze_nodes
from screen_sampler import ScreenSampler


def node(text=u"", description=u"", bounds=(0, 0, 100, 40)):
    """构造 Android dump 格式的测试节点。"""
    return {u"t": text, u"d": description, u"b": list(bounds)}


class ScreenRecognitionTest(unittest.TestCase):

    def setUp(self):
        self.recognizer = ScreenRecognizer()

    def recognize(self, nodes):
        return self.recognizer.recognize(freeze_nodes(nodes))

    def test_detail_and_all_button_semantics(self):
        result = self.recognize([
            node(u"数量"),
            node(u"立即购买"),
            node(u"填字"),
            node(u"提交订单"),
            node(u"当前人数过多"),
        ])
        self.assertEqual(result.page, u"detail")
        self.assertEqual(result.buy_text, u"立即购买")
        self.assertTrue(result.verify_popup)
        self.assertTrue(result.order_page)
        self.assertTrue(result.soft_hint)

    def test_exact_sale_time_ignores_explanation(self):
        result = self.recognize([
            node(u"每日09:00、20:00投放"),
            node(description=u"补货中 ~ 09:25投放"),
        ])
        self.assertEqual(result.sale_time, u"09:25")

    def test_list_requires_classic_and_full_product_name(self):
        product = self.recognize([
            node(u"经典"), node(PRODUCT_FULL_TEXTS[0], bounds=(10, 20, 110, 80)),
        ])
        self.assertEqual(product.page, u"list")
        self.assertEqual(product.product_center, (60, 50))
        igou = self.recognize([node(u"经典"), node(u"鼓乐飞天")])
        self.assertEqual(igou.page, u"igou")

    def test_home_and_unknown(self):
        self.assertEqual(self.recognize([node(u"i购")]).page, u"home")
        self.assertEqual(self.recognize([]).page, u"unknown")

    def test_frozen_nodes_do_not_follow_raw_dict_mutation(self):
        raw = [node(u"数量")]
        frozen = freeze_nodes(raw)
        raw[0][u"t"] = u"i购"
        raw[0][u"b"][0] = 900
        self.assertEqual(frozen[0].text, u"数量")
        self.assertEqual(frozen[0].bounds, (0, 0, 100, 40))
        with self.assertRaises(AttributeError):
            frozen[0].text = u"改不动"


class DumpBridge(object):
    """只提供 dump_nodes；若采样器尝试点击会直接 AttributeError。"""

    def __init__(self):
        self.calls = 0
        self.nodes = [node(u"数量"), node(u"09:00投放")]

    def dump_nodes(self):
        self.calls += 1
        return self.nodes


class ScreenSamplerTest(unittest.TestCase):

    def setUp(self):
        self.sampler = None

    def tearDown(self):
        if self.sampler is not None:
            self.sampler.stop()

    def _wait_sequence(self, sequence):
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            snapshot = self.sampler.latest(max_age=None)
            if snapshot is not None and snapshot.sequence >= sequence:
                return snapshot
            time.sleep(0.002)
        self.fail(u"采样器未在 1 秒内发布序号 %d" % sequence)

    def test_single_thread_publishes_sequenced_immutable_snapshots(self):
        bridge = DumpBridge()
        self.sampler = ScreenSampler(bridge, interval=0.001)
        self.assertTrue(self.sampler.start())
        self.assertFalse(self.sampler.start(), u"重复 start 不得再开线程")
        first = self._wait_sequence(1)
        second = self._wait_sequence(2)
        self.assertGreater(second.sequence, first.sequence)
        self.assertGreaterEqual(second.started_at, first.sampled_at)
        self.assertEqual(second.recognition.page, u"detail")
        self.assertEqual(second.recognition.sale_time, u"09:00")
        self.assertGreaterEqual(second.duration, 0.0)

    def test_old_snapshot_is_not_changed_by_later_raw_data(self):
        bridge = DumpBridge()
        self.sampler = ScreenSampler(bridge, interval=0.001)
        self.sampler.start()
        old = self._wait_sequence(1)
        bridge.nodes = [node(u"i购")]
        self._wait_sequence(old.sequence + 1)
        self.assertEqual(old.recognition.page, u"detail")

    def test_expired_snapshot_falls_back_to_none(self):
        bridge = DumpBridge()
        self.sampler = ScreenSampler(bridge, interval=0.001)
        self.sampler.start()
        self._wait_sequence(1)
        self.assertIsNone(self.sampler.latest(max_age=-1.0))

    def test_stop_is_idempotent(self):
        self.sampler = ScreenSampler(DumpBridge(), interval=0.001)
        self.sampler.start()
        self._wait_sequence(1)
        self.assertTrue(self.sampler.stop())
        self.assertTrue(self.sampler.stop())
        self.assertFalse(self.sampler.is_alive)


class StaticSampler(object):
    """向 FlowCore 发布一张可控快照。"""

    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.stop_calls = 0
        self.is_alive = True

    def latest(self, max_age=0.25):
        return self.snapshot

    def stop(self):
        self.stop_calls += 1
        self.is_alive = False
        return True


class FlowSnapshotBoundaryTest(unittest.TestCase):

    def setUp(self):
        recognition = ScreenRecognizer().recognize(
            freeze_nodes([node(u"数量"), node(u"立即抢购")])
        )
        self.snapshot = ScreenSnapshot(7, 10.0, 10.01, 0.01, recognition)
        self.sampler = StaticSampler(self.snapshot)
        self.flow = FlowCore(object(), None)
        self.flow._screen_sampler = self.sampler

    def test_snapshot_sequence_and_start_time_filter_preclick_data(self):
        self.assertIs(
            self.flow._latest_screen_snapshot(after_sequence=6), self.snapshot
        )
        self.assertIsNone(
            self.flow._latest_screen_snapshot(after_sequence=7)
        )
        self.assertIsNone(
            self.flow._latest_screen_snapshot(started_after=10.0)
        )
        self.assertIs(
            self.flow._latest_screen_snapshot(started_after=9.9), self.snapshot
        )

    def test_current_page_uses_pure_snapshot(self):
        # object() 没有任何文字桥接方法；命中快照就不应回退访问它。
        self.assertEqual(self.flow._current_page(), u"detail")

    def test_reset_and_finish_each_stop_old_sampler(self):
        self.flow.reset(datetime(2026, 12, 11, 9, 0, 0))
        self.assertEqual(self.sampler.stop_calls, 1)
        self.assertIsNone(self.flow._screen_sampler)
        second = StaticSampler(self.snapshot)
        self.flow._screen_sampler = second
        self.flow._finish(True, u"测试结束")
        self.assertEqual(second.stop_calls, 1)
        self.assertIsNone(self.flow._screen_sampler)


if __name__ == "__main__":
    unittest.main()
