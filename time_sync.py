# -*- coding: utf-8 -*-
"""
服务器时间校准：算出「服务器时间 − 手机本地时间」的偏移（秒）。

抢购成败由服务器整点决定，手机时钟漂移几百毫秒~几秒都会让第一击
早/晚。每次武装前校准一次，流程里所有整点判定改用 手机时间+偏移。

- 首选 NTP（UDP 123，毫秒级，纯标准库，无新依赖）；
- NTP 被运营商拦（UDP 受限）→ 退回读 HTTPS 响应 Date 头（秒级）；
- 两者都失败返回 None，调用方按偏移 0（纯手机时间）运行并记日志。

用法：
    offset, source = fetch_offset()   # offset: float 秒；source: NTP/HTTP-Date/None
"""

import socket
import struct
import time
import urllib.request
from datetime import datetime
from email.utils import parsedate_to_datetime

NTP_EPOCH = 2208988800  # NTP 1900 年与 Unix 1970 年的秒差
NTP_HOST = u"ntp.aliyun.com"
NTP_PORT = 123
HTTP_DATE_URL = u"https://www.baidu.com/"
MAX_ABS_OFFSET = 120.0  # 偏移超过 ±120 秒视为不可信（手机时间太离谱）
# 一次校准连采几次 NTP：误差主要来自上下行路径不对称，RTT 越小这一项
# 越小，所以「取最小 RTT」比「取平均」更接近真值。3 次约 1~3 秒。
NTP_SAMPLES = 3


def _ntp_timestamp(unix_seconds):
    """把 Unix 时间编码为 NTP 的 64 位秒＋小数时间戳。"""
    whole = int(unix_seconds)
    fraction = int((unix_seconds - whole) * float(2 ** 32)) & 0xFFFFFFFF
    return struct.pack(u"!II", whole + NTP_EPOCH, fraction)


def parse_ntp_response(data, expected_origin=None):
    """
    解析 NTP 48 字节应答，返回服务器发射时刻的 Unix 秒。
    expected_origin 为本次请求的 64 位发送时间戳；传入后校验响应的
    Origin Timestamp，防止把旧包或其它请求的响应用于时间校准。
    """
    if len(data) < 48:
        raise ValueError(u"NTP 应答不足 48 字节")
    mode = data[0] & 0x07
    if mode not in (4, 5):
        raise ValueError(u"NTP 应答模式无效：%d" % mode)
    if expected_origin is not None and data[24:32] != expected_origin:
        raise ValueError(u"NTP Origin Timestamp 与本次请求不匹配")
    tx = struct.unpack(u"!I", data[40:44])[0]
    frac = struct.unpack(u"!I", data[44:48])[0]
    return tx - NTP_EPOCH + frac / float(2 ** 32)


def ntp_sample_details(host=NTP_HOST, port=NTP_PORT, timeout=1.0):
    """单次 NTP 采样，返回毫秒日志所需的时间、RTT 与估计误差。"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sent_wall = time.time()
        sent_at = time.monotonic()
        origin = _ntp_timestamp(sent_wall)
        # LI=0 VN=3 Mode=3；Transmit Timestamp 写入客户端发送时刻。
        packet = b"\x1b" + 47 * b"\x00"
        packet = packet[:40] + origin
        sock.sendto(packet, (host, port))
        data, _addr = sock.recvfrom(1024)
        got_at = time.monotonic()
        got_wall = time.time()
    server_tx = parse_ntp_response(data, expected_origin=origin)
    rtt = got_at - sent_at
    local_mid = (sent_wall + got_wall) / 2.0
    server_now = server_tx + rtt / 2.0
    return {
        u"offset": server_now - local_mid,
        u"rtt": rtt,
        u"server_epoch": server_now,
        u"client_send_epoch": sent_wall,
        u"client_receive_epoch": got_wall,
        u"estimated_error": rtt / 2.0,
        u"precision": u"millisecond",
    }


def ntp_sample(host=NTP_HOST, port=NTP_PORT, timeout=1.0):
    """
    单次 NTP 采样，返回 (偏移秒, 往返时延秒)。

    偏移 = 服务器发射时刻 + 半个 RTT − 本机时间；RTT 同时返回，
    供上层挑「路径最短」的那次结果。
    """
    details = ntp_sample_details(host, port, timeout)
    return details[u"offset"], details[u"rtt"]


def ntp_offset(host=NTP_HOST, port=NTP_PORT, timeout=1.0):
    """
    向 NTP 服务器取偏移（秒）：连采 NTP_SAMPLES 次，取 RTT 最小的那一次。

    全部采样失败才抛异常，由 fetch_offset 退回 HTTP-Date。
    """
    best = None
    last_error = None
    for _ in range(max(1, NTP_SAMPLES)):
        try:
            offset, rtt = ntp_sample(host, port, timeout)
        except Exception as exc:
            last_error = exc
            continue
        if best is None or rtt < best[1]:
            best = (offset, rtt)
    if best is None:
        raise last_error if last_error is not None else OSError(
            u"NTP 无可用样本"
        )
    return best[0]


def ntp_offset_details(host=NTP_HOST, port=NTP_PORT, timeout=1.0):
    """连采 NTP，返回最小 RTT 样本及其毫秒级校准元数据。"""
    best = None
    last_error = None
    samples_used = 0
    for _ in range(max(1, NTP_SAMPLES)):
        try:
            details = ntp_sample_details(host, port, timeout)
            samples_used += 1
        except Exception as exc:
            last_error = exc
            continue
        if best is None or details[u"rtt"] < best[u"rtt"]:
            best = details
    if best is None:
        raise last_error if last_error is not None else OSError(
            u"NTP 无可用样本"
        )
    best[u"samples_used"] = samples_used
    return best


def parse_http_date(header_value):
    """解析 HTTP Date 头（RFC 1123）为 Unix 时间戳。纯函数。"""
    if not header_value:
        raise ValueError(u"无 Date 头")
    return parsedate_to_datetime(header_value).timestamp()


def http_date_offset_details(url=HTTP_DATE_URL, timeout=2.0):
    """HTTP Date 降级采样；明确标记秒级精度及误差下界。"""
    before = time.time()
    started = time.monotonic()
    request = urllib.request.Request(url, headers={u"User-Agent": u"Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        header = resp.headers.get(u"Date")
        after = time.time()
        got_at = time.monotonic()
    server_epoch = parse_http_date(header)
    rtt = got_at - started
    local_mid = (before + after) / 2.0
    return {
        u"offset": server_epoch - local_mid,
        u"rtt": rtt,
        u"server_epoch": server_epoch + rtt / 2.0,
        u"client_send_epoch": before,
        u"client_receive_epoch": after,
        # Date 头没有小数秒，除网络不对称外还含最高约 0.5 秒量化误差。
        u"estimated_error": 0.5 + rtt / 2.0,
        u"precision": u"second",
        u"samples_used": 1,
    }


def http_date_offset(url=HTTP_DATE_URL, timeout=2.0):
    """读 HTTPS Date 头算偏移（秒级降级，兼容原调用方）。"""
    return http_date_offset_details(url, timeout)[u"offset"]


def fetch_offset_details():
    """优先 NTP、HTTP Date 兜底；成功返回校准元数据，失败返回 None。"""
    try:
        details = ntp_offset_details()
        if abs(details[u"offset"]) <= MAX_ABS_OFFSET:
            details[u"source"] = u"NTP"
            return details
    except Exception:
        pass
    try:
        details = http_date_offset_details()
        if abs(details[u"offset"]) <= MAX_ABS_OFFSET:
            details[u"source"] = u"HTTP-Date"
            return details
    except Exception:
        pass
    return None


def fetch_offset():
    """
    取一次时间偏移：先 NTP 后 HTTP Date。
    返回 (offset, source)；失败返回 (None, None)。
    """
    try:
        offset = ntp_offset()
        if abs(offset) <= MAX_ABS_OFFSET:
            return offset, u"NTP"
    except Exception:
        pass
    try:
        offset = http_date_offset()
        if abs(offset) <= MAX_ABS_OFFSET:
            return offset, u"HTTP-Date"
    except Exception:
        pass
    return None, None


if __name__ == u"__main__":
    offset, source = fetch_offset()
    if source is None:
        print(u"校准失败（NTP/HTTP-Date 都不可用）")
    else:
        print(u"来源 %s，偏移 %.3f 秒（服务器时间 − 手机时间）"
              % (source, offset))
        print(u"手机现在：%s" % datetime.now())
        print(u"服务器现在：%s" % (datetime.fromtimestamp(
            time.time() + offset)))
