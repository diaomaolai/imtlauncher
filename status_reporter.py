# -*- coding: utf-8 -*-
"""
每日两场抢购结果的本地持久化、到期判定与报文拼装。

场次唯一键是完整的 ``window_end``（YYYY-MM-DD HH:MM:SS），不是单独的
10:00 / 21:00，因此跨天不会混淆。当前场之外未上报的记录进入队列，
晚上场武装不会覆盖上午场；只有服务器当前时间达到对应结束时刻才可上报。

实际网络请求仍在 card_client.py，本模块不访问网络。
"""

import json
import os
import threading
from datetime import datetime

from app_logger import resolve_log_dir
from scheduler import format_datetime_ms, session_end_text

STORE_FILE = u"status_report.json"
# 前五段保持旧版兼容，追加可读结果与实际瓶数，便于后台直接核对。
PAYLOAD_FORMAT = u"%s;%s;%s;%s;%s;%s;%s"
SESSION_TIME_FORMAT = u"%Y-%m-%d %H:%M:%S"


def now_text(now=None):
    """当前时间文本，固定保留三位毫秒。"""
    return format_datetime_ms(now if now is not None else datetime.now())


def session_due(window_end, now):
    """完整场次结束时刻是否已到；无法解析时绝不提前上报。"""
    if not window_end or now is None:
        return False
    try:
        end = datetime.strptime(window_end, SESSION_TIME_FORMAT)
    except (TypeError, ValueError):
        return False
    return now >= end


class StatusStore(object):
    """当前场＋历史待报队列的线程安全本地存储。"""

    def __init__(self, path=None):
        """初始化存储；path 主要用于测试。"""
        self._lock = threading.RLock()
        self.path = path if path else os.path.join(
            resolve_log_dir(), STORE_FILE
        )
        self.data = {
            u"card_no": u"",
            u"scheduled_time": u"",
            u"window_end": u"",
            u"status": 0,
            u"quantity": 0,
            u"updated": u"",
            u"reported": 1,
            u"charged": 1,
            u"pending_charge": u"",
            u"pending_charge_count": 0,
            u"pending_reports": [],
        }
        self._load()

    @staticmethod
    def _session_record(source):
        """提取一条独立场次记录，避免携带全局队列和扣次字段。"""
        try:
            quantity = max(0, int(source.get(u"quantity", 0) or 0))
        except (TypeError, ValueError):
            quantity = 0
        return {
            u"card_no": u"%s" % (source.get(u"card_no") or u""),
            u"scheduled_time": u"%s" % (
                source.get(u"scheduled_time") or u""
            ),
            u"window_end": u"%s" % (source.get(u"window_end") or u""),
            u"status": int(source.get(u"status", 0) or 0),
            u"quantity": quantity,
            u"updated": u"%s" % (source.get(u"updated") or u""),
            u"reported": int(source.get(u"reported", 0) or 0),
            u"charged": int(source.get(u"charged", 0) or 0),
        }

    @staticmethod
    def _has_session(record):
        """记录是否代表一场尚未上报的结果。"""
        return bool(
            not record.get(u"reported")
            and (record.get(u"window_end") or record.get(u"scheduled_time"))
        )

    def _load(self):
        """加载旧版单条记录及新版待报队列，并兼容旧扣次标记。"""
        try:
            with open(self.path, u"r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except Exception:
            pass
        with self._lock:
            queue = self.data.get(u"pending_reports")
            self.data[u"pending_reports"] = [
                self._session_record(item) for item in (queue or [])
                if isinstance(item, dict) and self._has_session(item)
            ]
            if self.data.get(u"pending_charge") \
                    and not self.data.get(u"pending_charge_count"):
                self.data[u"pending_charge_count"] = 1
            # 旧版本可能没有 window_end：用武装日期和默认场次边界补齐，
            # 不能因字段缺失而被独立上报线程提前上传。
            if not self.data.get(u"window_end") \
                    and self.data.get(u"scheduled_time") \
                    and self.data.get(u"updated"):
                updated = self.data.get(u"updated")
                for fmt in (u"%Y-%m-%d %H:%M:%S.%f", SESSION_TIME_FORMAT):
                    try:
                        moment = datetime.strptime(updated, fmt)
                        self.data[u"window_end"] = session_end_text(moment)
                        break
                    except (TypeError, ValueError):
                        continue

    def _save(self):
        """在锁内持久化，等待下一场或下次启动继续补报。"""
        with self._lock:
            try:
                with open(self.path, u"w", encoding="utf-8") as handle:
                    json.dump(self.data, handle, ensure_ascii=False)
            except Exception:
                pass

    def _set_current(self, record):
        """替换当前场字段，保留历史待报队列和待补扣信息。"""
        for key, value in self._session_record(record).items():
            self.data[key] = value

    def _queue_current(self):
        """把当前未上报场并入队列，同一结束时刻只保留一份。"""
        current = self._session_record(self.data)
        if not self._has_session(current):
            return
        queue = self.data.setdefault(u"pending_reports", [])
        for index, old in enumerate(queue):
            if old.get(u"window_end") != current.get(u"window_end"):
                continue
            # 同一场重复入队时合并成功状态和扣次状态，不重复上报。
            current[u"status"] = max(
                int(old.get(u"status", 0) or 0), current[u"status"]
            )
            current[u"charged"] = max(
                int(old.get(u"charged", 0) or 0), current[u"charged"]
            )
            # 旧记录已识别到成功瓶数时，不能因重复入队而丢成未知。
            if int(old.get(u"status", 0) or 0) == 1 \
                    and int(old.get(u"quantity", 0) or 0) > 0 \
                    and int(current.get(u"quantity", 0) or 0) <= 0:
                current[u"quantity"] = int(old.get(u"quantity", 0))
            queue[index] = current
            return
        queue.append(current)

    def mark_start(self, scheduled_time, card_no=u"", window_end=u""):
        """
        武装一场。相同完整 window_end 只更新定时并保留成功结果；
        换场时把旧未上报场放入队列，再创建 status=0 的新场。
        """
        scheduled_time = u"%s" % scheduled_time
        window_end = u"%s" % window_end
        with self._lock:
            same_session = (
                bool(window_end)
                and self.data.get(u"window_end") == window_end
                and not self.data.get(u"reported")
            )
            if same_session:
                self.data[u"card_no"] = u"%s" % (
                    card_no or self.data.get(u"card_no", u"")
                )
                self.data[u"scheduled_time"] = scheduled_time
                self.data[u"updated"] = now_text()
                self._save()
                return

            # 换场一律先保存当前场；即使随后恢复队列中的旧场，也不会
            # 把刚被替换的另一场弄丢。
            self._queue_current()
            queue = self.data.setdefault(u"pending_reports", [])
            restored = None
            remaining = []
            for record in queue:
                if window_end and record.get(u"window_end") == window_end:
                    restored = record
                else:
                    remaining.append(record)
            if restored is not None:
                self.data[u"pending_reports"] = remaining
                restored[u"card_no"] = u"%s" % (
                    card_no or restored.get(u"card_no", u"")
                )
                restored[u"scheduled_time"] = scheduled_time
                restored[u"updated"] = now_text()
                self._set_current(restored)
                self._save()
                return

            self._set_current({
                u"card_no": u"%s" % card_no,
                u"scheduled_time": scheduled_time,
                u"window_end": window_end,
                u"status": 0,
                u"quantity": 0,
                u"updated": now_text(),
                u"reported": 0,
                u"charged": 0,
            })
            self._save()

    def mark_success(self, quantity=0):
        """订单页出现：记录成功及实际识别瓶数，不立即上传。"""
        try:
            quantity = max(0, int(quantity or 0))
        except (TypeError, ValueError):
            quantity = 0
        with self._lock:
            self.data[u"status"] = 1
            self.data[u"quantity"] = quantity
            self.data[u"updated"] = now_text()
            self.data[u"reported"] = 0
            self._save()

    def clear(self, window_end=None):
        """清除指定已上报场；无参数时保留旧行为，只清当前场。"""
        with self._lock:
            if window_end and self.data.get(u"window_end") != window_end:
                self.data[u"pending_reports"] = [
                    record for record in self.data.get(u"pending_reports", [])
                    if record.get(u"window_end") != window_end
                ]
            else:
                self.data[u"scheduled_time"] = u""
                self.data[u"window_end"] = u""
                self.data[u"status"] = 0
                self.data[u"quantity"] = 0
                self.data[u"reported"] = 1
                self.data[u"charged"] = 1
                self.data[u"updated"] = now_text()
            self._save()

    def mark_charged(self, window_end=None):
        """在清除场次前持久化扣次状态，避免进程中断后重复扣次。"""
        with self._lock:
            if not window_end or self.data.get(u"window_end") == window_end:
                self.data[u"charged"] = 1
                self.data[u"updated"] = now_text()
            else:
                for record in self.data.get(u"pending_reports", []):
                    if record.get(u"window_end") == window_end:
                        record[u"charged"] = 1
                        record[u"updated"] = now_text()
                        break
            self._save()

    def is_charged(self, record=None):
        """指定记录或当前场是否已经扣过次。"""
        with self._lock:
            source = record if record is not None else self.data
            return bool(source.get(u"charged"))

    def window_end(self):
        """当前场结束时刻文本；历史场通过 next_pending 读取。"""
        with self._lock:
            return u"%s" % (self.data.get(u"window_end") or u"")

    def next_pending(self, now=None, due_only=False):
        """按先后场次返回一条待报快照；due_only=True 时未到期不上传。"""
        with self._lock:
            records = [
                dict(record) for record in self.data.get(u"pending_reports", [])
                if self._has_session(record)
            ]
            current = self._session_record(self.data)
            if self._has_session(current):
                records.append(current)
            for record in records:
                if due_only and not session_due(record.get(u"window_end"), now):
                    continue
                return record
            return None

    def pending_window_ends(self):
        """所有未上报场的完整结束时刻，按上报顺序排列。"""
        with self._lock:
            ends = [
                u"%s" % record.get(u"window_end", u"")
                for record in self.data.get(u"pending_reports", [])
                if self._has_session(record)
            ]
            current = self._session_record(self.data)
            if self._has_session(current):
                ends.append(u"%s" % current.get(u"window_end", u""))
            return ends

    def set_pending_charge(self, card_no):
        """每次扣次失败都累计一场，避免一天两场失败时少补一次。"""
        with self._lock:
            if self.data.get(u"pending_charge") \
                    and not self.data.get(u"pending_charge_count"):
                self.data[u"pending_charge_count"] = 1
            self.data[u"pending_charge"] = u"%s" % (
                card_no or self.data.get(u"pending_charge", u"")
            )
            self.data[u"pending_charge_count"] = int(
                self.data.get(u"pending_charge_count", 0) or 0
            ) + 1
            self._save()

    def pending_charge(self):
        """待补扣卡密；次数由 pending_charge_count 单独记录。"""
        with self._lock:
            return u"%s" % (self.data.get(u"pending_charge") or u"")

    def pending_charge_count(self):
        """尚未补扣的场次数。"""
        with self._lock:
            return int(self.data.get(u"pending_charge_count", 0) or 0)

    def clear_pending_charge(self):
        """完成一场补扣；还有另一场时保留标记继续补。"""
        with self._lock:
            count = max(0, self.pending_charge_count() - 1)
            self.data[u"pending_charge_count"] = count
            if count == 0:
                self.data[u"pending_charge"] = u""
            self._save()

    def has_pending(self):
        """当前场或历史队列中是否仍有未上报结果。"""
        with self._lock:
            if self._has_session(self.data):
                return True
            return any(
                self._has_session(record)
                for record in self.data.get(u"pending_reports", [])
            )

    def snapshot(self):
        """当前完整存储快照；队列内记录也复制，调用方不能改脏原件。"""
        with self._lock:
            result = dict(self.data)
            result[u"pending_reports"] = [
                dict(record) for record in self.data.get(u"pending_reports", [])
            ]
            return result

    def build_payload(self, device_code, card_no, now=None, record=None):
        """机器码;卡密;状态码;上报时间;场次时间;可读结果;瓶数。"""
        with self._lock:
            rec = record if record is not None else self._session_record(self.data)
            status = int(rec.get(u"status", 0) or 0)
            try:
                quantity = max(0, int(rec.get(u"quantity", 0) or 0))
            except (TypeError, ValueError):
                quantity = 0
            if status == 1:
                result_text = u"抢购成功"
                quantity_text = u"%d瓶" % quantity if quantity else u"瓶数未知"
            else:
                result_text = u"抢购失败"
                quantity_text = u"0瓶"
            return PAYLOAD_FORMAT % (
                device_code,
                card_no,
                status,
                now_text(now) if now is not None else now_text(),
                rec.get(u"scheduled_time", u""),
                result_text,
                quantity_text,
            )
# -*- coding: utf-8 -*-
"""
每日两场抢购结果的本地持久化、到期判定与报文拼装。

场次唯一键是完整的 ``window_end``（YYYY-MM-DD HH:MM:SS），不是单独的
10:00 / 21:00，因此跨天不会混淆。当前场之外未上报的记录进入队列，
晚上场武装不会覆盖上午场；只有服务器当前时间达到对应结束时刻才可上报。

实际网络请求仍在 card_client.py，本模块不访问网络。
"""

import json
import os
import threading
from datetime import datetime

from app_logger import resolve_log_dir
from scheduler import format_datetime_ms, session_end_text

STORE_FILE = u"status_report.json"
PAYLOAD_FORMAT = u"%s;%s;%s;%s;%s"
SESSION_TIME_FORMAT = u"%Y-%m-%d %H:%M:%S"


def now_text(now=None):
    """当前时间文本，固定保留三位毫秒。"""
    return format_datetime_ms(now if now is not None else datetime.now())


def session_due(window_end, now):
    """完整场次结束时刻是否已到；无法解析时绝不提前上报。"""
    if not window_end or now is None:
        return False
    try:
        end = datetime.strptime(window_end, SESSION_TIME_FORMAT)
    except (TypeError, ValueError):
        return False
    return now >= end


class StatusStore(object):
    """当前场＋历史待报队列的线程安全本地存储。"""

    def __init__(self, path=None):
        """初始化存储；path 主要用于测试。"""
        self._lock = threading.RLock()
        self.path = path if path else os.path.join(
            resolve_log_dir(), STORE_FILE
        )
        self.data = {
            u"card_no": u"",
            u"scheduled_time": u"",
            u"window_end": u"",
            u"status": 0,
            u"updated": u"",
            u"reported": 1,
            u"charged": 1,
            u"pending_charge": u"",
            u"pending_charge_count": 0,
            u"pending_reports": [],
        }
        self._load()

    @staticmethod
    def _session_record(source):
        """提取一条独立场次记录，避免携带全局队列和扣次字段。"""
        return {
            u"card_no": u"%s" % (source.get(u"card_no") or u""),
            u"scheduled_time": u"%s" % (
                source.get(u"scheduled_time") or u""
            ),
            u"window_end": u"%s" % (source.get(u"window_end") or u""),
            u"status": int(source.get(u"status", 0) or 0),
            u"updated": u"%s" % (source.get(u"updated") or u""),
            u"reported": int(source.get(u"reported", 0) or 0),
            u"charged": int(source.get(u"charged", 0) or 0),
        }

    @staticmethod
    def _has_session(record):
        """记录是否代表一场尚未上报的结果。"""
        return bool(
            not record.get(u"reported")
            and (record.get(u"window_end") or record.get(u"scheduled_time"))
        )

    def _load(self):
        """加载旧版单条记录及新版待报队列，并兼容旧扣次标记。"""
        try:
            with open(self.path, u"r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except Exception:
            pass
        with self._lock:
            queue = self.data.get(u"pending_reports")
            self.data[u"pending_reports"] = [
                self._session_record(item) for item in (queue or [])
                if isinstance(item, dict) and self._has_session(item)
            ]
            if self.data.get(u"pending_charge") \
                    and not self.data.get(u"pending_charge_count"):
                self.data[u"pending_charge_count"] = 1
            # 旧版本可能没有 window_end：用武装日期和默认场次边界补齐，
            # 不能因字段缺失而在登录时立即上传。
            if not self.data.get(u"window_end") \
                    and self.data.get(u"scheduled_time") \
                    and self.data.get(u"updated"):
                updated = self.data.get(u"updated")
                for fmt in (u"%Y-%m-%d %H:%M:%S.%f", SESSION_TIME_FORMAT):
                    try:
                        moment = datetime.strptime(updated, fmt)
                        self.data[u"window_end"] = session_end_text(moment)
                        break
                    except (TypeError, ValueError):
                        continue

    def _save(self):
        """在锁内持久化，等待下一场或下次启动继续补报。"""
        with self._lock:
            try:
                with open(self.path, u"w", encoding="utf-8") as handle:
                    json.dump(self.data, handle, ensure_ascii=False)
            except Exception:
                pass

    def _set_current(self, record):
        """替换当前场字段，保留历史待报队列和待补扣信息。"""
        for key, value in self._session_record(record).items():
            self.data[key] = value

    def _queue_current(self):
        """把当前未上报场并入队列，同一结束时刻只保留一份。"""
        current = self._session_record(self.data)
        if not self._has_session(current):
            return
        queue = self.data.setdefault(u"pending_reports", [])
        for index, old in enumerate(queue):
            if old.get(u"window_end") != current.get(u"window_end"):
                continue
            # 同一场重复入队时合并成功状态和扣次状态，不重复上报。
            current[u"status"] = max(
                int(old.get(u"status", 0) or 0), current[u"status"]
            )
            current[u"charged"] = max(
                int(old.get(u"charged", 0) or 0), current[u"charged"]
            )
            queue[index] = current
            return
        queue.append(current)

    def mark_start(self, scheduled_time, card_no=u"", window_end=u""):
        """
        武装一场。相同完整 window_end 只更新定时并保留成功结果；
        换场时把旧未上报场放入队列，再创建 status=0 的新场。
        """
        scheduled_time = u"%s" % scheduled_time
        window_end = u"%s" % window_end
        with self._lock:
            same_session = (
                bool(window_end)
                and self.data.get(u"window_end") == window_end
                and not self.data.get(u"reported")
            )
            if same_session:
                self.data[u"card_no"] = u"%s" % (
                    card_no or self.data.get(u"card_no", u"")
                )
                self.data[u"scheduled_time"] = scheduled_time
                self.data[u"updated"] = now_text()
                self._save()
                return

            # 换场一律先保存当前场；即使随后恢复队列中的旧场，也不会
            # 把刚被替换的另一场弄丢。
            self._queue_current()
            queue = self.data.setdefault(u"pending_reports", [])
            restored = None
            remaining = []
            for record in queue:
                if window_end and record.get(u"window_end") == window_end:
                    restored = record
                else:
                    remaining.append(record)
            if restored is not None:
                self.data[u"pending_reports"] = remaining
                restored[u"card_no"] = u"%s" % (
                    card_no or restored.get(u"card_no", u"")
                )
                restored[u"scheduled_time"] = scheduled_time
                restored[u"updated"] = now_text()
                self._set_current(restored)
                self._save()
                return

            self._set_current({
                u"card_no": u"%s" % card_no,
                u"scheduled_time": scheduled_time,
                u"window_end": window_end,
                u"status": 0,
                u"updated": now_text(),
                u"reported": 0,
                u"charged": 0,
            })
            self._save()

    def mark_success(self):
        """订单页出现：当前场 status=1，只记本地，不立即上传。"""
        with self._lock:
            self.data[u"status"] = 1
            self.data[u"updated"] = now_text()
            self.data[u"reported"] = 0
            self._save()

    def clear(self, window_end=None):
        """清除指定已上报场；无参数时保留旧行为，只清当前场。"""
        with self._lock:
            if window_end and self.data.get(u"window_end") != window_end:
                self.data[u"pending_reports"] = [
                    record for record in self.data.get(u"pending_reports", [])
                    if record.get(u"window_end") != window_end
                ]
            else:
                self.data[u"scheduled_time"] = u""
                self.data[u"window_end"] = u""
                self.data[u"status"] = 0
                self.data[u"reported"] = 1
                self.data[u"charged"] = 1
                self.data[u"updated"] = now_text()
            self._save()

    def mark_charged(self, window_end=None):
        """在清除场次前持久化扣次状态，避免进程中断后重复扣次。"""
        with self._lock:
            if not window_end or self.data.get(u"window_end") == window_end:
                self.data[u"charged"] = 1
                self.data[u"updated"] = now_text()
            else:
                for record in self.data.get(u"pending_reports", []):
                    if record.get(u"window_end") == window_end:
                        record[u"charged"] = 1
                        record[u"updated"] = now_text()
                        break
            self._save()

    def is_charged(self, record=None):
        """指定记录或当前场是否已经扣过次。"""
        with self._lock:
            source = record if record is not None else self.data
            return bool(source.get(u"charged"))

    def window_end(self):
        """当前场结束时刻文本；历史场通过 next_pending 读取。"""
        with self._lock:
            return u"%s" % (self.data.get(u"window_end") or u"")

    def next_pending(self, now=None, due_only=False):
        """按先后场次返回一条待报快照；due_only=True 时未到期不上传。"""
        with self._lock:
            records = [
                dict(record) for record in self.data.get(u"pending_reports", [])
                if self._has_session(record)
            ]
            current = self._session_record(self.data)
            if self._has_session(current):
                records.append(current)
            for record in records:
                if due_only and not session_due(record.get(u"window_end"), now):
                    continue
                return record
            return None

    def pending_window_ends(self):
        """所有未上报场的完整结束时刻，按上报顺序排列。"""
        with self._lock:
            ends = [
                u"%s" % record.get(u"window_end", u"")
                for record in self.data.get(u"pending_reports", [])
                if self._has_session(record)
            ]
            current = self._session_record(self.data)
            if self._has_session(current):
                ends.append(u"%s" % current.get(u"window_end", u""))
            return ends

    def set_pending_charge(self, card_no):
        """每次扣次失败都累计一场，避免一天两场失败时少补一次。"""
        with self._lock:
            if self.data.get(u"pending_charge") \
                    and not self.data.get(u"pending_charge_count"):
                self.data[u"pending_charge_count"] = 1
            self.data[u"pending_charge"] = u"%s" % (
                card_no or self.data.get(u"pending_charge", u"")
            )
            self.data[u"pending_charge_count"] = int(
                self.data.get(u"pending_charge_count", 0) or 0
            ) + 1
            self._save()

    def pending_charge(self):
        """待补扣卡密；次数由 pending_charge_count 单独记录。"""
        with self._lock:
            return u"%s" % (self.data.get(u"pending_charge") or u"")

    def pending_charge_count(self):
        """尚未补扣的场次数。"""
        with self._lock:
            return int(self.data.get(u"pending_charge_count", 0) or 0)

    def clear_pending_charge(self):
        """完成一场补扣；还有另一场时保留标记继续补。"""
        with self._lock:
            count = max(0, self.pending_charge_count() - 1)
            self.data[u"pending_charge_count"] = count
            if count == 0:
                self.data[u"pending_charge"] = u""
            self._save()

    def has_pending(self):
        """当前场或历史队列中是否仍有未上报结果。"""
        with self._lock:
            if self._has_session(self.data):
                return True
            return any(
                self._has_session(record)
                for record in self.data.get(u"pending_reports", [])
            )

    def snapshot(self):
        """当前完整存储快照；队列内记录也复制，调用方不能改脏原件。"""
        with self._lock:
            result = dict(self.data)
            result[u"pending_reports"] = [
                dict(record) for record in self.data.get(u"pending_reports", [])
            ]
            return result

    def build_payload(self, device_code, card_no, now=None, record=None):
        """机器码;卡密;状态码;上报日期时间;定时时间。"""
        with self._lock:
            rec = record if record is not None else self._session_record(self.data)
            return PAYLOAD_FORMAT % (
                device_code,
                card_no,
                rec.get(u"status", 0),
                now_text(now) if now is not None else now_text(),
                rec.get(u"scheduled_time", u""),
            )
