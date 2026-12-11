# -*- coding: utf-8 -*-
"""单线程节点采样器：只读取并发布不可变识别快照，绝不执行点击。"""

import threading
import time

from screen_recognition import ScreenRecognizer, ScreenSnapshot, freeze_nodes


class ScreenSampler(object):
    """后台串行 dump 节点；业务线程通过 ``latest`` 无锁等待地读取快照。"""

    def __init__(self, bridge, recognizer=None, interval=0.02, logger=None,
                 clock=None):
        """初始化采样器；``interval`` 是两次 dump 之间的目标节拍。"""
        self.bridge = bridge
        self.recognizer = recognizer or ScreenRecognizer()
        self.interval = max(0.0, float(interval))
        self.logger = logger
        self.clock = clock or time.monotonic
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._latest = None
        self._slow_log_at = 0.0

    @property
    def is_alive(self):
        """采样线程是否仍在运行。"""
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self):
        """幂等启动唯一采样线程；已运行时直接返回。"""
        with self._lock:
            if self.is_alive:
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run,
                name=u"ScreenNodeSampler",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self, timeout=1.0):
        """停止当前实例；不会触碰其他实例或新线程。"""
        thread = self._thread
        if thread is None:
            return True
        self._stop.set()
        if thread is not threading.current_thread():
            thread.join(timeout)
        return not thread.is_alive()

    def latest(self, max_age=0.25):
        """返回最新不可变快照；缺失或超过 ``max_age`` 秒时返回 None。"""
        with self._lock:
            snapshot = self._latest
        if snapshot is None:
            return None
        if max_age is not None \
                and self.clock() - snapshot.sampled_at > float(max_age):
            return None
        return snapshot

    def _log_slow(self, duration, node_count, sequence):
        """按 5 秒节流记录 dump 耗时，避免全树序列化开销被隐藏。"""
        if self.logger is None or duration < 0.3:
            return
        now = self.clock()
        if now - self._slow_log_at < 5.0:
            return
        self._slow_log_at = now
        try:
            self.logger.log(
                u"节点快照采样耗时 %.0f ms（%d 个节点，序号 %d），偏慢"
                % (duration * 1000.0, node_count, sequence)
            )
        except Exception:
            pass

    def _run(self):
        """串行执行 dump→冻结→纯识别→原子发布。"""
        sequence = 0
        while not self._stop.is_set():
            started = self.clock()
            node_count = 0
            try:
                raw_nodes = self.bridge.dump_nodes()
                node_count = len(raw_nodes or ())
                nodes = freeze_nodes(raw_nodes)
                recognition = self.recognizer.recognize(nodes)
                sampled_at = self.clock()
                sequence += 1
                snapshot = ScreenSnapshot(
                    sequence=sequence,
                    started_at=started,
                    sampled_at=sampled_at,
                    duration=max(0.0, sampled_at - started),
                    recognition=recognition,
                )
                with self._lock:
                    self._latest = snapshot
                self._log_slow(sampled_at - started, node_count, sequence)
            except Exception as exc:
                # 采样失败不覆盖上一份好快照；过期策略会促使主流程回退。
                if self.logger is not None:
                    try:
                        self.logger.log(u"节点快照采样失败：%s" % exc)
                    except Exception:
                        pass
            elapsed = max(0.0, self.clock() - started)
            self._stop.wait(max(0.0, self.interval - elapsed))
