# -*- coding: utf-8 -*-
"""
纯节点识别：把一次不可变节点快照转换成页面语义。

本模块不访问桥接、不点击、不修改业务流程。Android dump 的字段 ``t``、
``d``、``b`` 分别对应文字、内容描述和绝对像素 bounds；进入识别器前先由
``freeze_nodes`` 转成 tuple，避免调用方随后修改原字典而污染已发布结果。
"""

import re
from collections import namedtuple

from config import (
    PRODUCT_FULL_TEXTS,
    BUY_NOW_TEXTS,
    VERIFY_POPUP_TEXTS,
    ORDER_PAGE_TEXTS,
    SOFT_HINT_TEXTS,
    SOLD_OUT_TEXTS,
    BUTTON_TIME_EXACT_REGEX,
    IGOU_TAB_TEXT,
    JINGDIAN_TAB_TEXT,
)


ScreenNode = namedtuple("ScreenNode", "text description bounds")
ScreenRecognition = namedtuple(
    "ScreenRecognition",
    "page product_center buy_text sale_time sold_out order_page "
    "verify_popup soft_hint",
)
ScreenSnapshot = namedtuple(
    "ScreenSnapshot",
    "sequence started_at sampled_at duration recognition",
)

# 订单页瓶数只接受明确的数量语境，绝不把价格、容量、日期或订单号
# 中的普通数字当成瓶数。多种格式冲突时返回 0，让业务层安全回退。
_ORDER_QUANTITY_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"(?:购买数量|商品数量|订单数量|数量)\s*[:：]?\s*"
    r"(?:[xX×*]\s*)?(?<!\d)(\d{1,2})(?!\d)\s*(?:瓶|件)?",
    r"(?<!\d)(\d{1,2})(?!\d)\s*瓶",
    r"(?:共|合计)\s*(?<!\d)(\d{1,2})(?!\d)\s*件",
    r"(?<![A-Za-z0-9])[xX×*]\s*(?<!\d)(\d{1,2})(?!\d)\s*(?:瓶|件)?",
))


def _text(value):
    """把 Java/Python 文本安全归一成 unicode，空值转为空串。"""
    if value is None:
        return u""
    return u"%s" % value


def _bounds(value):
    """校验并冻结 [left, top, right, bottom]，无效值返回 None。"""
    try:
        if len(value) != 4:
            return None
        left, top, right, bottom = tuple(int(item) for item in value)
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom
    except (TypeError, ValueError):
        return None


def freeze_nodes(nodes):
    """把 dump 字典列表冻结成 ``ScreenNode`` tuple。"""
    frozen = []
    for node in nodes or ():
        if isinstance(node, ScreenNode):
            frozen.append(node)
            continue
        try:
            frozen.append(ScreenNode(
                _text(node.get(u"t")),
                _text(node.get(u"d")),
                _bounds(node.get(u"b")),
            ))
        except (AttributeError, TypeError):
            # 单个坏节点不能让整次采样失败。
            continue
    return tuple(frozen)


def _single_order_quantity(values, pattern):
    """同一格式只接受唯一数值；无匹配返回 None，冲突返回 0。"""
    quantities = set()
    for value in values:
        for match in pattern.finditer(value):
            quantity = int(match.group(1))
            if 1 <= quantity <= 99:
                quantities.add(quantity)
    if not quantities:
        return None
    if len(quantities) != 1:
        return 0
    return quantities.pop()


def order_quantity_from_nodes(nodes):
    """从订单/支付页冻结节点读取成交瓶数；未识别或冲突返回 0。"""
    values = tuple(
        value
        for node in nodes
        for value in (node.text, node.description)
        if value
    )
    for pattern in _ORDER_QUANTITY_PATTERNS:
        quantity = _single_order_quantity(values, pattern)
        if quantity is not None:
            return quantity
    return 0


class ScreenRecognizer(object):
    """无状态纯识别器；同一节点快照始终得到同一识别结果。"""

    def __init__(self):
        """预编译按钮整段正则，避免每个采样周期重复编译。"""
        self._sale_time_pattern = re.compile(BUTTON_TIME_EXACT_REGEX)

    @staticmethod
    def _values(nodes):
        """展开所有非空文字/描述，保持节点原顺序。"""
        return tuple(
            value
            for node in nodes
            for value in (node.text, node.description)
            if value
        )

    @staticmethod
    def _contains(values, candidates):
        """模拟桥接的包含语义：任一节点文字包含任一候选即命中。"""
        return any(
            candidate in value
            for value in values
            for candidate in candidates
        )

    @staticmethod
    def _product_center(nodes):
        """完整商品名节点的几何中心；无有效 bounds 时返回 None。"""
        for node in nodes:
            if node.bounds is None:
                continue
            for value in (node.text, node.description):
                if any(name in value for name in PRODUCT_FULL_TEXTS):
                    left, top, right, bottom = node.bounds
                    return (left + right) // 2, (top + bottom) // 2
        return None

    def _sale_time(self, values):
        """只接受整段 ``HH:MM投放/备货中``，并返回第一个捕获分组。"""
        for value in values:
            match = self._sale_time_pattern.match(value)
            if match is not None and match.end() == len(value):
                return match.group(1)
        return None

    def recognize(self, nodes):
        """识别冻结节点，返回不可变 ``ScreenRecognition``。"""
        nodes = tuple(nodes)
        values = self._values(nodes)
        product_center = self._product_center(nodes)
        has_classic = self._contains(values, (JINGDIAN_TAB_TEXT,))

        if self._contains(values, (u"数量",)):
            page = u"detail"
        elif has_classic and product_center is not None:
            page = u"list"
        elif has_classic:
            page = u"igou"
        elif self._contains(values, (IGOU_TAB_TEXT,)):
            page = u"home"
        else:
            page = u"unknown"

        buy_text = next(
            (text for text in BUY_NOW_TEXTS
             if self._contains(values, (text,))),
            None,
        )
        return ScreenRecognition(
            page=page,
            product_center=product_center,
            buy_text=buy_text,
            sale_time=self._sale_time(values),
            sold_out=self._contains(values, SOLD_OUT_TEXTS),
            order_page=self._contains(values, ORDER_PAGE_TEXTS),
            verify_popup=self._contains(values, VERIFY_POPUP_TEXTS),
            soft_hint=self._contains(values, SOFT_HINT_TEXTS),
        )
# -*- coding: utf-8 -*-
"""
纯节点识别：把一次不可变节点快照转换成页面语义。

本模块不访问桥接、不点击、不修改业务流程。Android dump 的字段 ``t``、
``d``、``b`` 分别对应文字、内容描述和绝对像素 bounds；进入识别器前先由
``freeze_nodes`` 转成 tuple，避免调用方随后修改原字典而污染已发布结果。
"""

import re
from collections import namedtuple

from config import (
    PRODUCT_FULL_TEXTS,
    BUY_NOW_TEXTS,
    VERIFY_POPUP_TEXTS,
    ORDER_PAGE_TEXTS,
    SOFT_HINT_TEXTS,
    SOLD_OUT_TEXTS,
    BUTTON_TIME_EXACT_REGEX,
    IGOU_TAB_TEXT,
    JINGDIAN_TAB_TEXT,
)


ScreenNode = namedtuple("ScreenNode", "text description bounds")
ScreenRecognition = namedtuple(
    "ScreenRecognition",
    "page product_center buy_text sale_time sold_out order_page "
    "verify_popup soft_hint",
)
ScreenSnapshot = namedtuple(
    "ScreenSnapshot",
    "sequence started_at sampled_at duration recognition",
)


def _text(value):
    """把 Java/Python 文本安全归一成 unicode，空值转为空串。"""
    if value is None:
        return u""
    return u"%s" % value


def _bounds(value):
    """校验并冻结 [left, top, right, bottom]，无效值返回 None。"""
    try:
        if len(value) != 4:
            return None
        left, top, right, bottom = tuple(int(item) for item in value)
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom
    except (TypeError, ValueError):
        return None


def freeze_nodes(nodes):
    """把 dump 字典列表冻结成 ``ScreenNode`` tuple。"""
    frozen = []
    for node in nodes or ():
        if isinstance(node, ScreenNode):
            frozen.append(node)
            continue
        try:
            frozen.append(ScreenNode(
                _text(node.get(u"t")),
                _text(node.get(u"d")),
                _bounds(node.get(u"b")),
            ))
        except (AttributeError, TypeError):
            # 单个坏节点不能让整次采样失败。
            continue
    return tuple(frozen)


class ScreenRecognizer(object):
    """无状态纯识别器；同一节点快照始终得到同一识别结果。"""

    def __init__(self):
        """预编译按钮整段正则，避免每个采样周期重复编译。"""
        self._sale_time_pattern = re.compile(BUTTON_TIME_EXACT_REGEX)

    @staticmethod
    def _values(nodes):
        """展开所有非空文字/描述，保持节点原顺序。"""
        return tuple(
            value
            for node in nodes
            for value in (node.text, node.description)
            if value
        )

    @staticmethod
    def _contains(values, candidates):
        """模拟桥接的包含语义：任一节点文字包含任一候选即命中。"""
        return any(
            candidate in value
            for value in values
            for candidate in candidates
        )

    @staticmethod
    def _product_center(nodes):
        """完整商品名节点的几何中心；无有效 bounds 时返回 None。"""
        for node in nodes:
            if node.bounds is None:
                continue
            for value in (node.text, node.description):
                if any(name in value for name in PRODUCT_FULL_TEXTS):
                    left, top, right, bottom = node.bounds
                    return (left + right) // 2, (top + bottom) // 2
        return None

    def _sale_time(self, values):
        """只接受整段 ``HH:MM投放/备货中``，并返回第一个捕获分组。"""
        for value in values:
            match = self._sale_time_pattern.match(value)
            if match is not None and match.end() == len(value):
                return match.group(1)
        return None

    def recognize(self, nodes):
        """识别冻结节点，返回不可变 ``ScreenRecognition``。"""
        nodes = tuple(nodes)
        values = self._values(nodes)
        product_center = self._product_center(nodes)
        has_classic = self._contains(values, (JINGDIAN_TAB_TEXT,))

        if self._contains(values, (u"数量",)):
            page = u"detail"
        elif has_classic and product_center is not None:
            page = u"list"
        elif has_classic:
            page = u"igou"
        elif self._contains(values, (IGOU_TAB_TEXT,)):
            page = u"home"
        else:
            page = u"unknown"

        buy_text = next(
            (text for text in BUY_NOW_TEXTS
             if self._contains(values, (text,))),
            None,
        )
        return ScreenRecognition(
            page=page,
            product_center=product_center,
            buy_text=buy_text,
            sale_time=self._sale_time(values),
            sold_out=self._contains(values, SOLD_OUT_TEXTS),
            order_page=self._contains(values, ORDER_PAGE_TEXTS),
            verify_popup=self._contains(values, VERIFY_POPUP_TEXTS),
            soft_hint=self._contains(values, SOFT_HINT_TEXTS),
        )
