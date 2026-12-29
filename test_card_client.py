# -*- coding: utf-8 -*-
"""卡密前端接口契约测试；替换网络层，不访问真实服务器。"""

import unittest
from unittest import mock

import card_client


class CardClientContractTest(unittest.TestCase):
    """Swagger 前端卡密接口的 URL 与请求体必须与客户端一致。"""

    def setUp(self):
        self.post = mock.patch.object(
            card_client, "_post_json",
            return_value=(200, {
                "code": 200,
                "message": "success",
                "data": {},
            }),
        ).start()
        self.addCleanup(mock.patch.stopall)

    def test_login_contract(self):
        ok, _message, _data = card_client.card_login("CARD-1", "DEVICE-1")
        self.assertTrue(ok)
        self.post.assert_called_once_with("/api/card/login", {
            "card_no": "CARD-1",
            "device_id_raw": "DEVICE-1",
        })

    def test_info_contract(self):
        ok, _message, _data = card_client.card_info("CARD-1", "DEVICE-1")
        self.assertTrue(ok)
        self.post.assert_called_once_with("/api/card/info", {
            "card_no": "CARD-1",
            "device_id_raw": "DEVICE-1",
        })

    def test_decrease_contract(self):
        ok, _message, _data = card_client.card_decrease("CARD-1", "DEVICE-1")
        self.assertTrue(ok)
        self.post.assert_called_once_with("/api/card/decrease", {
            "card_no": "CARD-1",
            "device_id_raw": "DEVICE-1",
        })

    def test_rush_record_contract_is_independent_of_login(self):
        ok, _message, _data = card_client.rush_record(
            "CARD-1", "DEVICE-1;CARD-1;1;2026-12-29 21:00:00.000;20:00:00.000;抢购成功;6瓶", 1
        )
        self.assertTrue(ok)
        self.post.assert_called_once_with("/api/card/rush-record", {
            "card_no": "CARD-1",
            "result": "DEVICE-1;CARD-1;1;2026-12-29 21:00:00.000;20:00:00.000;抢购成功;6瓶",
            "status": 1,
        })
        self.assertNotIn("device_id_raw", self.post.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
