# -*- coding: utf-8 -*-
"""
i茅台助手 - 主入口（Buildozer 要求入口文件名必须为 main.py）

功能：
1. 启动展示本机设备 ID，提示复制设备ID联系管理员获取卡密；
2. 输入卡密后点「卡密登录」，POST /api/card/login 授权：
   成功才解锁定时按钮与到点自启动，并调用 /api/card/info 显示
   剩余次数/到期时间；同时补报上一场未上报的抢购记录；
3. 点「设置定时」前再次 POST /api/card/login 校验卡密有效，
   通过才启动抢购流程；
4. 每日上午／晚上两场分别记录结果，在各自结束时刻（10:00／21:00）
   通过 rush-record 上报；成功场 decrease 扣一次，失败或逾期场保留补报；
5. 抢购流程（i购→经典→飞天→详情按钮）见 flow_core.py。
"""

import threading
import time
from datetime import datetime, timedelta

from kivy.app import App
from kivy.clock import Clock

from config import APP_TITLE, TICK_INTERVAL
from font_setup import register_cjk_font
from a11y_bridge import A11yBridge
from android_launcher import launch_moutai
from risk_guard import RiskGuardian
from flip_probe import FlipProbe
from flow_core import (
    FlowCore,
    RAPID_BUY,
    READ_DETAIL,
    SELECT_YEAR,
    SELECT_QTY,
    REFRESH_YEAR,
    WAIT_DETAIL,
    WAIT_TIME,
    WAIT_VERIFY,
)
from scheduler import (
    parse_target_time, format_time_ms, format_datetime_ms,
    format_remaining_ms, next_slot, next_two_minute_mark, session_end_text,
)
import time_sync
from app_logger import AppLogger
from app_ui import MainScreen
from status_reporter import StatusStore
from card_store import CardStore
import card_client
from slot_monitor import SlotMonitor
from device_profile import ProfileStore, build_fingerprint
from calibration import DeviceCalibrator
import keep_alive


class FlowWorker(threading.Thread):
    """
    流程工作线程。

    切换到 i茅台后我们的 Activity 进入后台，Kivy/SDL 主循环
    （Clock）被系统暂停；普通 Python 线程不受前后台影响，因此由本
    线程以固定间隔推进状态机。
    """

    def __init__(self, flow, logger=None, recal_fn=None):
        """初始化 FlowWorker 实例。"""
        super(FlowWorker, self).__init__(daemon=True)
        self.flow = flow
        self.logger = logger
        self.recal_fn = recal_fn
        self.stop_event = threading.Event()
        self._slow_log_at = 0.0

    def stop(self):
        """请求停止线程/服务。"""
        self.stop_event.set()

    def run(self):
        """线程/流程主循环。"""
        last = time.monotonic()
        while not self.stop_event.is_set() and not self.flow.is_done:
            current = time.monotonic()
            dt = current - last
            last = current
            # 用服务器时间（手机时间 + 校准偏移）推进状态机，
            # 整点判定与手机钟差无关
            now_dt = self.flow.server_now()
            # 主循环停顿检测：后台被 ROM 冻结时线程会停摆，
            # 日志里出现几十秒空档（“到达拉起时刻”晚几十秒）。
            if dt >= 1.0 and self.logger is not None:
                self.logger.log(
                    u"检测到流程停顿 %.1f 秒（state=%s），"
                    u"可能是后台被系统冻结" % (dt, self.flow.state)
                )
            # 跳时最多按 3 秒处理：冻结 60 秒后，不能把这 60 秒
            # 一次性喂给各计时器（会把连点等待/宽限/停滞计数一次吃光）。
            if dt > 3.0:
                dt = 3.0
            try:
                started = time.monotonic()
                self.flow.update(dt, now_dt)
                cost = time.monotonic() - started
                # 单拍识别耗时：正常应在几十毫秒；超过 0.3 秒说明
                # 这拍的全树扫描/截图偏慢（节流 5 秒记一条）
                if cost >= 0.3 and self.logger is not None \
                        and time.monotonic() - self._slow_log_at >= 5.0:
                    self._slow_log_at = time.monotonic()
                    self.logger.log(
                        u"单拍识别耗时 %.0f ms（state=%s），偏慢"
                        % (cost * 1000.0, self.flow.state)
                    )
            except Exception as exc:
                if self.logger is not None:
                    self.logger.log(u"流程推进异常: %s" % exc)
                else:
                    print(u"流程推进异常: %s" % exc)

            # 节点持续对不上：停掉本线程，直接在工作线程交主程序重新
            # 校准再武装（不依赖 Clock，后台 Clock 暂停也能执行）
            if self.flow.needs_recalibration \
                    and callable(self.recal_fn):
                self.stop_event.set()
                self.recal_fn()
                return

            # 主动释放本线程上附着的 JNI 环境
            try:
                from jnius import detach
                detach()
            except Exception:
                pass

            # 节拍：
            # - RAPID 连点：0.01s（等待期间不扫描，到点才点一次）；
            # - 选年份/改数量/详情页/等人工验证：0.02s；
            # - READ 识别按钮：0.05s，保证整点重进后第一时间点中；
            # - WAIT 未到点：0.2s（到点前不做任何扫描，避免 50 Hz 空转）；
            # - 其余状态（导航/侦察）：0.2s 动态轮询。
            if self.flow.state == RAPID_BUY:
                self.stop_event.wait(0.01)
            elif self.flow.state == WAIT_TIME:
                target = self.flow.session_target
                if target is not None and now_dt < \
                        target - timedelta(seconds=1):
                    self.stop_event.wait(0.2)
                else:
                    self.stop_event.wait(0.02)
            elif self.flow.state in (
                SELECT_YEAR, SELECT_QTY, REFRESH_YEAR,
                WAIT_VERIFY, WAIT_DETAIL,
            ):
                self.stop_event.wait(0.02)
            elif self.flow.state == READ_DETAIL:
                self.stop_event.wait(0.05)
            else:
                self.stop_event.wait(TICK_INTERVAL)

        # 流程真正结束（成功/售罄/异常）时停掉前台服务；
        # 重校/取消路径由各自逻辑处理（重校会重新武装并再次启动）。
        if self.flow.is_done:
            keep_alive.stop(self.logger)


class CalibrationWorker(threading.Thread):
    """
    自动校准工作线程：跑导航链采集节点 bounds 与截图，
    结束后在本工作线程直接回调 on_done；回调内的 UI 操作自行通过
    Clock 切回主线程，保证后台 Clock 暂停时校准武装不被挂起。
    """

    def __init__(self, calibrator, on_done):
        """初始化 CalibrationWorker 实例。"""
        super(CalibrationWorker, self).__init__(daemon=True)
        self.calibrator = calibrator
        self.on_done = on_done

    def run(self):
        """线程/流程主循环。"""
        try:
            ok, result = self.calibrator.run()
        except Exception as exc:
            ok, result = False, str(exc)
        try:
            from jnius import detach
            detach()
        except Exception:
            pass
        self.on_done(ok, result)


class IMtAssistantApp(App):
    """Kivy 应用主类"""

    def build(self):
        """构建界面与各功能模块。"""
        self.title = APP_TITLE

        # 功能模块
        self.app_logger = AppLogger()
        self.bridge = A11yBridge()
        self.flow = FlowCore(self.bridge, self.app_logger)
        self.flow_worker = None
        self.status_store = StatusStore()
        self.profile_store = ProfileStore(logger=self.app_logger)
        self.calibration_worker = None
        self.calibration_stop = None
        # 风控自愈守护线程（两场窗口内自检 i茅台 是否被杀）
        self.risk_guardian = None
        # 按钮翻转探针（App 内诊断，不扣次、不走卡密）
        self.probe = None
        self._pending_after_fn = None
        self.card_store = CardStore()
        self.card_unlocked = False

        # 服务器时间校准：启动后后台取一次偏移，武装时也会刷新
        self._time_offset = 0.0
        self._time_offset_at = 0.0
        Clock.schedule_once(self._schedule_time_sync, 1.0)

        # 界面
        self.screen = MainScreen()
        self.screen.login_btn.bind(on_press=self._on_login_pressed)
        self.screen.schedule_btn.bind(on_press=self._on_schedule_pressed)
        self.screen.set_time_btn.bind(on_press=self._on_set_time_pressed)
        self.screen.probe_btn.bind(on_press=self._on_probe_pressed)

        # 回填上次登录成功的卡密，大退重启后无需重新输入
        saved_card = self.card_store.get()
        if saved_card:
            self.screen.card_input.text = saved_card
            self.screen.set_status(
                u"已填入上次使用的卡密，请点击卡密登录"
            )

        # 界面刷新循环（只更新界面；流程推进在工作线程）
        Clock.schedule_interval(self._tick, TICK_INTERVAL)

        # 大退后无障碍服务可能被系统连带杀掉：启动 2 秒后检查一次并提示
        self._a11y_check_at = 0.0
        self._a11y_alerted = False
        Clock.schedule_once(self._check_a11y_startup, 2.0)

        # 多场次自启动监控（卡密登录前 enabled=False，空转不动作）
        self.slot_monitor = SlotMonitor(
            is_running_fn=self._is_flow_running,
            autostart_fn=self._auto_arm,
            logger=self.app_logger,
            now_fn=self._server_now,
        )
        self.slot_monitor.start()

        # 场次结束统一上报线程：上午 10:00 / 晚上 21:00 各上报一次
        threading.Thread(target=self._report_loop, daemon=True).start()

        return self.screen

    # ---------------- 通用 ----------------
    def _ui(self, fn):
        """把 UI 操作切回 Kivy 主线程执行"""
        Clock.schedule_once(lambda _dt: fn())

    # ---------------- 服务器时间校准 ----------------
    def _schedule_time_sync(self, dt):
        """启动后台线程校准服务器时间。"""
        threading.Thread(
            target=self._refresh_time_offset, daemon=True
        ).start()

    def _refresh_time_offset(self):
        """取服务器时间偏移并记录毫秒、RTT 与估计误差。"""
        details = time_sync.fetch_offset_details()
        if details is None:
            self.app_logger.log(
                u"时间校准失败（NTP/HTTP-Date 均不可用），按手机时间运行"
            )
            return False
        offset = details[u"offset"]
        source = details[u"source"]
        self._time_offset = offset
        self._time_offset_at = time.monotonic()
        # 启动校准与运行中重校准都立即同步到状态机，避免只更新主程序副本。
        self.flow.time_offset = offset
        server_text = format_datetime_ms(datetime.fromtimestamp(
            details[u"server_epoch"]
        ))
        self.app_logger.log(
            u"时间校准：%s，服务器 %s，偏移 %+.3f 秒，"
            u"RTT %.1f ms，估计误差 ±%.1f ms，样本 %d（%s）"
            % (
                source, server_text, offset,
                details[u"rtt"] * 1000.0,
                details[u"estimated_error"] * 1000.0,
                details.get(u"samples_used", 1),
                u"毫秒级" if details.get(u"precision") == u"millisecond"
                else u"HTTP Date 秒级降级",
            )
        )
        return True

    def _resync_time(self):
        """
        状态机「读到投放时间」时回调：重新取一次偏移，返回秒数或 None。

        必须把结果写回 flow.time_offset——状态机的整点判定只认自己那份
        偏移，不同步的话这次校准等于白做。
        """
        if not self._refresh_time_offset():
            return None
        self.flow.time_offset = self._time_offset
        return self._time_offset

    def _server_now(self):
        """服务器当前时间（手机时间 + 校准偏移）。"""
        return datetime.now() + timedelta(seconds=self._time_offset)

    def _check_a11y_startup(self, dt):
        """
        启动后检查无障碍服务是否连接。
        大退（划掉任务）在华为 EMUI 上会把无障碍服务一起杀掉且不自动
        恢复——界面能开但流程一到点就报"无障碍服务未开启"。这里提前
        提示，让用户在设时间之前就把服务重新开好。
        """
        if self.bridge.is_connected():
            return
        self.app_logger.log(
            u"无障碍服务未连接（可能被大退/系统杀掉，不会自动恢复）"
        )
        self.screen.set_status(
            u"⚠ 无障碍服务未连接：设置→无障碍→已下载的应用→"
            u"i茅台启动器→重新开启；并到 设置→应用→应用启动管理→"
            u"本应用→手动管理→允许 自启动/关联启动/后台活动，"
            u"防止大退后再被杀"
        )

    def _card_and_device(self):
        """读取界面上的卡密与设备 ID。"""
        return self.screen.get_card_key(), self.screen.get_device_code()

    def _is_flow_running(self):
        """流程是否在跑（未结束）。"""
        return (
            self.flow_worker is not None
            and not self.flow.is_done
        )

    # ---------------- 自动校准触发 ----------------
    def _ensure_profile(self, after_fn):
        """
        武装前检查本地档案：匹配则直接加载；缺失或 i茅台版本变化
        则自动校准（不抢购），成功后再执行 after_fn 武装流程。
        """
        try:
            fingerprint, _m, _pkg = build_fingerprint()
        except Exception:
            fingerprint = {}
        profile = self.profile_store.find_matching(fingerprint)
        if profile is not None:
            self.flow.profile = profile
            self.app_logger.log(u"已加载匹配设备档案，跳过校准")
            after_fn()
            return

        self._ui(lambda: self.screen.set_status(
            u"首次运行：正在校准设备（会拉起 i茅台，请勿操作，约 1 分钟）…"))
        self._ui(lambda: setattr(
            self.screen.schedule_btn, u"disabled", True))
        # 正在校准时不重复启动第二个校准线程（否则两条导航链互相抢屏）。
        # L4：把新的武装请求暂存，校准成功后用"最新请求"武装，
        # 场次自启动撞上首次校准时不会丢场次。
        if self.calibration_worker is not None \
                and self.calibration_worker.is_alive():
            self._pending_after_fn = after_fn
            self.app_logger.log(
                u"设备校准进行中，暂存最新武装请求，完成后自动武装"
            )
            return
        stop_event = threading.Event()
        self.calibration_stop = stop_event
        calibrator = DeviceCalibrator(
            self.bridge, self.profile_store, self.app_logger,
            stop_event=stop_event,
        )

        def on_done(ok, result):
            # 本回调在 CalibrationWorker 工作线程执行
            """校准结束回调（在工作线程执行）。"""
            if stop_event.is_set():
                self.app_logger.log(u"校准已取消，忽略本次结果")
                self._pending_after_fn = None
                return
            if ok:
                self.flow.profile = result
                self._ui(lambda: self.screen.set_status(
                    u"设备校准完成，继续武装"))
                self.app_logger.log(u"校准成功，继续武装流程")
                # 校准期间若又收到武装请求（如场次自启动），用最新的
                latest = self._pending_after_fn or after_fn
                self._pending_after_fn = None
                latest()
                return

            def fail_ui():
                """校准失败时恢复界面。"""
                self.screen.set_login_button_busy(False)
                self.screen.schedule_btn.disabled = False
                self.screen.set_status(u"设备校准失败：%s" % result)

            # 校准失败：清掉暂存的武装请求，避免旧请求残留到下次校准成功
            self._pending_after_fn = None
            self._ui(fail_ui)
            self.app_logger.log(u"设备校准失败：%s" % result)

        self.calibration_worker = CalibrationWorker(calibrator, on_done)
        self.calibration_worker.start()

    # ---------------- 卡密登录 ----------------
    def _on_login_pressed(self, instance):
        """卡密授权登录：只登录、解锁并查询信息，不触发抢购上报。"""
        card, device = self._card_and_device()
        if not card:
            self.screen.set_status(u"请先填写卡密")
            return
        if not device:
            self.screen.set_status(u"设备 ID 为空，请检查本机设备ID")
            return

        self.screen.set_login_button_busy(True)
        self.screen.set_status(u"正在进行卡密授权登录…")

        def work():
            """后台任务（网络请求/校准/查询）。"""
            ok, msg, _data = card_client.card_login(
                card, device, self.app_logger
            )
            if not ok:
                self.app_logger.log(u"卡密登录失败：%s" % msg)

                def fail():
                    """失败回调（切回 UI 线程）。"""
                    self.screen.set_login_button_busy(False)
                    self.card_unlocked = False
                    self.screen.set_unlocked(False)
                    self.slot_monitor.set_enabled(False)
                    self.screen.set_card_info(u"未授权")
                    self.screen.set_status(u"卡密登录失败：%s" % msg)
                self._ui(fail)
                return

            self.app_logger.log(u"卡密登录成功，功能已解锁")
            # 登录只查询卡密信息；抢购上报由独立场次线程负责。
            info_ok, info_msg, info = card_client.card_info(
                card, device, self.app_logger
            )

            def done():
                """成功回调（切回 UI 线程）。"""
                self.card_unlocked = True
                # 登录成功后持久化卡密，重启自动回填
                self.card_store.save(card)
                self.screen.set_login_button_busy(False)
                self.screen.set_unlocked(True)
                self.slot_monitor.set_enabled(True)
                if info_ok:
                    used = info.get(u"used_times", u"")
                    expire = info.get(u"expire_at", u"")
                    used_text = u"不限次" if str(used) == "-1" \
                        else u"剩余 %s 次" % used
                    self.screen.set_card_info(
                        u"%s，到期：%s" % (used_text, expire)
                    )
                else:
                    self.screen.set_card_info(
                        u"已授权（信息查询失败：%s）" % info_msg
                    )
                self.screen.set_status(u"卡密授权成功，可设定定时时间")
            self._ui(done)

        threading.Thread(target=work, daemon=True).start()

    # ---------------- 状态上报 / 扣次（独立于卡密登录）----------------
    def _flush_due_reports(self, trigger):
        """按场次先后上传所有已到期记录；失败则保留下次继续补报。"""
        sent = 0
        while True:
            record = self.status_store.next_pending(
                self._server_now(), due_only=True
            )
            if record is None:
                break
            if not self._flush_report(trigger, record=record):
                break
            sent += 1
        return sent

    def _flush_report(self, trigger, record=None):
        """
        上传一条独立场次记录——整个 App 唯一的 rush-record 出口。

        record 必须来自待报队列快照；成功后只清这条完整 window_end，
        不会误清另一场。返回 True 表示网络上报成功。
        """
        if record is None:
            record = self.status_store.next_pending(
                self._server_now(), due_only=True
            )
        if record is None:
            return False
        snap = dict(record)
        window_end = u"%s" % (snap.get(u"window_end") or u"")
        card = u"%s" % (snap.get(u"card_no") or self.screen.get_card_key())
        device = self.screen.get_device_code()
        payload = self.status_store.build_payload(
            device, card, record=snap
        )
        status = int(snap.get(u"status", 0) or 0)
        self.app_logger.log(
            u"%s：上报场次（结束 %s）status=%d → %s"
            % (trigger, window_end or u"未记录", status, payload)
        )
        ok, msg, _d = card_client.rush_record(
            card, payload, status, self.app_logger
        )
        if not ok:
            self.app_logger.log(
                u"上报失败，保留本地待下次补报：%s" % msg
            )
            return False
        # 每个成功场次独立扣一次；已经扣过的补报不重复扣。
        if status == 1 and not self.status_store.is_charged(record=snap):
            ok2, m2, _d2 = card_client.card_decrease(
                card, device, self.app_logger
            )
            if ok2:
                self.status_store.mark_charged(window_end)
                self.app_logger.log(u"卡密已扣减一次")
            else:
                self.app_logger.log(
                    u"上报成功但扣次失败（%s），记下待补扣" % m2
                )
                self.status_store.set_pending_charge(card)
        self.status_store.clear(window_end)
        self.app_logger.log(
            u"场次（结束 %s）已上报，本地对应待报已清空"
            % (window_end or u"未记录")
        )
        return True

    def _retry_pending_charge(self):
        """上报成功但扣次失败时，下次补一次扣次（不重复上报）。"""
        card = self.status_store.pending_charge()
        if not card:
            return
        device = self.screen.get_device_code()
        ok, msg, _d = card_client.card_decrease(card, device, self.app_logger)
        if ok:
            self.status_store.clear_pending_charge()
            self.app_logger.log(u"补扣次数成功")
        else:
            self.app_logger.log(u"补扣次数仍失败：%s" % msg)

    def _on_popup_success(self):
        """
        识别到订单/支付页（抢购成功）：**只记本地 status=1，不发网络**。

        v1.8.5 起改成「场次结束统一上报」：上午场 10:00、晚上场 21:00
        由 _report_loop 触发一次 _flush_report，避免一场里反复上传。
        """
        self.status_store.mark_success(self.flow.purchase_quantity)
        card, device = self._card_and_device()
        payload = self.status_store.build_payload(device, card)
        self.app_logger.log(u"订单/支付页出现，抢购成功：%s" % payload)
        self.app_logger.log(
            u"已记下结果，等本场结束（%s）统一上报"
            % (self.status_store.window_end() or u"10:00 / 21:00")
        )

    def _report_loop(self):
        """
        场次结束统一上报线程。

        不用 Clock：切到 i茅台 后 Kivy 主循环会被系统暂停，普通线程不受影响。
        每 5 秒按完整日期＋结束时刻检查，逾期场按先后顺序补报，未到期不上传。
        """
        while True:
            try:
                if self.status_store.has_pending():
                    self._flush_due_reports(u"场次结束")
                self._retry_pending_charge()
            except Exception as exc:
                self.app_logger.log(u"上报线程异常：%s" % exc)
            time.sleep(5.0)

    # ---------------- 定时武装（先校验卡密）----------------
    def _arm_flow(self, target, scheduled_text, immediate_launch=False):
        """
        统一武装核心（可在普通线程安全调用，手动/自启动共用）：
        - 手动定时（immediate_launch=False）：reset(target) 后在后台静默
          等待，不拉起 i茅台；状态机在开售前提前量（config 15 秒）
          才经 on_launch_app 自行拉起，导航到详情读开售时间，未来则
          WAIT 到整点，到点节点确认进入抢购；
        - 自启动（immediate_launch=True）：slot_monitor 已提前触发，
          launch_target=now，立即拉起并导航，后续同样 WAIT 到整点。
        界面更新单独走 Clock，延迟或冻结不影响工作线程武装与抢购。
        """
        card = self.screen.get_card_key()
        self.flow.year_target = self.screen.get_year_text()
        # 校准偏移超过 30 分钟没刷新就现场取一次（工作线程，不卡 UI）
        if time.monotonic() - self._time_offset_at > 1800.0:
            self._refresh_time_offset()
        if immediate_launch:
            self.flow.reset(
                target, launch_target=self._server_now(),
                time_offset=self._time_offset,
            )
        else:
            # launch_target 自动 = target - MANUAL_LAUNCH_LEAD_SECONDS
            self.flow.reset(target, time_offset=self._time_offset)
        self.status_store.mark_start(
            scheduled_text, card, session_end_text(target)
        )
        self.flow.on_popup_success = self._on_popup_success
        # 注入时间重校准：状态机每次读到「xx:xx投放 / 补货中~xx:xx投放」，
        # 会在等待期再打一次 UDP 确认本机时间（离整点太近时自己会跳过）。
        self.flow.on_resync_time = self._resync_time
        # 注入拉起回调：状态机在 IDLE/WAIT 需要时自行拉起，
        # 已在前台时 launch 幂等无副作用
        self.flow.on_launch_app = lambda: launch_moutai(self.app_logger)
        self.app_logger.log(u"设备标识：%s" % self.screen.get_device_code())
        self.app_logger.log(u"选择年份：%s" % self.flow.year_target)

        self.flow_worker = FlowWorker(
            self.flow, self.app_logger,
            recal_fn=self._on_runtime_recal_requested,
        )
        self.flow_worker.start()
        # 前台保活：切到 i茅台 后本进程仍在后台运行，防止被 ROM 冻结
        keep_alive.start(self.app_logger)

        # 风控自愈守护：09:00–10:00 / 20:00–21:00 内自检 i茅台 是否被杀，
        # 被杀就冷却重拉并强制回到 NAV 重新导航（旧实例先停掉，避免叠加）
        if self.risk_guardian is not None:
            self.risk_guardian.stop()
            self.risk_guardian = None
        self.risk_guardian = RiskGuardian(
            self.bridge, self.flow, self.app_logger,
            lambda: launch_moutai(self.app_logger),
        )
        self.risk_guardian.start()

        self._ui(lambda: self.screen.set_schedule_button_armed(True))
        if immediate_launch:
            self._ui(lambda: self.screen.set_status(
                u"已自启动武装，导航到详情，到点抢购"))
        else:
            self._ui(lambda: self.screen.set_status(
                u"已武装，后台等待，到点自行拉起抢购"))

    def _arm_schedule(self, target):
        """手动定时武装（卡密校验通过后，工作线程调用）"""
        self._arm_flow(target, format_time_ms(target))

    def _on_set_time_pressed(self, instance):
        """
        自动设置时间：取当前时间（毫秒级），计算下一个两分钟整点填入，
        不再手动填写时间。例：14:04:05 → 14:06:00。
        """
        target = next_two_minute_mark(self._server_now())
        text = format_time_ms(target)
        self.screen.set_time_text(text)
        self.screen.set_status(
            u"已自动设置时间 %s（下一个两分钟整点），"
            u"点「设置定时」开始" % text
        )
        self.app_logger.log(u"自动设置时间：%s" % text)

    # ---------------- 按钮翻转探针（App 内诊断） ----------------
    def _on_probe_pressed(self, instance):
        """
        诊断：测量「停在详情页不动，整点到了按钮会不会自己翻转」。

        不校验卡密、不扣次——它不下单，只是把 App 导航到详情页后
        持续取按钮颜色，结果写到日志目录的 flip_probe_*.txt / .csv。

        再按一次可停止。
        """
        if self.probe is not None and self.probe.is_alive():
            self.probe.stop()
            self.probe = None
            self._ui(lambda: self.screen.set_probe_running(False))
            self.screen.set_status(u"诊断已停止")
            self.app_logger.log(u"按钮翻转诊断已手动停止")
            return

        if not self.bridge.is_connected():
            self.screen.set_status(
                u"请先开启无障碍服务，再运行按钮翻转诊断"
            )
            return

        # 目标时刻：优先用界面上已设的定时时间，没设就用下一个场次
        try:
            target = parse_target_time(
                self.screen.get_time_text(), self._server_now()
            )
        except ValueError:
            target = next_slot(self._server_now())
        # 校准一次时间，避免拿手机钟去对齐整点
        if self._refresh_time_offset():
            target = target + timedelta(seconds=0)

        profile = None
        try:
            fingerprint, _metrics, _pkg = build_fingerprint()
            profile = self.profile_store.find_matching(fingerprint)
        except Exception:
            profile = None

        self.probe = FlipProbe(
            self.bridge, self.app_logger, target, profile=profile,
            now_fn=self._server_now,
        )
        self.probe.start()
        self.screen.set_probe_running(True)
        self.screen.set_status(
            u"诊断进行中：%s 前 20 秒开始取样，结果写入日志目录"
            % format_time_ms(target)
        )
        self.app_logger.log(
            u"按钮翻转诊断启动，目标 %s" % format_time_ms(target)
        )

    def _on_schedule_pressed(self, instance):
        """设置定时 / 取消定时 按钮回调"""
        if self.flow_worker is not None and not self.flow.is_done:
            self._disarm(u"已取消定时")
            # 手动取消：清空待报，避免把未开始的一场记为失败
            self.status_store.clear()
            return

        if not self.card_unlocked:
            self.screen.set_status(u"请先完成卡密登录")
            return

        card, device = self._card_and_device()
        if not card:
            self.screen.set_status(u"请先填写卡密并登录")
            return

        try:
            # 用服务器时间判断"今天还是明天"，手机钟差不再影响定时
            target = parse_target_time(
                self.screen.get_time_text(), self._server_now()
            )
        except ValueError as exc:
            self.screen.set_status(str(exc))
            return

        self.screen.set_status(u"正在校验卡密有效性…")
        self.screen.schedule_btn.disabled = True

        def work():
            """后台任务（网络请求/校准/查询）。"""
            ok, msg, _data = card_client.card_login(
                card, device, self.app_logger
            )
            if not ok:
                self.app_logger.log(u"定时前卡密校验失败：%s" % msg)

                def fail():
                    """失败回调（切回 UI 线程）。"""
                    self.card_unlocked = False
                    self.screen.set_unlocked(False)
                    self.slot_monitor.set_enabled(False)
                    self.screen.set_status(u"卡密校验失败：%s" % msg)
                self._ui(fail)
                return
            self.app_logger.log(u"定时前卡密校验通过")
            # 直接在工作线程执行（不依赖 Clock，后台 Clock 暂停也能武装）
            self._ensure_profile(
                lambda: self._arm_schedule(target)
            )

        threading.Thread(target=work, daemon=True).start()

    def _auto_arm(self, target):
        """
        场次提前自启动武装（slot_monitor 线程调用，target 为场次整点）。
        先停旧流程，再在本线程直接校准建档/武装，统一走 _arm_flow
        （immediate_launch=True）：立即拉起 i茅台 + 当场导航，读到未来
        时间后 WAIT 到整点，上报记录的 scheduled_time 写场次整点。
        """
        if self.flow_worker is not None:
            self.flow_worker.stop()
            self.flow_worker = None
        self.flow.stop_screen_sampler()

        self._ensure_profile(
            lambda: self._arm_flow(
                target, format_time_ms(target),
                immediate_launch=True,
            )
        )

    def _on_runtime_recal_requested(self):
        """
        运行时节点对不上（停滞阈值触发）：停掉旧流程，重新走校准链
        生成新档案，再按原目标场次重新武装；原目标已过则立即开始。
        """
        if self.flow_worker is not None:
            self.flow_worker.stop()
            self.flow_worker = None
        self.flow.stop_screen_sampler()
        self._ui(lambda: self.screen.set_status(
            u"节点对不上，自动重新校准中…"))
        self.app_logger.log(u"运行时节点对不上，开始自动重新校准")
        if self.calibration_worker is not None \
                and self.calibration_worker.is_alive():
            self.app_logger.log(u"已有校准在进行中，忽略重复重校请求")
            return
        stop_event = threading.Event()
        self.calibration_stop = stop_event
        calibrator = DeviceCalibrator(
            self.bridge, self.profile_store, self.app_logger,
            stop_event=stop_event,
        )

        def on_done(ok, result):
            # 在 CalibrationWorker 工作线程执行
            """校准结束回调（在工作线程执行）。"""
            if stop_event.is_set():
                self.app_logger.log(u"重校已取消，忽略本次结果")
                return
            if not ok:
                self._ui(lambda: self.screen.set_status(
                    u"重新校准失败：%s" % result))
                self.app_logger.log(u"运行时重新校准失败：%s" % result)
                return
            self.flow.profile = result
            self.app_logger.log(u"运行时重新校准完成，重新武装")
            # 旧目标可能早已过去（例如 08:54 的流程在 09:09 才重校）；
            # 用"下一个场次"重新武装，避免用过期目标空转。
            target = self.flow.session_target or self.flow.first_target
            now = self._server_now()
            if target is None or target <= now:
                target = next_slot(now)
                self.app_logger.log(
                    u"原目标已过，改为下一场次 %s 重新武装"
                    % format_time_ms(target)
                )
            self._arm_schedule(target)

        self.calibration_worker = CalibrationWorker(calibrator, on_done)
        self.calibration_worker.start()

    def _disarm(self, status_text=None):
        """
        取消定时并恢复界面（幂等）。

        实机教训：开机后 flow 初始状态是 DONE，_tick 每 0.2 秒调用
        本函数，会 ①把正在进行的校准 stop_event 置位（校准被秒杀），
        ②每秒刷 5 条 keep_alive 停止日志。因此未武装时直接返回。
        """
        if self.flow_worker is None and self.calibration_stop is None:
            return
        if self.calibration_stop is not None:
            self.calibration_stop.set()
            self.calibration_stop = None
        if self.flow_worker is not None:
            self.flow_worker.stop()
            self.flow_worker = None
        self.flow.stop_screen_sampler()
        if self.risk_guardian is not None:
            self.risk_guardian.stop()
            self.risk_guardian = None
        self._pending_after_fn = None
        keep_alive.stop(self.app_logger)
        self.screen.set_schedule_button_armed(False)
        self.screen.set_countdown(u"倒计时：未设定")
        if status_text:
            self.screen.set_status(status_text)

    # ---------------- 界面刷新 ----------------
    def _tick(self, dt):
        """Kivy 定时刷新倒计时与状态。"""
        # 运行中每 5 秒检查一次无障碍连接：被系统中途杀掉时立刻提示，
        # 而不是等流程到点才报"无障碍服务未开启"。
        now_m = time.monotonic()
        if now_m - self._a11y_check_at >= 5.0:
            self._a11y_check_at = now_m
            connected = self.bridge.is_connected()
            if not connected and not self._a11y_alerted:
                self._a11y_alerted = True
                self.app_logger.log(
                    u"运行中检测到无障碍服务已断开（系统杀掉服务）"
                )
                self.screen.set_status(
                    u"⚠ 无障碍服务已断开：请到 设置→无障碍 重新开启后"
                    u"重新定时（大退/系统清理会杀掉服务）"
                )
            elif connected and self._a11y_alerted:
                self._a11y_alerted = False
                self.app_logger.log(u"无障碍服务已恢复连接")
        if self.flow.is_done:
            # 不再杀进程：保留进程与监控守护线程盯后续场次，
            # 退出由用户手动操作。
            self.screen.set_status(self.flow.status)
            # 校准进行中不 disarm（否则 stop_event 会把校准秒杀）；
            # 流程真正跑完（worker 存在且已结束）才复位一次。
            if self.calibration_worker is None \
                    and self.calibration_stop is None \
                    and self.flow_worker is not None:
                self._disarm(self.flow.status)
            return
        if self.flow_worker is None:
            return

        now_dt = self._server_now()
        target_dt = self.flow.display_target
        if target_dt is not None:
            remaining = (target_dt - now_dt).total_seconds()
            self.screen.set_countdown(
                u"倒计时：%s" % format_remaining_ms(remaining)
            )
        self.screen.set_status(self.flow.status)

    def on_resume(self):
        """从后台切回：Clock 恢复，立即刷新一次倒计时与状态，
        避免停留在后台期间的冻结值（如 10:58）。"""
        self._tick(0)

    def on_pause(self):
        # 允许后台驻留：返回 True，普通线程（FlowWorker/SlotMonitor）
        # 在后台继续等待与抢购
        """切到后台：不暂停业务线程。"""
        return True


def main():
    """应用入口。"""
    register_cjk_font()
    IMtAssistantApp().run()


if __name__ == "__main__":
    main()
# -*- coding: utf-8 -*-
"""
i茅台助手 - 主入口（Buildozer 要求入口文件名必须为 main.py）

功能：
1. 启动展示本机设备 ID，提示复制设备ID联系管理员获取卡密；
2. 输入卡密后点「卡密登录」，POST /api/card/login 授权：
   成功才解锁定时按钮与到点自启动，并调用 /api/card/info 显示
   剩余次数/到期时间；同时补报上一场未上报的抢购记录；
3. 点「设置定时」前再次 POST /api/card/login 校验卡密有效，
   通过才启动抢购流程；
4. 每日上午／晚上两场分别记录结果，在各自结束时刻（10:00／21:00）
   通过 rush-record 上报；成功场 decrease 扣一次，失败或逾期场保留补报；
5. 抢购流程（i购→经典→飞天→详情按钮）见 flow_core.py。
"""

import threading
import time
from datetime import datetime, timedelta

from kivy.app import App
from kivy.clock import Clock

from config import APP_TITLE, TICK_INTERVAL
from font_setup import register_cjk_font
from a11y_bridge import A11yBridge
from android_launcher import launch_moutai
from risk_guard import RiskGuardian
from flip_probe import FlipProbe
from flow_core import (
    FlowCore,
    RAPID_BUY,
    READ_DETAIL,
    SELECT_YEAR,
    SELECT_QTY,
    REFRESH_YEAR,
    WAIT_DETAIL,
    WAIT_TIME,
    WAIT_VERIFY,
)
from scheduler import (
    parse_target_time, format_time_ms, format_datetime_ms,
    format_remaining_ms, next_slot, next_two_minute_mark, session_end_text,
)
import time_sync
from app_logger import AppLogger
from app_ui import MainScreen
from status_reporter import StatusStore
from card_store import CardStore
import card_client
from slot_monitor import SlotMonitor
from device_profile import ProfileStore, build_fingerprint
from calibration import DeviceCalibrator
import keep_alive


class FlowWorker(threading.Thread):
    """
    流程工作线程。

    切换到 i茅台后我们的 Activity 进入后台，Kivy/SDL 主循环
    （Clock）被系统暂停；普通 Python 线程不受前后台影响，因此由本
    线程以固定间隔推进状态机。
    """

    def __init__(self, flow, logger=None, recal_fn=None):
        """初始化 FlowWorker 实例。"""
        super(FlowWorker, self).__init__(daemon=True)
        self.flow = flow
        self.logger = logger
        self.recal_fn = recal_fn
        self.stop_event = threading.Event()
        self._slow_log_at = 0.0

    def stop(self):
        """请求停止线程/服务。"""
        self.stop_event.set()

    def run(self):
        """线程/流程主循环。"""
        last = time.monotonic()
        while not self.stop_event.is_set() and not self.flow.is_done:
            current = time.monotonic()
            dt = current - last
            last = current
            # 用服务器时间（手机时间 + 校准偏移）推进状态机，
            # 整点判定与手机钟差无关
            now_dt = self.flow.server_now()
            # 主循环停顿检测：后台被 ROM 冻结时线程会停摆，
            # 日志里出现几十秒空档（“到达拉起时刻”晚几十秒）。
            if dt >= 1.0 and self.logger is not None:
                self.logger.log(
                    u"检测到流程停顿 %.1f 秒（state=%s），"
                    u"可能是后台被系统冻结" % (dt, self.flow.state)
                )
            # 跳时最多按 3 秒处理：冻结 60 秒后，不能把这 60 秒
            # 一次性喂给各计时器（会把连点等待/宽限/停滞计数一次吃光）。
            if dt > 3.0:
                dt = 3.0
            try:
                started = time.monotonic()
                self.flow.update(dt, now_dt)
                cost = time.monotonic() - started
                # 单拍识别耗时：正常应在几十毫秒；超过 0.3 秒说明
                # 这拍的全树扫描/截图偏慢（节流 5 秒记一条）
                if cost >= 0.3 and self.logger is not None \
                        and time.monotonic() - self._slow_log_at >= 5.0:
                    self._slow_log_at = time.monotonic()
                    self.logger.log(
                        u"单拍识别耗时 %.0f ms（state=%s），偏慢"
                        % (cost * 1000.0, self.flow.state)
                    )
            except Exception as exc:
                if self.logger is not None:
                    self.logger.log(u"流程推进异常: %s" % exc)
                else:
                    print(u"流程推进异常: %s" % exc)

            # 节点持续对不上：停掉本线程，直接在工作线程交主程序重新
            # 校准再武装（不依赖 Clock，后台 Clock 暂停也能执行）
            if self.flow.needs_recalibration \
                    and callable(self.recal_fn):
                self.stop_event.set()
                self.recal_fn()
                return

            # 主动释放本线程上附着的 JNI 环境
            try:
                from jnius import detach
                detach()
            except Exception:
                pass

            # 节拍：
            # - RAPID 连点：0.01s（等待期间不扫描，到点才点一次）；
            # - 选年份/改数量/详情页/等人工验证：0.02s；
            # - READ 识别按钮：0.05s，保证整点重进后第一时间点中；
            # - WAIT 未到点：0.2s（到点前不做任何扫描，避免 50 Hz 空转）；
            # - 其余状态（导航/侦察）：0.2s 动态轮询。
            if self.flow.state == RAPID_BUY:
                self.stop_event.wait(0.01)
            elif self.flow.state == WAIT_TIME:
                target = self.flow.session_target
                if target is not None and now_dt < \
                        target - timedelta(seconds=1):
                    self.stop_event.wait(0.2)
                else:
                    self.stop_event.wait(0.02)
            elif self.flow.state in (
                SELECT_YEAR, SELECT_QTY, REFRESH_YEAR,
                WAIT_VERIFY, WAIT_DETAIL,
            ):
                self.stop_event.wait(0.02)
            elif self.flow.state == READ_DETAIL:
                self.stop_event.wait(0.05)
            else:
                self.stop_event.wait(TICK_INTERVAL)

        # 流程真正结束（成功/售罄/异常）时停掉前台服务；
        # 重校/取消路径由各自逻辑处理（重校会重新武装并再次启动）。
        if self.flow.is_done:
            keep_alive.stop(self.logger)


class CalibrationWorker(threading.Thread):
    """
    自动校准工作线程：跑导航链采集节点 bounds 与截图，
    结束后在本工作线程直接回调 on_done；回调内的 UI 操作自行通过
    Clock 切回主线程，保证后台 Clock 暂停时校准武装不被挂起。
    """

    def __init__(self, calibrator, on_done):
        """初始化 CalibrationWorker 实例。"""
        super(CalibrationWorker, self).__init__(daemon=True)
        self.calibrator = calibrator
        self.on_done = on_done

    def run(self):
        """线程/流程主循环。"""
        try:
            ok, result = self.calibrator.run()
        except Exception as exc:
            ok, result = False, str(exc)
        try:
            from jnius import detach
            detach()
        except Exception:
            pass
        self.on_done(ok, result)


class IMtAssistantApp(App):
    """Kivy 应用主类"""

    def build(self):
        """构建界面与各功能模块。"""
        self.title = APP_TITLE

        # 功能模块
        self.app_logger = AppLogger()
        self.bridge = A11yBridge()
        self.flow = FlowCore(self.bridge, self.app_logger)
        self.flow_worker = None
        self.status_store = StatusStore()
        self.profile_store = ProfileStore(logger=self.app_logger)
        self.calibration_worker = None
        self.calibration_stop = None
        # 风控自愈守护线程（两场窗口内自检 i茅台 是否被杀）
        self.risk_guardian = None
        # 按钮翻转探针（App 内诊断，不扣次、不走卡密）
        self.probe = None
        self._pending_after_fn = None
        self.card_store = CardStore()
        self.card_unlocked = False

        # 服务器时间校准：启动后后台取一次偏移，武装时也会刷新
        self._time_offset = 0.0
        self._time_offset_at = 0.0
        Clock.schedule_once(self._schedule_time_sync, 1.0)

        # 界面
        self.screen = MainScreen()
        self.screen.login_btn.bind(on_press=self._on_login_pressed)
        self.screen.schedule_btn.bind(on_press=self._on_schedule_pressed)
        self.screen.set_time_btn.bind(on_press=self._on_set_time_pressed)
        self.screen.probe_btn.bind(on_press=self._on_probe_pressed)

        # 回填上次登录成功的卡密，大退重启后无需重新输入
        saved_card = self.card_store.get()
        if saved_card:
            self.screen.card_input.text = saved_card
            self.screen.set_status(
                u"已填入上次使用的卡密，请点击卡密登录"
            )

        # 界面刷新循环（只更新界面；流程推进在工作线程）
        Clock.schedule_interval(self._tick, TICK_INTERVAL)

        # 大退后无障碍服务可能被系统连带杀掉：启动 2 秒后检查一次并提示
        self._a11y_check_at = 0.0
        self._a11y_alerted = False
        Clock.schedule_once(self._check_a11y_startup, 2.0)

        # 多场次自启动监控（卡密登录前 enabled=False，空转不动作）
        self.slot_monitor = SlotMonitor(
            is_running_fn=self._is_flow_running,
            autostart_fn=self._auto_arm,
            logger=self.app_logger,
            now_fn=self._server_now,
        )
        self.slot_monitor.start()

        # 场次结束统一上报线程：上午 10:00 / 晚上 21:00 各上报一次
        threading.Thread(target=self._report_loop, daemon=True).start()

        return self.screen

    # ---------------- 通用 ----------------
    def _ui(self, fn):
        """把 UI 操作切回 Kivy 主线程执行"""
        Clock.schedule_once(lambda _dt: fn())

    # ---------------- 服务器时间校准 ----------------
    def _schedule_time_sync(self, dt):
        """启动后台线程校准服务器时间。"""
        threading.Thread(
            target=self._refresh_time_offset, daemon=True
        ).start()

    def _refresh_time_offset(self):
        """取服务器时间偏移并记录毫秒、RTT 与估计误差。"""
        details = time_sync.fetch_offset_details()
        if details is None:
            self.app_logger.log(
                u"时间校准失败（NTP/HTTP-Date 均不可用），按手机时间运行"
            )
            return False
        offset = details[u"offset"]
        source = details[u"source"]
        self._time_offset = offset
        self._time_offset_at = time.monotonic()
        # 启动校准与运行中重校准都立即同步到状态机，避免只更新主程序副本。
        self.flow.time_offset = offset
        server_text = format_datetime_ms(datetime.fromtimestamp(
            details[u"server_epoch"]
        ))
        self.app_logger.log(
            u"时间校准：%s，服务器 %s，偏移 %+.3f 秒，"
            u"RTT %.1f ms，估计误差 ±%.1f ms，样本 %d（%s）"
            % (
                source, server_text, offset,
                details[u"rtt"] * 1000.0,
                details[u"estimated_error"] * 1000.0,
                details.get(u"samples_used", 1),
                u"毫秒级" if details.get(u"precision") == u"millisecond"
                else u"HTTP Date 秒级降级",
            )
        )
        return True

    def _resync_time(self):
        """
        状态机「读到投放时间」时回调：重新取一次偏移，返回秒数或 None。

        必须把结果写回 flow.time_offset——状态机的整点判定只认自己那份
        偏移，不同步的话这次校准等于白做。
        """
        if not self._refresh_time_offset():
            return None
        self.flow.time_offset = self._time_offset
        return self._time_offset

    def _server_now(self):
        """服务器当前时间（手机时间 + 校准偏移）。"""
        return datetime.now() + timedelta(seconds=self._time_offset)

    def _check_a11y_startup(self, dt):
        """
        启动后检查无障碍服务是否连接。
        大退（划掉任务）在华为 EMUI 上会把无障碍服务一起杀掉且不自动
        恢复——界面能开但流程一到点就报"无障碍服务未开启"。这里提前
        提示，让用户在设时间之前就把服务重新开好。
        """
        if self.bridge.is_connected():
            return
        self.app_logger.log(
            u"无障碍服务未连接（可能被大退/系统杀掉，不会自动恢复）"
        )
        self.screen.set_status(
            u"⚠ 无障碍服务未连接：设置→无障碍→已下载的应用→"
            u"i茅台启动器→重新开启；并到 设置→应用→应用启动管理→"
            u"本应用→手动管理→允许 自启动/关联启动/后台活动，"
            u"防止大退后再被杀"
        )

    def _card_and_device(self):
        """读取界面上的卡密与设备 ID。"""
        return self.screen.get_card_key(), self.screen.get_device_code()

    def _is_flow_running(self):
        """流程是否在跑（未结束）。"""
        return (
            self.flow_worker is not None
            and not self.flow.is_done
        )

    # ---------------- 自动校准触发 ----------------
    def _ensure_profile(self, after_fn):
        """
        武装前检查本地档案：匹配则直接加载；缺失或 i茅台版本变化
        则自动校准（不抢购），成功后再执行 after_fn 武装流程。
        """
        try:
            fingerprint, _m, _pkg = build_fingerprint()
        except Exception:
            fingerprint = {}
        profile = self.profile_store.find_matching(fingerprint)
        if profile is not None:
            self.flow.profile = profile
            self.app_logger.log(u"已加载匹配设备档案，跳过校准")
            after_fn()
            return

        self._ui(lambda: self.screen.set_status(
            u"首次运行：正在校准设备（会拉起 i茅台，请勿操作，约 1 分钟）…"))
        self._ui(lambda: setattr(
            self.screen.schedule_btn, u"disabled", True))
        # 正在校准时不重复启动第二个校准线程（否则两条导航链互相抢屏）。
        # L4：把新的武装请求暂存，校准成功后用"最新请求"武装，
        # 场次自启动撞上首次校准时不会丢场次。
        if self.calibration_worker is not None \
                and self.calibration_worker.is_alive():
            self._pending_after_fn = after_fn
            self.app_logger.log(
                u"设备校准进行中，暂存最新武装请求，完成后自动武装"
            )
            return
        stop_event = threading.Event()
        self.calibration_stop = stop_event
        calibrator = DeviceCalibrator(
            self.bridge, self.profile_store, self.app_logger,
            stop_event=stop_event,
        )

        def on_done(ok, result):
            # 本回调在 CalibrationWorker 工作线程执行
            """校准结束回调（在工作线程执行）。"""
            if stop_event.is_set():
                self.app_logger.log(u"校准已取消，忽略本次结果")
                self._pending_after_fn = None
                return
            if ok:
                self.flow.profile = result
                self._ui(lambda: self.screen.set_status(
                    u"设备校准完成，继续武装"))
                self.app_logger.log(u"校准成功，继续武装流程")
                # 校准期间若又收到武装请求（如场次自启动），用最新的
                latest = self._pending_after_fn or after_fn
                self._pending_after_fn = None
                latest()
                return

            def fail_ui():
                """校准失败时恢复界面。"""
                self.screen.set_login_button_busy(False)
                self.screen.schedule_btn.disabled = False
                self.screen.set_status(u"设备校准失败：%s" % result)

            # 校准失败：清掉暂存的武装请求，避免旧请求残留到下次校准成功
            self._pending_after_fn = None
            self._ui(fail_ui)
            self.app_logger.log(u"设备校准失败：%s" % result)

        self.calibration_worker = CalibrationWorker(calibrator, on_done)
        self.calibration_worker.start()

    # ---------------- 卡密登录 ----------------
    def _on_login_pressed(self, instance):
        """卡密授权登录：login 成功后解锁功能、补报、查卡密信息"""
        card, device = self._card_and_device()
        if not card:
            self.screen.set_status(u"请先填写卡密")
            return
        if not device:
            self.screen.set_status(u"设备 ID 为空，请检查本机设备ID")
            return

        self.screen.set_login_button_busy(True)
        self.screen.set_status(u"正在进行卡密授权登录…")

        def work():
            """后台任务（网络请求/校准/查询）。"""
            ok, msg, _data = card_client.card_login(
                card, device, self.app_logger
            )
            if not ok:
                self.app_logger.log(u"卡密登录失败：%s" % msg)

                def fail():
                    """失败回调（切回 UI 线程）。"""
                    self.screen.set_login_button_busy(False)
                    self.card_unlocked = False
                    self.screen.set_unlocked(False)
                    self.slot_monitor.set_enabled(False)
                    self.screen.set_card_info(u"未授权")
                    self.screen.set_status(u"卡密登录失败：%s" % msg)
                self._ui(fail)
                return

            self.app_logger.log(u"卡密登录成功，功能已解锁")
            # 登录成功后：补报已到结束时刻的记录 + 查询卡密信息
            self._report_pending(card, device)
            info_ok, info_msg, info = card_client.card_info(
                card, device, self.app_logger
            )

            def done():
                """成功回调（切回 UI 线程）。"""
                self.card_unlocked = True
                # 登录成功后持久化卡密，重启自动回填
                self.card_store.save(card)
                self.screen.set_login_button_busy(False)
                self.screen.set_unlocked(True)
                self.slot_monitor.set_enabled(True)
                if info_ok:
                    used = info.get(u"used_times", u"")
                    expire = info.get(u"expire_at", u"")
                    used_text = u"不限次" if str(used) == "-1" \
                        else u"剩余 %s 次" % used
                    self.screen.set_card_info(
                        u"%s，到期：%s" % (used_text, expire)
                    )
                else:
                    self.screen.set_card_info(
                        u"已授权（信息查询失败：%s）" % info_msg
                    )
                self.screen.set_status(u"卡密授权成功，可设定定时时间")
            self._ui(done)

        threading.Thread(target=work, daemon=True).start()

    # ---------------- 状态上报 / 扣次 ----------------
    def _report_pending(self, card, device):
        """登录后只补报已到结束时刻的场次，未到期场继续等待。"""
        del card, device  # 报文使用各场次持久化的卡密和当前设备码。
        if not self.status_store.has_pending():
            return
        sent = self._flush_due_reports(u"登录补报")
        if sent:
            self.app_logger.log(u"登录补报完成：本次上传 %d 场" % sent)
        else:
            self.app_logger.log(
                u"仍有待报场次：未到各自结束时间，或网络失败等待重试"
            )

    def _flush_due_reports(self, trigger):
        """按场次先后上传所有已到期记录；失败则保留下次继续补报。"""
        sent = 0
        while True:
            record = self.status_store.next_pending(
                self._server_now(), due_only=True
            )
            if record is None:
                break
            if not self._flush_report(trigger, record=record):
                break
            sent += 1
        return sent

    def _flush_report(self, trigger, record=None):
        """
        上传一条独立场次记录——整个 App 唯一的 rush-record 出口。

        record 必须来自待报队列快照；成功后只清这条完整 window_end，
        不会误清另一场。返回 True 表示网络上报成功。
        """
        if record is None:
            record = self.status_store.next_pending(
                self._server_now(), due_only=True
            )
        if record is None:
            return False
        snap = dict(record)
        window_end = u"%s" % (snap.get(u"window_end") or u"")
        card = u"%s" % (snap.get(u"card_no") or self.screen.get_card_key())
        device = self.screen.get_device_code()
        payload = self.status_store.build_payload(
            device, card, record=snap
        )
        status = int(snap.get(u"status", 0) or 0)
        self.app_logger.log(
            u"%s：上报场次（结束 %s）status=%d → %s"
            % (trigger, window_end or u"未记录", status, payload)
        )
        ok, msg, _d = card_client.rush_record(
            card, payload, status, self.app_logger
        )
        if not ok:
            self.app_logger.log(
                u"上报失败，保留本地待下次补报：%s" % msg
            )
            return False
        # 每个成功场次独立扣一次；已经扣过的补报不重复扣。
        if status == 1 and not self.status_store.is_charged(record=snap):
            ok2, m2, _d2 = card_client.card_decrease(
                card, device, self.app_logger
            )
            if ok2:
                self.status_store.mark_charged(window_end)
                self.app_logger.log(u"卡密已扣减一次")
            else:
                self.app_logger.log(
                    u"上报成功但扣次失败（%s），记下待补扣" % m2
                )
                self.status_store.set_pending_charge(card)
        self.status_store.clear(window_end)
        self.app_logger.log(
            u"场次（结束 %s）已上报，本地对应待报已清空"
            % (window_end or u"未记录")
        )
        return True

    def _retry_pending_charge(self):
        """上报成功但扣次失败时，下次补一次扣次（不重复上报）。"""
        card = self.status_store.pending_charge()
        if not card:
            return
        device = self.screen.get_device_code()
        ok, msg, _d = card_client.card_decrease(card, device, self.app_logger)
        if ok:
            self.status_store.clear_pending_charge()
            self.app_logger.log(u"补扣次数成功")
        else:
            self.app_logger.log(u"补扣次数仍失败：%s" % msg)

    def _on_popup_success(self):
        """
        识别到订单/支付页（抢购成功）：**只记本地 status=1，不发网络**。

        v1.8.5 起改成「场次结束统一上报」：上午场 10:00、晚上场 21:00
        由 _report_loop 触发一次 _flush_report，避免一场里反复上传。
        """
        self.status_store.mark_success()
        card, device = self._card_and_device()
        payload = self.status_store.build_payload(device, card)
        self.app_logger.log(u"订单/支付页出现，抢购成功：%s" % payload)
        self.app_logger.log(
            u"已记下结果，等本场结束（%s）统一上报"
            % (self.status_store.window_end() or u"10:00 / 21:00")
        )

    def _report_loop(self):
        """
        场次结束统一上报线程。

        不用 Clock：切到 i茅台 后 Kivy 主循环会被系统暂停，普通线程不受影响。
        每 5 秒按完整日期＋结束时刻检查，逾期场按先后顺序补报，未到期不上传。
        """
        while True:
            try:
                if self.status_store.has_pending():
                    self._flush_due_reports(u"场次结束")
                self._retry_pending_charge()
            except Exception as exc:
                self.app_logger.log(u"上报线程异常：%s" % exc)
            time.sleep(5.0)

    # ---------------- 定时武装（先校验卡密）----------------
    def _arm_flow(self, target, scheduled_text, immediate_launch=False):
        """
        统一武装核心（可在普通线程安全调用，手动/自启动共用）：
        - 手动定时（immediate_launch=False）：reset(target) 后在后台静默
          等待，不拉起 i茅台；状态机在开售前提前量（config 15 秒）
          才经 on_launch_app 自行拉起，导航到详情读开售时间，未来则
          WAIT 到整点，到点节点确认进入抢购；
        - 自启动（immediate_launch=True）：slot_monitor 已提前触发，
          launch_target=now，立即拉起并导航，后续同样 WAIT 到整点。
        界面更新单独走 Clock，延迟或冻结不影响工作线程武装与抢购。
        """
        card = self.screen.get_card_key()
        self.flow.year_target = self.screen.get_year_text()
        # 校准偏移超过 30 分钟没刷新就现场取一次（工作线程，不卡 UI）
        if time.monotonic() - self._time_offset_at > 1800.0:
            self._refresh_time_offset()
        if immediate_launch:
            self.flow.reset(
                target, launch_target=self._server_now(),
                time_offset=self._time_offset,
            )
        else:
            # launch_target 自动 = target - MANUAL_LAUNCH_LEAD_SECONDS
            self.flow.reset(target, time_offset=self._time_offset)
        self.status_store.mark_start(
            scheduled_text, card, session_end_text(target)
        )
        self.flow.on_popup_success = self._on_popup_success
        # 注入时间重校准：状态机每次读到「xx:xx投放 / 补货中~xx:xx投放」，
        # 会在等待期再打一次 UDP 确认本机时间（离整点太近时自己会跳过）。
        self.flow.on_resync_time = self._resync_time
        # 注入拉起回调：状态机在 IDLE/WAIT 需要时自行拉起，
        # 已在前台时 launch 幂等无副作用
        self.flow.on_launch_app = lambda: launch_moutai(self.app_logger)
        self.app_logger.log(u"设备标识：%s" % self.screen.get_device_code())
        self.app_logger.log(u"选择年份：%s" % self.flow.year_target)

        self.flow_worker = FlowWorker(
            self.flow, self.app_logger,
            recal_fn=self._on_runtime_recal_requested,
        )
        self.flow_worker.start()
        # 前台保活：切到 i茅台 后本进程仍在后台运行，防止被 ROM 冻结
        keep_alive.start(self.app_logger)

        # 风控自愈守护：09:00–10:00 / 20:00–21:00 内自检 i茅台 是否被杀，
        # 被杀就冷却重拉并强制回到 NAV 重新导航（旧实例先停掉，避免叠加）
        if self.risk_guardian is not None:
            self.risk_guardian.stop()
            self.risk_guardian = None
        self.risk_guardian = RiskGuardian(
            self.bridge, self.flow, self.app_logger,
            lambda: launch_moutai(self.app_logger),
        )
        self.risk_guardian.start()

        self._ui(lambda: self.screen.set_schedule_button_armed(True))
        if immediate_launch:
            self._ui(lambda: self.screen.set_status(
                u"已自启动武装，导航到详情，到点抢购"))
        else:
            self._ui(lambda: self.screen.set_status(
                u"已武装，后台等待，到点自行拉起抢购"))

    def _arm_schedule(self, target):
        """手动定时武装（卡密校验通过后，工作线程调用）"""
        self._arm_flow(target, format_time_ms(target))

    def _on_set_time_pressed(self, instance):
        """
        自动设置时间：取当前时间（毫秒级），计算下一个两分钟整点填入，
        不再手动填写时间。例：14:04:05 → 14:06:00。
        """
        target = next_two_minute_mark(self._server_now())
        text = format_time_ms(target)
        self.screen.set_time_text(text)
        self.screen.set_status(
            u"已自动设置时间 %s（下一个两分钟整点），"
            u"点「设置定时」开始" % text
        )
        self.app_logger.log(u"自动设置时间：%s" % text)

    # ---------------- 按钮翻转探针（App 内诊断） ----------------
    def _on_probe_pressed(self, instance):
        """
        诊断：测量「停在详情页不动，整点到了按钮会不会自己翻转」。

        不校验卡密、不扣次——它不下单，只是把 App 导航到详情页后
        持续取按钮颜色，结果写到日志目录的 flip_probe_*.txt / .csv。

        再按一次可停止。
        """
        if self.probe is not None and self.probe.is_alive():
            self.probe.stop()
            self.probe = None
            self._ui(lambda: self.screen.set_probe_running(False))
            self.screen.set_status(u"诊断已停止")
            self.app_logger.log(u"按钮翻转诊断已手动停止")
            return

        if not self.bridge.is_connected():
            self.screen.set_status(
                u"请先开启无障碍服务，再运行按钮翻转诊断"
            )
            return

        # 目标时刻：优先用界面上已设的定时时间，没设就用下一个场次
        try:
            target = parse_target_time(
                self.screen.get_time_text(), self._server_now()
            )
        except ValueError:
            target = next_slot(self._server_now())
        # 校准一次时间，避免拿手机钟去对齐整点
        if self._refresh_time_offset():
            target = target + timedelta(seconds=0)

        profile = None
        try:
            fingerprint, _metrics, _pkg = build_fingerprint()
            profile = self.profile_store.find_matching(fingerprint)
        except Exception:
            profile = None

        self.probe = FlipProbe(
            self.bridge, self.app_logger, target, profile=profile,
            now_fn=self._server_now,
        )
        self.probe.start()
        self.screen.set_probe_running(True)
        self.screen.set_status(
            u"诊断进行中：%s 前 20 秒开始取样，结果写入日志目录"
            % format_time_ms(target)
        )
        self.app_logger.log(
            u"按钮翻转诊断启动，目标 %s" % format_time_ms(target)
        )

    def _on_schedule_pressed(self, instance):
        """设置定时 / 取消定时 按钮回调"""
        if self.flow_worker is not None and not self.flow.is_done:
            self._disarm(u"已取消定时")
            # 手动取消：清空待报，避免把未开始的一场记为失败
            self.status_store.clear()
            return

        if not self.card_unlocked:
            self.screen.set_status(u"请先完成卡密登录")
            return

        card, device = self._card_and_device()
        if not card:
            self.screen.set_status(u"请先填写卡密并登录")
            return

        try:
            # 用服务器时间判断"今天还是明天"，手机钟差不再影响定时
            target = parse_target_time(
                self.screen.get_time_text(), self._server_now()
            )
        except ValueError as exc:
            self.screen.set_status(str(exc))
            return

        self.screen.set_status(u"正在校验卡密有效性…")
        self.screen.schedule_btn.disabled = True

        def work():
            """后台任务（网络请求/校准/查询）。"""
            ok, msg, _data = card_client.card_login(
                card, device, self.app_logger
            )
            if not ok:
                self.app_logger.log(u"定时前卡密校验失败：%s" % msg)

                def fail():
                    """失败回调（切回 UI 线程）。"""
                    self.card_unlocked = False
                    self.screen.set_unlocked(False)
                    self.slot_monitor.set_enabled(False)
                    self.screen.set_status(u"卡密校验失败：%s" % msg)
                self._ui(fail)
                return
            self.app_logger.log(u"定时前卡密校验通过")
            # 直接在工作线程执行（不依赖 Clock，后台 Clock 暂停也能武装）
            self._ensure_profile(
                lambda: self._arm_schedule(target)
            )

        threading.Thread(target=work, daemon=True).start()

    def _auto_arm(self, target):
        """
        场次提前自启动武装（slot_monitor 线程调用，target 为场次整点）。
        先停旧流程，再在本线程直接校准建档/武装，统一走 _arm_flow
        （immediate_launch=True）：立即拉起 i茅台 + 当场导航，读到未来
        时间后 WAIT 到整点，上报记录的 scheduled_time 写场次整点。
        """
        if self.flow_worker is not None:
            self.flow_worker.stop()
            self.flow_worker = None
        self.flow.stop_screen_sampler()

        self._ensure_profile(
            lambda: self._arm_flow(
                target, format_time_ms(target),
                immediate_launch=True,
            )
        )

    def _on_runtime_recal_requested(self):
        """
        运行时节点对不上（停滞阈值触发）：停掉旧流程，重新走校准链
        生成新档案，再按原目标场次重新武装；原目标已过则立即开始。
        """
        if self.flow_worker is not None:
            self.flow_worker.stop()
            self.flow_worker = None
        self.flow.stop_screen_sampler()
        self._ui(lambda: self.screen.set_status(
            u"节点对不上，自动重新校准中…"))
        self.app_logger.log(u"运行时节点对不上，开始自动重新校准")
        if self.calibration_worker is not None \
                and self.calibration_worker.is_alive():
            self.app_logger.log(u"已有校准在进行中，忽略重复重校请求")
            return
        stop_event = threading.Event()
        self.calibration_stop = stop_event
        calibrator = DeviceCalibrator(
            self.bridge, self.profile_store, self.app_logger,
            stop_event=stop_event,
        )

        def on_done(ok, result):
            # 在 CalibrationWorker 工作线程执行
            """校准结束回调（在工作线程执行）。"""
            if stop_event.is_set():
                self.app_logger.log(u"重校已取消，忽略本次结果")
                return
            if not ok:
                self._ui(lambda: self.screen.set_status(
                    u"重新校准失败：%s" % result))
                self.app_logger.log(u"运行时重新校准失败：%s" % result)
                return
            self.flow.profile = result
            self.app_logger.log(u"运行时重新校准完成，重新武装")
            # 旧目标可能早已过去（例如 08:54 的流程在 09:09 才重校）；
            # 用"下一个场次"重新武装，避免用过期目标空转。
            target = self.flow.session_target or self.flow.first_target
            now = self._server_now()
            if target is None or target <= now:
                target = next_slot(now)
                self.app_logger.log(
                    u"原目标已过，改为下一场次 %s 重新武装"
                    % format_time_ms(target)
                )
            self._arm_schedule(target)

        self.calibration_worker = CalibrationWorker(calibrator, on_done)
        self.calibration_worker.start()

    def _disarm(self, status_text=None):
        """
        取消定时并恢复界面（幂等）。

        实机教训：开机后 flow 初始状态是 DONE，_tick 每 0.2 秒调用
        本函数，会 ①把正在进行的校准 stop_event 置位（校准被秒杀），
        ②每秒刷 5 条 keep_alive 停止日志。因此未武装时直接返回。
        """
        if self.flow_worker is None and self.calibration_stop is None:
            return
        if self.calibration_stop is not None:
            self.calibration_stop.set()
            self.calibration_stop = None
        if self.flow_worker is not None:
            self.flow_worker.stop()
            self.flow_worker = None
        self.flow.stop_screen_sampler()
        if self.risk_guardian is not None:
            self.risk_guardian.stop()
            self.risk_guardian = None
        self._pending_after_fn = None
        keep_alive.stop(self.app_logger)
        self.screen.set_schedule_button_armed(False)
        self.screen.set_countdown(u"倒计时：未设定")
        if status_text:
            self.screen.set_status(status_text)

    # ---------------- 界面刷新 ----------------
    def _tick(self, dt):
        """Kivy 定时刷新倒计时与状态。"""
        # 运行中每 5 秒检查一次无障碍连接：被系统中途杀掉时立刻提示，
        # 而不是等流程到点才报"无障碍服务未开启"。
        now_m = time.monotonic()
        if now_m - self._a11y_check_at >= 5.0:
            self._a11y_check_at = now_m
            connected = self.bridge.is_connected()
            if not connected and not self._a11y_alerted:
                self._a11y_alerted = True
                self.app_logger.log(
                    u"运行中检测到无障碍服务已断开（系统杀掉服务）"
                )
                self.screen.set_status(
                    u"⚠ 无障碍服务已断开：请到 设置→无障碍 重新开启后"
                    u"重新定时（大退/系统清理会杀掉服务）"
                )
            elif connected and self._a11y_alerted:
                self._a11y_alerted = False
                self.app_logger.log(u"无障碍服务已恢复连接")
        if self.flow.is_done:
            # 不再杀进程：保留进程与监控守护线程盯后续场次，
            # 退出由用户手动操作。
            self.screen.set_status(self.flow.status)
            # 校准进行中不 disarm（否则 stop_event 会把校准秒杀）；
            # 流程真正跑完（worker 存在且已结束）才复位一次。
            if self.calibration_worker is None \
                    and self.calibration_stop is None \
                    and self.flow_worker is not None:
                self._disarm(self.flow.status)
            return
        if self.flow_worker is None:
            return

        now_dt = self._server_now()
        target_dt = self.flow.display_target
        if target_dt is not None:
            remaining = (target_dt - now_dt).total_seconds()
            self.screen.set_countdown(
                u"倒计时：%s" % format_remaining_ms(remaining)
            )
        self.screen.set_status(self.flow.status)

    def on_resume(self):
        """从后台切回：Clock 恢复，立即刷新一次倒计时与状态，
        避免停留在后台期间的冻结值（如 10:58）。"""
        self._tick(0)

    def on_pause(self):
        # 允许后台驻留：返回 True，普通线程（FlowWorker/SlotMonitor）
        # 在后台继续等待与抢购
        """切到后台：不暂停业务线程。"""
        return True


def main():
    """应用入口。"""
    register_cjk_font()
    IMtAssistantApp().run()


if __name__ == "__main__":
    main()
