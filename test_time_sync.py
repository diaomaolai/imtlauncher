# -*- coding: utf-8 -*-
"""
time_sync 单元测试（纯函数，不联网）：
NTP 应答解析、HTTP Date 头解析、偏移取值边界。

运行：
    D:\\python\\python.exe test_time_sync.py
"""

import unittest
from unittest import mock

import time_sync


class TimeSyncTest(unittest.TestCase):

    def test_parse_ntp_response(self):
        """NTP 48 字节应答 → Unix 时间戳"""
        import struct
        tx = time_sync.NTP_EPOCH + 1792544433  # 2026-10-20 17:00:33 UTC
        data = bytearray(48)
        data[0] = 4  # server mode
        data[40:44] = struct.pack(u"!I", tx)
        data[44:48] = struct.pack(u"!I", 0)
        self.assertAlmostEqual(
            time_sync.parse_ntp_response(bytes(data)), 1792544433.0
        )

    def test_parse_ntp_too_short(self):
        with self.assertRaises(ValueError):
            time_sync.parse_ntp_response(b"\x00" * 10)

    def test_parse_http_date(self):
        """RFC1123 Date 头 → Unix 时间戳"""
        stamp = time_sync.parse_http_date(
            u"Tue, 20 Oct 2026 12:00:52 GMT"
        )
        self.assertAlmostEqual(stamp, 1792497652.0, delta=1.0)

    def test_parse_http_date_empty(self):
        with self.assertRaises(ValueError):
            time_sync.parse_http_date(u"")

    def test_origin_timestamp_must_match_request(self):
        data = bytearray(48)
        data[0] = 4
        data[24:32] = b"12345678"
        data[40:48] = time_sync._ntp_timestamp(1792544433.25)
        self.assertAlmostEqual(
            time_sync.parse_ntp_response(bytes(data), b"12345678"),
            1792544433.25,
        )
        with self.assertRaises(ValueError):
            time_sync.parse_ntp_response(bytes(data), b"87654321")

    def test_ntp_sample_sends_timestamp_and_returns_metadata(self):
        class FakeSocket(object):
            def __init__(self):
                self.packet = None
                self.response = None

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def settimeout(self, timeout):
                pass

            def sendto(self, packet, address):
                self.packet = packet
                response = bytearray(48)
                response[0] = 4
                response[24:32] = packet[40:48]
                response[40:48] = time_sync._ntp_timestamp(1000.0)
                self.response = bytes(response)

            def recvfrom(self, size):
                return self.response, (u"ntp", 123)

        fake = FakeSocket()
        with mock.patch.object(time_sync.socket, "socket", return_value=fake), \
                mock.patch.object(time_sync.time, "time", side_effect=[1000.0, 1000.1]), \
                mock.patch.object(time_sync.time, "monotonic", side_effect=[200.0, 200.1]):
            details = time_sync.ntp_sample_details()
        self.assertEqual(len(fake.packet), 48)
        self.assertNotEqual(fake.packet[40:48], b"\x00" * 8)
        self.assertAlmostEqual(details[u"offset"], 0.0, delta=0.000001)
        self.assertAlmostEqual(details[u"rtt"], 0.1)
        self.assertEqual(details[u"precision"], u"millisecond")
        self.assertIn(u"estimated_error", details)

    def test_fetch_offset_fails_gracefully(self):
        """NTP 与 HTTP Date 都失败时返回 (None, None) 而不是抛异常"""
        import time_sync as ts
        old_ntp, old_http = ts.ntp_offset, ts.http_date_offset
        try:
            def boom(*_a, **_k):
                raise OSError(u"网络不可用")
            ts.ntp_offset = boom
            ts.http_date_offset = boom
            offset, source = ts.fetch_offset()
            self.assertIsNone(offset)
            self.assertIsNone(source)
        finally:
            ts.ntp_offset, ts.http_date_offset = old_ntp, old_http


if __name__ == "__main__":
    unittest.main()
