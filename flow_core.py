# -*- coding: utf-8 -*-
"""
核心流程模块（循环作战版）

首次触发时先自动导航：首页底部区域识别点「i购」→ i购页
子标签区域识别点「经典」→ 经典列表出现「飞天」+「%vol」后才进入商品
（i购默认「全部」视图有「鼓乐飞天」，不点经典会误点）。

总原则：
- 已售罄：需二次确认（切年份刷新后仍为售罄）才结束启动器，
  这是唯一正常结束；
- 其余所有情况（立即抢购 / 未来时间 / 已过时间 / 弹窗 / 无响应）
  一律循环，一场接一场，不主动结束。

详情页驻留（v1.8.2）：
  一旦进入商品详情页就不再离开。所有「刷新界面」的动作都是
  「点另一个年份 → 点回目标年份」的页内换 SKU，不再退回列表
  重新点商品（后者要整页重载 2~6 秒，太慢）。

列表确认（防误判）：
  必须同时看到「飞天」+「%vol」商品节点和列表独有标签
  （全部/经典/精品）才认定在列表；详情页标题也含"飞天"，
  靠标签排除，防止误点标题导致连点。

循环逻辑：
1. 定时到点 → 列表双确认 → 点击飞天文字节点（记录位置）→ 进详情
   （仅首次进入/兜底重进才走这条）；
2. 进详情第一步先选年份（规格区域内识别并点击目标年份，默认当前
   年份，如 2026），区域限定识别，动态轮询无固定等待；
   年份区域缺失但抢购按钮已渲染时直接放行（防页面改版卡死）；
2b. 年份确认后改数量：识别数量数字框（默认 2 瓶），点加号改为
   目标数量（6 瓶），同一拍内连续点完并下一拍复核，未到目标
   继续补点；数量控件缺失但按钮已渲染时放行（防改版卡死）；
3. 详情页（动态识别，无固定等待）：
   - 立即抢购/立即购买：识别到立刻点，随后进入连点模式：
     点一次 → 独立随机等 0.00~0.09 秒 → 再点一次 → 再随机等 …；
   - 开售时间（按钮"HH:MM投放"，右下角区域）：连续 2 次读数一致
     才采信；未来时间切到别的年份、在详情页内等整点（不加秒）；
     若读到本场时间但已过且仍在宽限内，说明没刷新到按钮，切年份刷新；
   - 已售罄：首次切年份刷新后复核，第二次仍售罄才结束；
   - 未识别到：不中止、不返回，无限等待（应对弹窗/未刷新）；
4. 连点模式（点击购买后）：
   - 每点一次后独立随机 0.00~0.09 秒（两位数字各自 0-9 随机）再点；
   - 节点级 ACTION_CLICK，不会误点到弹窗上的按钮；
   - 每次点完立刻判两类界面变化（各一次合并遍历）：
     a) 出现安全组件（填字/点选）验证弹窗 → 立即停止点击，转入
        WAIT_VERIFY 等待人工验证，等待期间绝不再点任何按钮；
     b) 界面刷新成订单/支付页 → 抢购成功，上报并结束（只上报）；
   - 切换界面前按钮变为开售时间 → 交回详情识别；
   - 连点到阈值 → 切年份刷新后继续连点；
   - 只有识别到「已售罄」才停止：切年份刷新复核，
     二次仍为售罄才结束；
5. 整点等待：等待期停在详情页（用别的年份占位），到点把目标年份
   点回来 → 复核数量 → 连读两次「立即购买」才开点；
6. 弹窗（含风控倒计时）：任何环节只等待，不点任何按钮。

全程通过 AppLogger 打印并写入 txt 日志。
"""

import random
import threading
import time
from datetime import datetime, timedelta

from config import (
    PRODUCT_FULL_TEXTS,
    BUTTON_REGION_PX,
    BUY_NOW_TEXTS,
    LIST_MARKER_TEXTS,
    VERIFY_POPUP_TEXTS,
    ORDER_PAGE_TEXTS,
    SOFT_HINT_TEXTS,
    SOFT_HINT_LOG_INTERVAL,
    SOFT_HINT_CHECK_EVERY,
    VERIFY_POLL_INTERVAL,
    rapid_click_delay,
    rapid_reenter_count,
    ENTRY_CONTROL_GRACE_SECONDS,
    ENTRY_CONTROL_GRACE_TICKS,
    VERIFY_TIMEOUT_SECONDS,
    RAPID_REENTER_MAX_ROUNDS,
    SOLD_OUT_TEXTS,
    SALE_TIME_REGEX,
    BUTTON_TIME_EXACT_REGEX,
    BUTTON_COLOR_BUY_R_MIN,
    BUTTON_COLOR_BUY_G_MIN,
    BUTTON_COLOR_BUY_B_MAX,
    BUTTON_COLOR_BUY_RB_MIN,
    BUTTON_COLOR_GRAY_SPREAD_MAX,
    BUTTON_COLOR_GRAY_MIN,
    BUTTON_COLOR_GRAY_MAX,
    BUTTON_COLOR_CACHE_SECONDS,
    BUTTON_GRAY_REENTER_SECONDS,
    REENTER_GRACE_SECONDS,
    REENTER_MIN_INTERVAL,
    DETAIL_ENTER_TIMEOUT,
    DETAIL_ENTER_POLL,
    STABLE_READ_COUNT,
    STUCK_RECOVER_SECONDS,
    STUCK_SWITCH_MAX,
    WAIT_HEARTBEAT,
    TAP_JITTER_PX,
    IGOU_TAB_TEXT,
    IGOU_TAB_REGION_PX,
    JINGDIAN_TAB_TEXT,
    JINGDIAN_TAB_REGION_PX,
    YEAR_TARGET_TEXT,
    YEAR_CHOICES,
    YEAR_SWITCH_SETTLE_SECONDS,
    DETAIL_DEFAULT_YEAR,
    YEAR_CELL_REGION_PX,
    QTY_TARGET,
    QTY_VALUE_REGION_PX,
    QTY_PLUS_CENTER_PX,
    QTY_REGEX,
    QTY_MAX_TAPS,
    RUNTIME_STALL_RECAL_SECONDS,
    STALL_RECAL_AFTER,
    FREEZE_JUMP_SECONDS,
    FREEZE_JUMP_TRIGGERS_RECAL,
    IGNORED_FOREGROUND_PACKAGES,
    NAV_CLICK_COOLDOWN_SECONDS,
    PREHEAT_LEAD_SECONDS,
    PREHEAT_MIN_LEAD_SECONDS,
    MANUAL_LAUNCH_LEAD_SECONDS,
    SPLASH_SKIP_TEXTS,
    SPLASH_SKIP_POINT_RATIO,
    AD_POPUP_TEXTS,
    AD_DISMISS_POINT_RATIO,
    OVERLAY_RETRY_SECONDS,
    OVERLAY_MAX_ATTEMPTS,
    RESYNC_MIN_INTERVAL,
    RESYNC_MIN_LEAD,
    PERMISSION_PROMPT_TEXTS,
    PERMISSION_ALLOW_TEXTS,
    RISK_SLOW_CLICK_MIN,
    RISK_SLOW_CLICK_MAX,
)

from android_launcher import MOUTAI_PACKAGE
from scheduler import format_datetime_ms, format_time_ms
from screen_sampler import ScreenSampler
from screen_recognition import freeze_nodes, order_quantity_from_nodes
from year_select import detect_with_bridge

# 状态
IDLE = u"IDLE"                # 等待首次倒计时
NAVIGATE_IGOU = u"NAV"        # 启动后导航：点 i购 → 点经典
ENTER_PRODUCT = u"ENTER"      # 列表查找商品并点击进入
WAIT_DETAIL = u"DETAIL"       # 已点商品，等详情页渲染（「数量」出现）
SELECT_YEAR = u"YEAR"         # 详情页先识别并点击年份（规格）
SELECT_QTY = u"QTY"           # 再把数量改为目标瓶数（6）
REFRESH_YEAR = u"YREFRESH"    # 非阻塞切年份刷新子状态机
READ_DETAIL = u"READ"         # 数量确认后识别抢购按钮
RAPID_BUY = u"RAPID"          # 立即抢购后按 0.00~0.09 秒间隔连点
WAIT_VERIFY = u"VERIFY"       # 安全组件验证弹窗：只等待，不点击
WAIT_TIME = u"WAIT"           # 列表等待开售整点
DONE = u"DONE"                # 结束（售罄）或中止（异常）


class FlowCore(object):
    """循环申购状态机"""

    def __init__(self, bridge, logger=None):
        """初始化 FlowCore 实例。"""
        self.bridge = bridge
        self.logger = logger
        # 设备档案（自动校准生成）：运行时以实时节点树为主，
        # 档案 bounds 作为兜底；由主程序武装前注入。
        self.profile = None
        self.first_target = None
        self.session_target = None
        self.display_target = None
        self.recorded_pos = None
        self.state = DONE
        self.status = u""
        self.success = False
        self._heartbeat = 0.0
        self._last_time_hit = None
        self._stable_count = 0
        self._buy_verified = False
        self._soldout_pending = False
        # 节点对不上停滞检测：同一状态累计找不到控件的秒数/次数
        self._stall_seconds = 0.0
        self._stall_count = 0
        self.needs_recalibration = False
        # 连点模式：累计点击次数 + 距离下一次点击还剩的随机间隔
        self._rapid_click_count = 0
        self._rapid_wait_left = 0.0
        # 连点连续点不中按钮的次数（页面已变则回详情重识别）
        self._rapid_misses = 0
        # 安全验证弹窗等待态的轮询计时
        self._verify_elapsed = 0.0
        # 并发提示（人数过多 Toast）：出现次数 + 上次记日志时刻
        self._soft_hint_count = 0
        self._soft_hint_logged = None
        # 整点重进计数 / 详情页退回次数（日志与防死循环用）
        self._reenter_count = 0
        # 数量修改：本拍/累计加号点击
        self._qty_taps = 0
        # 数字读不到时是否已盲点过一次加号
        self._qty_blind_done = False
        # 最后一次从详情页数量框实际识别的瓶数；0 表示尚未识别。
        self.purchase_quantity = 0
        # 本次要选择的年份（UI 下拉菜单武装时写入；默认当前年份）
        self.year_target = YEAR_TARGET_TEXT
        # 弹窗确认成功回调（由 main 注入，用于状态上报置 1）
        self.on_popup_success = None
        # 拉起 i茅台 回调（由 main 注入 launch_moutai），
        # 状态机不直接依赖 android_launcher，便于单测
        self.on_launch_app = None
        # 计划拉起时刻（手动=目标-提前量；自启动=立即）
        self.launch_target = None
        # 详情页年份/数量控件等待宽限累计（跨 YEAR/QTY，不被 _goto 清）
        self._entry_wait = 0.0
        # 本轮自动重进的点击阈值 + 已重进轮次（防死循环）
        self._rapid_reenter_limit = 0
        self._rapid_reenter_rounds = 0
        # 整点快速入页：是否已尝试直接点商品、等详情页的计时
        self._slot_fast_done = False
        self._detail_enter_elapsed = 0.0
        self._detail_enter_next = 0.0
        # 重进刷新的最小间隔：下一次允许重进的最早时刻
        self._reenter_next_at = None
        # 按钮取色缓存：颜色状态（buy/gray/None）+ 采样时刻
        self._color_cache = None
        self._color_cache_at = 0.0
        self._color_pending = False
        self._color_state_last = None
        # 灰色按钮已持续秒数（超过阈值切年份刷新）
        self._gray_elapsed = 0.0
        # 验证弹窗累计等待（超时后切年份刷新）
        self._verify_total = 0.0
        # YEAR/QTY 宽限按实际执行拍数累计（冻结跳时不会一次吃光）
        self._entry_ticks = 0
        # 前台包名缓存（判断"是否还在 i茅台"）与上次拉起时刻
        self._pkg_cache = None
        self._pkg_cache_at = 0.0
        self._last_launch_at = None
        # NAV 点击冷却：上一次点 i购/经典 的时刻
        self._nav_click_at = None
        # READ 分拍扫描相位：单数拍查售罄、双数拍查时间（减负）
        self._read_phase = False
        # 预热：本场是否已预热过详情页 / 预热进行中
        self._preheated = False
        # 服务器时间偏移（秒）：time_sync 校准，整点判定用它
        self.time_offset = 0.0
        # 本次会话是否已刷新过「页面默认年份」（一次截图，非关键路径）
        self._default_year_refreshed = False
        # 开屏广告/活动弹窗自愈：下次允许尝试的时刻 + 本场已尝试次数
        self._overlay_next_at = None
        self._overlay_attempts = 0
        # 读到投放时间后重新校准服务器时间（由 main 注入 fetch_offset）
        self.on_resync_time = None
        self._last_resync_at = None
        # 本场被风控杀过几次：>0 时连点放慢，降低再次触发的概率
        self._risk_kills = 0
        # 到点「点回目标年份」后，按钮状态要连读两次再点（防半刷新误点）
        self._buy_confirm_pending = False
        self._buy_confirm_count = 0
        # 切到邻格年份失败时置真：等待期间继续重试，绝不退回上一层
        self._pending_switch = False
        # 是否已停在邻格年份上（等待期占位）；点回目标年份后置回 False
        self._left_target_year = False
        # 「3 秒无进展」连续切年份刷新的次数（超过上限结束本场）
        self._stuck_switches = 0
        # 当前状态已持续秒数（3 秒无进展触发本地恢复）
        self._state_elapsed = 0.0
        # 真机单线程节点采样：只发布识别快照，点击仍由本状态机串行执行
        self._screen_sampler = None
        self._sampler_lock = threading.Lock()
        # 非阻塞切年份刷新：阶段、剩余等待、重试次数和失败返回状态
        self._refresh_phase = None
        self._refresh_wait_left = 0.0
        self._refresh_attempt = 0
        self._refresh_other = None
        self._refresh_target = None
        self._refresh_reason = u""
        self._refresh_origin = READ_DETAIL
        self._refresh_finish_soldout = False
        # 风控线程只投递恢复命令，业务状态统一由 update() 所在线程修改
        self._risk_request_lock = threading.Lock()
        self._risk_restart_request = None

    # ---------------- 日志 ----------------
    def _log(self, message):
        """写一行日志。"""
        if self.logger is not None:
            self.logger.log(message)
        else:
            print(message)

    # ---------------- 档案 bounds 兜底 ----------------
    def _profile_controls(self):
        """当前档案的 controls 字典。"""
        if self.profile is None:
            return {}
        return self.profile.controls or {}

    def _profile_record(self, control_key, sub_key=None):
        """取某控件的档案记录。"""
        controls = self._profile_controls()
        if sub_key is None:
            record = controls.get(control_key)
        else:
            group = controls.get(control_key)
            record = group.get(sub_key) if isinstance(group, dict) else None
        return record if isinstance(record, dict) else None

    def _profile_bounds(self, control_key, sub_key=None):
        """取某控件的档案 bounds。"""
        record = self._profile_record(control_key, sub_key)
        if record is None:
            return None
        bounds = record.get(u"bounds")
        if not bounds or len(bounds) != 4:
            return None
        return tuple(int(v) for v in bounds)

    def _profile_center(self, control_key, sub_key=None):
        """取某控件的档案中心坐标。"""
        record = self._profile_record(control_key, sub_key)
        if record is None:
            return None
        center = record.get(u"center")
        if not center or len(center) != 2:
            return None
        return int(center[0]), int(center[1])

    def _region(self, control_key, legacy_region, sub_key=None):
        """
        实时节点树查询区域：档案 bounds 优先（非 OPPO 机型），
        无档案或字段缺失时退回固定 px 区域。
        区域内扫描的仍是实时节点，不是静态截图。
        """
        return self._profile_bounds(control_key, sub_key) or legacy_region

    def _button_region(self):
        """按钮识别区（档案优先，无档案用固定 px）。"""
        return self._region(u"action_button", BUTTON_REGION_PX)

    def _button_time_hits(self):
        """
        读按钮上的投放时间，返回 ["09:00"] 这样的列表。

        干扰（实拍确认）：按钮上方有一段整段说明文字
        「每日09:00、20:00投放」，其中 "20:00投放" 会被前瞻正则
        SALE_TIME_REGEX 命中，若按"区域包含"扫描就会把 20:00 误当成
        按钮时间，导致后续等错场次。

        处理：
        1) 优先整段精确匹配（Java findExactRegexTexts + 捕获分组）：
           只有按钮那种整段 "09:00投放" 会命中，说明段落不会；
        2) 旧 APK 没有该方法（返回 None）才退回按钮区域扫描
           （区域本身已收窄，且不再做兜底拼接）。
        """
        exact = getattr(self.bridge, "find_exact_regex_texts", None)
        if callable(exact):
            try:
                hits = exact(BUTTON_TIME_EXACT_REGEX)
            except Exception:
                hits = None
            if hits is not None:
                # [] 表示"页面确实没有按钮时间"，不能再退回区域扫描，
                # 否则会读到说明文字里的 20:00
                return [h for h in hits if h]
        return self.bridge.find_regex_in_px_region(
            SALE_TIME_REGEX, self._button_region()
        )

    # ---------------- 按钮颜色状态（不看上下位置） ----------------
    def _button_center(self):
        """按钮中心（档案优先，无档案用 OPPO 固定按钮区中心）"""
        center = self._profile_center(u"action_button")
        if center is not None:
            return center
        left, top, right, bottom = BUTTON_REGION_PX
        return (left + right) // 2, (top + bottom) // 2

    def _button_sample_region(self):
        """
        取色区域：按钮内部左侧竖带（避开中间文字笔画与圆角边框）。
        不同品牌宽高不同，但都来自档案里这颗按钮的 bounds，
        因此与"按钮在说明文字上方还是下方"无关。
        """
        bounds = self._profile_bounds(u"action_button") or BUTTON_REGION_PX
        left, top, right, bottom = [int(v) for v in bounds]
        width = max(1, right - left)
        height = max(1, bottom - top)
        x1 = left + max(6, int(width * 0.06))
        x2 = left + max(12, int(width * 0.20))
        y1 = top + int(height * 0.25)
        y2 = top + int(height * 0.75)
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1, y1, x2, y2)

    def _sample_button_rgb(self):
        """
        非阻塞取色（H4）：缓存命中直接返回；缓存过期则起后台线程采样，
        本拍返回 None——第一击按文字立即点，不被截图拖慢。
        截图只发生在后台线程里，最多等 800ms。
        """
        now = time.monotonic()
        if self._color_cache_at \
                and now - self._color_cache_at < BUTTON_COLOR_CACHE_SECONDS:
            return self._color_cache
        if not self._color_pending:
            self._color_pending = True
            threading.Thread(
                target=self._sample_button_rgb_bg, daemon=True
            ).start()
        return None

    def _sample_button_rgb_bg(self):
        """后台取色线程：采样完写入缓存，不阻塞点击路径。"""
        try:
            sampler = getattr(
                self.bridge, "average_color_in_px_region", None
            )
            region = self._button_sample_region()
            if callable(sampler) and region is not None:
                self._color_cache = sampler(region)
                self._color_cache_at = time.monotonic()
        except Exception:
            pass
        finally:
            self._color_pending = False

    @staticmethod
    def _classify_button_color(rgb):
        """
        按钮填充色 → buy / gray / None（未知）。
        灰：已售罄 / xx:xx投放 / xx:xx备货中 —— 不可点；
        黄橙：立即抢购 —— 可点。
        """
        if rgb is None:
            return None
        red, green, blue = rgb
        if red >= BUTTON_COLOR_BUY_R_MIN \
                and green >= BUTTON_COLOR_BUY_G_MIN \
                and blue <= BUTTON_COLOR_BUY_B_MAX \
                and (red - blue) >= BUTTON_COLOR_BUY_RB_MIN:
            return u"buy"
        if max(rgb) - min(rgb) <= BUTTON_COLOR_GRAY_SPREAD_MAX \
                and BUTTON_COLOR_GRAY_MIN <= red <= BUTTON_COLOR_GRAY_MAX:
            return u"gray"
        return None

    def _button_color_state(self):
        """
        按钮颜色状态（buy/gray/None）；取色是异步的，
        本拍没有缓存时返回 None，调用方按文字立即点击。
        """
        rgb = self._sample_button_rgb()
        state = self._classify_button_color(rgb)
        if state != self._color_state_last:
            self._color_state_last = state
            if rgb is not None:
                self._log(
                    u"按钮取色 RGB=(%d,%d,%d) → %s"
                    % (rgb[0], rgb[1], rgb[2],
                       {u"buy": u"黄/橙，可点",
                        u"gray": u"灰，不可点",
                        None: u"未知，按文字判断"}[state])
                )
        return state

    def _tick_stall(self, dt):
        """
        停滞计数（当前所有调用点已停用，函数保留可单测）。

        多轮次实拍：i茅台 从后台拉回要 10~18 秒加载，这期间页面认不出，
        停滞计数会在"加载中"误判"节点对不上"触发重校，重校又冷启动，
        恶性循环。结论：加载中一律动态等待（等同首轮行为），不再重校；
        各状态的本地恢复（_stuck_recover/限频拉起）继续兜底。
        """
        if dt > FREEZE_JUMP_SECONDS:
            if FREEZE_JUMP_TRIGGERS_RECAL:
                jumps = int(dt / RUNTIME_STALL_RECAL_SECONDS)
                jumps = min(max(1, jumps), STALL_RECAL_AFTER)
                self._stall_count += jumps
                self._log(
                    u"检测到 %.1f 秒跳时，按 %d 次停滞计"
                    % (dt, jumps)
                )
                if self._stall_count >= STALL_RECAL_AFTER:
                    self.needs_recalibration = True
                    self._log(
                        u"跳时后立即重新校准（累计 %d 次）"
                        % self._stall_count
                    )
            else:
                self._stall_seconds = 0.0
                self._stall_count = 0
                self._log(
                    u"检测到 %.1f 秒跳时（疑似冻结），"
                    u"不计入停滞，恢复后重新判定" % dt
                )
            return
        self._stall_seconds += dt
        if self._stall_seconds < RUNTIME_STALL_RECAL_SECONDS:
            return
        self._stall_count += 1
        self._stall_seconds = 0.0
        if self._stall_count < STALL_RECAL_AFTER:
            return
        self.needs_recalibration = True
        self._log(
            u"连续 %d 次 1 秒未推进，判定节点对不上，请求重新校准"
            % self._stall_count
        )

    def _stuck_recover(self, next_state, do_back=True):
        """
        当前状态 3 秒没有推进 → 本地恢复（不等重校）。

        优先「页内切年份刷新」：成功就留在详情页，回 SELECT_QTY 重新确认；
        切年份不可用（档案缺年份格 / 页面卡死点不动）才 back 回列表兜底。
        do_back=False 的调用点在列表侧，不做刷新动作，只换状态。
        """
        if self._state_elapsed < STUCK_RECOVER_SECONDS:
            return False
        self._log(
            u"%.1f 秒没有进展（state=%s），执行本地恢复"
            % (self._state_elapsed, self.state)
        )
        if do_back:
            if self.state in (
                SELECT_YEAR, SELECT_QTY, READ_DETAIL, RAPID_BUY,
            ) and self._switch_year():
                self._stuck_switches += 1
                if self._stuck_switches > STUCK_SWITCH_MAX:
                    self._finish(
                        False,
                        u"页面长时间无法识别（连续切年份 %d 次），结束本场"
                        % self._stuck_switches,
                    )
                    return True
                self._goto(
                    SELECT_QTY,
                    u"超时无进展，切年份刷新后重新确认…",
                )
                return True
            self.bridge.back()
        self._goto(next_state, u"超时无进展，重新进入…")
        return True

    # ---------------- 前台应用判定（桌面/其他 APP 恢复） ----------------
    def _foreground_package(self):
        """前台包名（缓存 0.5 秒，避免每拍都调 JNI）"""
        now = time.monotonic()
        if self._pkg_cache_at and now - self._pkg_cache_at < 0.5:
            return self._pkg_cache
        getter = getattr(self.bridge, "current_package", None)
        if not callable(getter):
            return None
        try:
            package = getter()
        except Exception:
            package = None
        self._pkg_cache = package
        self._pkg_cache_at = now
        return package

    def _ensure_moutai(self, now):
        """
        当前在手机桌面（如误触 Home）或其它 APP 时，把 i茅台 拉回前台。

        防误判（H1）：
        - 白名单包名（自己的进程/systemui/android）一律视为还在 i茅台；
        - RAPID 已点中过按钮（点击落在 i茅台）时不再拉回，防止把
          购买中的页面切走。
        1.5 秒内只拉一次；取不到包名（旧 APK）返回 False，交回文字判断。
        """
        package = self._foreground_package()
        if not package or package == MOUTAI_PACKAGE:
            return False
        if package in IGNORED_FOREGROUND_PACKAGES:
            return False
        if self.state == RAPID_BUY and self._rapid_click_count > 0:
            return False
        last = self._last_launch_at
        if last is not None and (now - last).total_seconds() < 1.5:
            return False
        self._last_launch_at = now
        self._log(u"当前不在 i茅台（前台 %s），拉起 i茅台" % package)
        if callable(self.on_launch_app):
            self.on_launch_app()
        self.status = u"等待 i茅台 回到前台…"
        return True

    # ---------------- 开屏广告 / 活动弹窗自愈 ----------------
    def _screen_size(self):
        """屏幕分辨率（档案指纹优先，取不到按 OPPO 1080x2400 兜底）。"""
        fingerprint = getattr(self.profile, u"fingerprint", None) or {}
        try:
            width = int(fingerprint.get(u"screen_w") or 0)
            height = int(fingerprint.get(u"screen_h") or 0)
        except (TypeError, ValueError):
            width, height = 0, 0
        if width <= 0 or height <= 0:
            width, height = 1080, 2400
        return width, height

    def _tap_ratio(self, ratio, what):
        """按屏幕比例点一下（用于没有可用文字节点的广告按钮/遮罩）。"""
        width, height = self._screen_size()
        x = int(width * ratio[0])
        y = int(height * ratio[1])
        self.bridge.tap_px(x, y, TAP_JITTER_PX)
        self._log(u"%s：按比例点击 (%d, %d)" % (what, x, y))
        return True

    def _dismiss_overlay(self, now):
        """
        开屏广告 / 首页活动弹窗的自愈，返回 True 表示刚做了关闭动作。

        顺序：
          0) 有权限弹窗（摄像头/存储/定位）→ 点「允许」；
          1) 有「跳过」→ 点它；文字节点点不动（0x0 占位）再按比例坐标补一次；
          2) 命中活动弹窗独有的文案 → 点浮层外的遮罩区把它关掉；
          3) 都没有 → 什么都不做，交回上层逻辑。

        为什么必须做：广告/弹窗会让 _current_page() 一直判成 unknown 或
        停在 home，旧逻辑只会「每 3 秒重新拉起一次」，对广告完全无效
        （11-12 实机连续空转 291 次，丢掉整场 20:00）。

        节流与上限：每 OVERLAY_RETRY_SECONDS 最多一次、单场最多
        OVERLAY_MAX_ATTEMPTS 次，避免广告关不掉时变成高频点击死循环。
        """
        if self._overlay_attempts >= OVERLAY_MAX_ATTEMPTS:
            return False
        if self._overlay_next_at is not None and now < self._overlay_next_at:
            return False

        # 0) 首次运行的权限弹窗：真机第一次启动就弹摄像头权限，
        #    不点「允许」会一直卡在 unknown。
        if self._any_text(PERMISSION_PROMPT_TEXTS):
            for text in PERMISSION_ALLOW_TEXTS:
                if not self.bridge.text_exists(text):
                    continue
                self._overlay_attempts += 1
                self._overlay_next_at = now + timedelta(
                    seconds=OVERLAY_RETRY_SECONDS
                )
                if self.bridge.click_text(text):
                    self._log(u"权限弹窗：已点击「%s」" % text)
                    return True
                break

        # 1) 开屏广告：优先文字，其次坐标
        if self._any_text(SPLASH_SKIP_TEXTS):
            for text in SPLASH_SKIP_TEXTS:
                if not self.bridge.text_exists(text):
                    continue
                self._overlay_attempts += 1
                self._overlay_next_at = now + timedelta(
                    seconds=OVERLAY_RETRY_SECONDS
                )
                if self.bridge.click_text(text):
                    self._log(u"识别到「%s」，已跳过开屏广告" % text)
                    return True
                return self._tap_ratio(
                    SPLASH_SKIP_POINT_RATIO,
                    u"「%s」节点点不动，补点跳过" % text,
                )

        # 2) 活动弹窗：点浮层外的遮罩
        if self._any_text(AD_POPUP_TEXTS):
            self._overlay_attempts += 1
            self._overlay_next_at = now + timedelta(
                seconds=OVERLAY_RETRY_SECONDS
            )
            return self._tap_ratio(
                AD_DISMISS_POINT_RATIO,
                u"识别到活动弹窗，点浮层外关闭",
            )
        return False

    # ---------------- 独立节点采样 ----------------
    def _start_screen_sampler(self):
        """仅真机启动单线程采样；旧测试桩继续走直接桥接回退。"""
        if not getattr(self.bridge, "is_android", False):
            return False
        with self._sampler_lock:
            if self._screen_sampler is not None \
                    and self._screen_sampler.is_alive:
                return False
            sampler = ScreenSampler(self.bridge, logger=self.logger)
            self._screen_sampler = sampler
            sampler.start()
            return True

    def stop_screen_sampler(self):
        """取消、重武装和结束时停止旧采样器；可安全重复调用。"""
        with self._sampler_lock:
            sampler = self._screen_sampler
            self._screen_sampler = None
        if sampler is not None:
            sampler.stop()

    def _sync_screen_sampler(self, now):
        """活跃页面采样；IDLE、结束和整点前长等待不空转 dump。"""
        waiting_far = (
            self.state == WAIT_TIME
            and self.session_target is not None
            and now < self.session_target - timedelta(seconds=1.0)
        )
        if self.state in (IDLE, DONE) or waiting_far:
            self.stop_screen_sampler()
        else:
            self._start_screen_sampler()

    def _latest_screen_snapshot(self, max_age=0.20, after_sequence=None,
                                started_after=None):
        """读取新鲜快照，可按序号和 dump 开始时刻排除点击前数据。"""
        sampler = self._screen_sampler
        if sampler is None:
            return None
        snapshot = sampler.latest(max_age=max_age)
        if snapshot is None:
            return None
        if after_sequence is not None \
                and snapshot.sequence <= after_sequence:
            return None
        if started_after is not None \
                and snapshot.started_at <= started_after:
            return None
        return snapshot

    def _latest_sample_sequence(self):
        """点击前记录采样水位；无快照时返回 None。"""
        sampler = self._screen_sampler
        if sampler is None:
            return None
        snapshot = sampler.latest(max_age=None)
        return snapshot.sequence if snapshot is not None else None

    # ---------------- 生命周期 ----------------
    def reset(self, first_target, launch_target=None, time_offset=0.0):
        """武装流程。

        first_target：开售整点（倒计时与抢购以此为准）；
        launch_target：拉起 i茅台 的时刻；不传则按
        MANUAL_LAUNCH_LEAD_SECONDS 在开售前提前拉起（手动定时），
        自启动可显式传入立即拉起的时刻；
        time_offset：服务器时间偏移（秒），见 server_now()。
        """
        self.stop_screen_sampler()
        with self._risk_request_lock:
            self._risk_restart_request = None
        self.time_offset = float(time_offset or 0.0)
        self.first_target = first_target
        if launch_target is None:
            launch_target = first_target - timedelta(
                seconds=MANUAL_LAUNCH_LEAD_SECONDS
            )
        self.launch_target = launch_target
        self.session_target = None
        # 倒计时始终指向开售整点，IDLE 等待期即显示正确剩余时间
        self.display_target = first_target
        self.recorded_pos = None
        self.state = IDLE
        self.status = u"等待启动时刻…"
        self.success = False
        self._heartbeat = 0.0
        self._last_time_hit = None
        self._stable_count = 0
        self._buy_verified = False
        self._soldout_pending = False
        self._stall_seconds = 0.0
        self._stall_count = 0
        self.needs_recalibration = False
        self._rapid_click_count = 0
        self._rapid_wait_left = 0.0
        self._rapid_misses = 0
        self._verify_elapsed = 0.0
        self._soft_hint_count = 0
        self._soft_hint_logged = None
        self._reenter_count = 0
        self._qty_taps = 0
        self._qty_blind_done = False
        self.purchase_quantity = 0
        self._entry_wait = 0.0
        self._rapid_reenter_limit = 0
        self._rapid_reenter_rounds = 0
        self._slot_fast_done = False
        self._detail_enter_elapsed = 0.0
        self._detail_enter_next = 0.0
        self._reenter_next_at = None
        self._color_cache = None
        self._color_cache_at = 0.0
        self._color_pending = False
        self._color_state_last = None
        self._gray_elapsed = 0.0
        self._verify_total = 0.0
        self._entry_ticks = 0
        self._pkg_cache = None
        self._pkg_cache_at = 0.0
        self._last_launch_at = None
        self._nav_click_at = None
        self._read_phase = False
        # 预热：每场只预热一次；预热进行中标记
        self._preheated = False
        # 新一场：允许重新识别一次「页面默认年份」
        self._default_year_refreshed = False
        # 新一场：广告自愈重新计数
        self._overlay_next_at = None
        self._overlay_attempts = 0
        # 新一场：允许重新校准一次服务器时间
        self._last_resync_at = None
        # 新一场：风控计数清零
        self._risk_kills = 0
        # 新一场：按钮状态确认重新计数
        self._buy_confirm_pending = False
        self._buy_confirm_count = 0
        # 新一场：切年份重试标记
        self._pending_switch = False
        self._left_target_year = False
        # 新一场：无进展计数清零
        self._stuck_switches = 0
        self._state_elapsed = 0.0
        self._refresh_phase = None
        self._refresh_wait_left = 0.0
        self._refresh_attempt = 0
        self._refresh_finish_soldout = False
        self._log(
            u"已设置定时，开售时刻 %s，计划拉起时刻 %s"
            % (
                format_datetime_ms(first_target),
                format_time_ms(launch_target),
            )
        )
        if self.time_offset:
            self._log(
                u"时间校准：服务器时间偏移 %+.2f 秒，整点判定按服务器时间"
                % self.time_offset
            )

    def server_now(self):
        """服务器当前时间（手机时间 + 校准偏移）。"""
        return datetime.now() + timedelta(seconds=self.time_offset)

    @property
    def is_done(self):
        """流程是否已结束。"""
        return self.state == DONE

    def _finish(self, success, message):
        """结束流程（成功/售罄/异常统一入口）。"""
        self.stop_screen_sampler()
        self.success = success
        self.state = DONE
        # 复盘用：本场被并发提示挡了多少次
        if self._soft_hint_count:
            message = u"%s（本场出现人数过多提示 %d 次）" % (
                message, self._soft_hint_count
            )
        self.status = message
        self._log(u"流程结束：%s" % message)

    # ---------------- 风控自愈 ----------------
    def request_restart_to_nav(self, reason=u"i茅台 被风控杀掉后重拉"):
        """风控线程只排队恢复请求；重复请求合并，由主循环单写者消费。"""
        with self._risk_request_lock:
            if self._risk_restart_request is not None:
                return False
            self._risk_restart_request = reason
            return True

    def _take_restart_request(self):
        """原子取出一条风控恢复请求，无请求时返回 None。"""
        with self._risk_request_lock:
            reason = self._risk_restart_request
            self._risk_restart_request = None
            return reason

    def force_restart_to_nav(self, reason=u"i茅台 被风控杀掉后重拉"):
        """
        立即应用风控重拉后的 NAV 复位；生产守护线程经 request 排队后主循环
        调用，本公开入口保留给既有同步调用与测试。

        为什么必须强制：被杀后页面状态完全不可知。沿用原来的 READ/RAPID
        会在首页上空等到「3 秒无进展」再慢慢退回来，白丢 6~10 秒；
        整点那一场可能就这么错过了。

        顺带把临时状态清干净（预热/重进/售罄复核/自动重进轮次），
        让重拉后走一遍干净的 i购→经典→商品。
        """
        self._risk_kills += 1
        self._log(
            u"风控重拉（本场第 %d 次）：%s，强制重新导航"
            % (self._risk_kills, reason)
        )
        self._preheated = False
        self._soldout_pending = False
        self._reenter_count = 0
        self._entry_ticks = 0
        self._entry_wait = 0.0
        self._slot_fast_done = False
        self._rapid_click_count = 0
        self._rapid_wait_left = 0.0
        self._rapid_misses = 0
        self._rapid_reenter_rounds = 0
        self._nav_click_at = None
        self._overlay_attempts = 0
        self._overlay_next_at = None
        self._refresh_phase = None
        self._refresh_wait_left = 0.0
        self._refresh_attempt = 0
        self._refresh_finish_soldout = False
        self._goto(NAVIGATE_IGOU, u"风控重拉，重新走 i购→经典→商品…")

    def click_delay(self):
        """
        本次连点间隔。

        被风控杀过就放慢到 RISK_SLOW_CLICK_MIN~MAX：同样一场里，
        宁可少点几次，也别再被判定成脚本。
        """
        if self._risk_kills > 0:
            span = RISK_SLOW_CLICK_MAX - RISK_SLOW_CLICK_MIN
            return RISK_SLOW_CLICK_MIN + random.random() * span
        return rapid_click_delay()

    # ---------------- 主循环 ----------------
    def update(self, dt, now):
        """
        推进状态机一帧。

        计时体系（L1 说明，按"谁先到谁先动"分层）：
        1. _state_elapsed（3 秒）→ _stuck_recover 本地恢复（back/回 NAV）；
        2. _entry_ticks（150 拍 ≈ 3 秒）→ YEAR/QTY 宽限跳过；
        3. _stall_seconds/_stall_count（1 秒 × STALL_RECAL_AFTER 次）
           → 最后兜底：重新校准。
        三层互不重置对方的计数，跳时（dt>2s）只清零停滞计数。
        """
        restart_reason = self._take_restart_request()
        if restart_reason is not None:
            self.force_restart_to_nav(restart_reason)
        self._sync_screen_sampler(now)
        self._state_elapsed += dt
        # 手机桌面/其他 APP（如误触 Home、切到微信）→ 先把 i茅台 拉回前台。
        # 用前台包名判断，比在桌面图标里找 i购/经典 可靠；
        # IDLE 未到点、VERIFY 人工处理时不打扰用户。
        # 注意：这里只"顺手拉起"，不 return——前台包名在部分 ROM 上
        # 可能取到别的窗口（自己的进程/桌面），一旦误判就会把流程
        # 卡在"反复拉起"里。拉完之后继续跑当前状态，页面节点能认
        # 就正常走，认不出再靠 3 秒本地恢复。
        if self.state in (
            NAVIGATE_IGOU, ENTER_PRODUCT, WAIT_DETAIL,
            SELECT_YEAR, SELECT_QTY, REFRESH_YEAR, READ_DETAIL, RAPID_BUY,
        ) or (self.state == WAIT_TIME and now >= self.session_target):
            self._ensure_moutai(now)

        if self.state == IDLE:
            self._update_idle(now)
        elif self.state == NAVIGATE_IGOU:
            self._update_navigate(dt, now)
        elif self.state == ENTER_PRODUCT:
            self._update_enter_product(dt, now)
        elif self.state == WAIT_DETAIL:
            self._update_wait_detail(dt, now)
        elif self.state == SELECT_YEAR:
            self._update_select_year(dt, now)
        elif self.state == SELECT_QTY:
            self._update_select_qty(dt, now)
        elif self.state == REFRESH_YEAR:
            self._update_refresh_year(dt, now)
        elif self.state == READ_DETAIL:
            self._update_read_detail(dt, now)
        elif self.state == RAPID_BUY:
            self._update_rapid_buy(dt, now)
        elif self.state == WAIT_VERIFY:
            self._update_wait_verify(dt, now)
        elif self.state == WAIT_TIME:
            self._update_wait_time(dt, now)

    def _goto(self, state, status):
        """切换状态并重置计时器"""
        self.state = state
        self.status = status
        self._state_elapsed = 0.0
        self._heartbeat = 0.0
        self._last_time_hit = None
        self._stable_count = 0
        # 注意：_buy_verified 表示"这一场已上报成功"，只在 reset()
        # 里清；READ↔RAPID 往返不能清，否则会重复上报扣次。
        self._rapid_click_count = 0
        self._rapid_wait_left = 0.0
        self._rapid_misses = 0
        self._verify_elapsed = 0.0
        self._qty_taps = 0
        if state == SELECT_QTY:
            self._qty_blind_done = False
        self._stall_seconds = 0.0
        self._stall_count = 0
        # 年份、数量各自独立计时 3 秒宽限：年份加载慢不能把数量的
        # 宽限一起吃掉，否则会跳过"改 6 瓶"。
        if state in (SELECT_YEAR, SELECT_QTY, READ_DETAIL):
            self._entry_wait = 0.0
            self._entry_ticks = 0
        if state == WAIT_VERIFY:
            self._verify_total = 0.0
        # 整点快速入页/等详情页：进入新状态时重新计时
        self._slot_fast_done = False
        self._detail_enter_elapsed = 0.0
        self._detail_enter_next = 0.0
        # 注意：_reenter_next_at 不在此重置——重进间隔由 _handle_sale_time
        # 在 _goto 之后设置，跨 WAIT 保留才有意义。
        # 注意：_soldout_pending 不在此重置，售罄复核要跨 ENTER→READ 保留

    def _heartbeat_log(self, dt, message):
        """等待期间按 WAIT_HEARTBEAT 周期记录心跳（附当前页面判定）"""
        self._heartbeat += dt
        if self._heartbeat >= WAIT_HEARTBEAT:
            try:
                page = self._current_page()
            except Exception:
                page = u"?"
            self._log(u"%s（当前页面判定：%s）" % (message, page))
            self._heartbeat = 0.0

    def _product_center(self):
        """整页按完整商品名取中心（兼容全角/半角括号），取不到返回 None"""
        for name in PRODUCT_FULL_TEXTS:
            center = self.bridge.node_center((name,))
            if center is not None:
                return center
        return None

    def _list_ready(self):
        """
        确认当前确实在目标商品列表页，返回商品节点中心，否则 None。
        识别顺序（越靠前越精准）：
        1) 档案 product_card 区域 + 完整商品名：只认校准过的卡位和
           全称，页面别处的「飞天」文字不会干扰；
        2) 整页完整商品名 + 列表标签（全部/经典/精品）：无档案时兜底；
        3) 都没有 → None（不点，等待）。
        「鼓乐飞天」等其它商品同样含「飞天」「%vol」，所以不再用
        两个关键词做商品判定。
        """
        region = self._profile_bounds(u"product_card")
        if region is not None:
            for name in PRODUCT_FULL_TEXTS:
                if self.bridge.text_exists_in_px_region(name, region):
                    center = self._profile_center(u"product_card")
                    if center is not None:
                        return center
        center = self._product_center()
        if center is None:
            return None
        for marker in LIST_MARKER_TEXTS:
            if self.bridge.text_exists(marker):
                return center
        return None

    def _click_product(self):
        """
        点目标商品进详情：档案卡位区域 + 完整名称优先，失败再按全称
        节点点击。
        这里**不做**「飞天」+「%vol」关键词兜底——那会点中
        「鼓乐飞天」等同样含这两个词的其它商品。点不到就返回 False，
        由调用方留在列表页重试。
        """
        region = self._profile_bounds(u"product_card")
        if region is not None:
            for name in PRODUCT_FULL_TEXTS:
                try:
                    if self.bridge.click_text_in_px_region(name, region):
                        return True
                except Exception:
                    pass
        for name in PRODUCT_FULL_TEXTS:
            try:
                if self.bridge.click_text(name):
                    return True
            except Exception:
                pass
        return False

    def _tap_buy(self):
        """
        点「立即抢购/立即购买」：按钮区（档案 action_button）内优先，
        失败退回全页节点点击。返回点中的文字，未点中返回 None。
        """
        region = self._button_region()
        for text in BUY_NOW_TEXTS:
            try:
                if self.bridge.click_text_in_px_region(text, region):
                    return text
            except Exception:
                pass
        for text in BUY_NOW_TEXTS:
            try:
                if self.bridge.click_text(text):
                    return text
            except Exception:
                pass
        return None

    def _tap_plus(self, px, py, count):
        """
        点数量加号 count 次：新 APK 用一次手势派发多点（少 count-1 次
        跨语言往返）；旧 APK/测试桩没有该方法时退回逐个 tap_px。
        单次手势最多 8 个 stroke（Android 上限 10），多出的分批发。
        返回实际点击次数。
        """
        count = int(count)
        if count <= 0:
            return 0
        multi = getattr(self.bridge, "tap_multi_px", None)
        done = 0
        remaining = count
        while remaining > 0:
            chunk = min(remaining, 8)
            used_multi = False
            if callable(multi):
                try:
                    if multi(px, py, chunk, TAP_JITTER_PX):
                        done += chunk
                        remaining -= chunk
                        used_multi = True
                except Exception:
                    multi = None
            if used_multi:
                continue
            for _ in range(chunk):
                try:
                    self.bridge.tap_px(px, py, TAP_JITTER_PX)
                    done += 1
                except Exception:
                    return done
            remaining -= chunk
        return done

    def _any_text(self, texts):
        """
        页面上是否存在给定文字中的任意一个。
        优先用桥接的合并遍历（anyTextExists，一次全树扫描）；
        电脑端/旧 APK 没有该能力时退回逐个 text_exists。
        """
        merged = getattr(self.bridge, "any_text_exists", None)
        if callable(merged):
            try:
                return bool(merged(texts))
            except Exception:
                pass
        for text in texts:
            try:
                if self.bridge.text_exists(text):
                    return True
            except Exception:
                pass
        return False

    def _verify_popup_visible(self):
        """安全组件（填字/点选）验证弹窗是否出现"""
        return self._any_text(VERIFY_POPUP_TEXTS)

    def _order_page_visible(self):
        """界面是否已刷新成订单/支付页（点击被受理的成功证据）"""
        return self._any_text(ORDER_PAGE_TEXTS)

    def _soft_hint_visible(self):
        """是否出现「人数过多」这类并发 Toast（不停止点击，只统计）"""
        return self._any_text(SOFT_HINT_TEXTS)

    def _sold_out_visible(self):
        """
        按钮是否显示售罄。

        先在**按钮区域**内逐词判（精准），区域没命中再整页兜底。
        之所以不能一上来就整页扫：「售罄」只有两个字，而详情页底部会
        推荐其它商品，那些卡片可能自带「售罄」标签，整页扫会误判成
        本场售罄而提前退出。
        """
        for text in SOLD_OUT_TEXTS:
            hit = self._text_in_profile_region(u"action_button", text)
            if hit:
                return True
        return self._any_text(SOLD_OUT_TEXTS)

    def _maybe_resync_time(self, target, now):
        """
        读到投放时间后重新校准服务器时间（NTP/UDP），返回是否真的校准了。

        为什么挑这一刻：整点判定靠 server_now()，而偏移是武装那一刻测的，
        两场之间可能隔几十分钟。读时间时人正在等（离整点还远），一次
        UDP（最坏 3 秒）不占关键路径。

        两道闸：20 秒内不重复（读时间会连续触发）；离目标不足 30 秒不做
        （别把 UDP 的阻塞堵在整点前）。
        """
        if not callable(getattr(self, "on_resync_time", None)):
            return False
        if self._last_resync_at is not None \
                and (now - self._last_resync_at).total_seconds() \
                < RESYNC_MIN_INTERVAL:
            return False
        if (target - now).total_seconds() < RESYNC_MIN_LEAD:
            return False
        self._last_resync_at = now
        try:
            offset = self.on_resync_time()
        except Exception as exc:
            self._log(u"时间重校准失败：%s" % exc)
            return False
        if offset is None:
            return False
        try:
            new_offset = float(offset)
        except (TypeError, ValueError):
            return False
        if abs(new_offset - self.time_offset) >= 0.05:
            self._log(
                u"时间重校准：偏移 %+.2f → %+.2f 秒"
                % (self.time_offset, new_offset)
            )
        self.time_offset = new_offset
        return True

    def _button_time_target(self, hhmm, now):
        """把按钮 HH:MM 落到今天；同场次保留用户设定的秒与毫秒。"""
        hour, minute = (int(v) for v in hhmm.split(u":"))
        target = now.replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        reference = self.first_target
        if reference is not None \
                and (reference.hour, reference.minute) == (hour, minute):
            target = target.replace(
                second=reference.second,
                microsecond=reference.microsecond,
            )
        return target

    def _handle_sale_time(self, hhmm, now):
        """
        读到按钮区开售时间后的统一处理（READ 和 YEAR 预检共用）：
        - 未来时间：替换当前目标，切到邻格年份，在详情页内等到点；
        - 已过但仍在宽限内（默认同一小时）：切年份立即刷新，
          不把本场判成"已过"；
        - 已过且超出宽限：顺延到次日同刻。
        全程**不返回上一层**；切年份失败只记标记，等待期间继续重试。
        返回 True 表示已处理（调用方直接 return）。
        """
        try:
            target = self._button_time_target(hhmm, now)
        except (TypeError, ValueError):
            return False
        # 读到有效时间 = 真实进展，清零「无进展」计数
        self._stuck_switches = 0
        # 读到投放时间：先打一次 UDP 校准本机时间（整点判定靠它），
        # 校准后按新偏移重算 now/target，避免继续用旧偏移差几百毫秒。
        if self._maybe_resync_time(target, now):
            now = self.server_now()
            target = self._button_time_target(hhmm, now)
        # 顺手确认「页面默认选中哪一年」：此刻人就在详情页，且距开售还有
        # 20 秒以上，一次截图不占关键路径。每场会话最多做一次；取不到就
        # 沿用档案/兜底常量，绝不影响本场流程。
        if not self._default_year_refreshed \
                and (target - now).total_seconds() >= 20.0:
            self._refresh_default_year()
        if target <= now:
            late = (now - target).total_seconds()
            if late <= REENTER_GRACE_SECONDS:
                self._reenter_count += 1
                if self._reenter_count % 5 == 1:
                    self._log(
                        u"读到开售时间 %s（已过 %.1f 秒），按钮未刷新，"
                        u"退出重进第 %d 次"
                        % (hhmm, late, self._reenter_count)
                    )
                if not self._switch_year():
                    self._pending_switch = True
                    self._log(
                        u"切年份失败：留在详情页，等待期间继续重试"
                    )
                # 目标仍是本场整点（已过），WAIT 下一拍立即刷新
                self.session_target = target
                self.display_target = target
                self._goto(
                    WAIT_TIME,
                    u"重新进入详情刷新按钮（第 %d 次）…"
                    % self._reenter_count,
                )
                self._reenter_next_at = now + timedelta(
                    seconds=REENTER_MIN_INTERVAL
                )
                return True
            target = target + timedelta(days=1)
            self._log(
                u"读取到开售时间 %s（已过 %.0f 秒），顺延至次日 %s"
                % (hhmm, late, target.strftime(u"%Y-%m-%d %H:%M"))
            )
        else:
            self._reenter_count = 0
            self._log(
                u"读取到开售时间 %s（未来），切到别的年份，等待整点" % hhmm
            )
        if not self._leave_target_year():
            self._pending_switch = True
            self._log(u"切到邻格年份失败：留在详情页，等待期间继续重试")
        self.session_target = target
        self.display_target = target
        self._goto(
            WAIT_TIME,
            u"等待开售 %s" % format_datetime_ms(target),
        )
        return True

    def _text_in_profile_region(self, control_key, text):
        """
        档案里有该控件的独立识别区时，优先在该区域内找文字（读取即可）；
        没有档案/字段缺失/区域没命中都返回 None 或 False，调用方
        一律再全页确认一次——区域只做加速，绝不能因为档案旧了
        就把明明在眼前的页面判成 unknown。
        """
        region = self._profile_bounds(control_key)
        if not region:
            return None
        try:
            return self.bridge.text_exists_in_px_region(text, region)
        except Exception:
            return None

    def _detail_visible(self):
        """详情页判定：优先读档案的「数量」标签区，其次全页找「数量」"""
        if self._text_in_profile_region(u"qty_label", u"数量"):
            return True
        return self.bridge.text_exists(u"数量")

    def _current_page(self):
        """
        任意页面接入：靠通用文字特征判定当前停在 i茅台 的哪个页面，
        全机型通用、不依赖 px。返回 detail/list/igou/home/unknown。
        有档案时优先在各自独立识别区内判断（读取档案参数），
        但区域未命中时一定退回全页文字确认（兜底）。
        列表页必须认到完整商品名：只认「飞天」+「%vol」会把 i购
        「全部」视图里的「鼓乐飞天」也当成目标商品。
        """
        snapshot = self._latest_screen_snapshot()
        if snapshot is not None:
            return snapshot.recognition.page
        if self._detail_visible():
            return u"detail"
        has_jd = self._text_in_profile_region(
            u"jingdian_tab", JINGDIAN_TAB_TEXT
        )
        if not has_jd:
            has_jd = self.bridge.text_exists(JINGDIAN_TAB_TEXT)
        if has_jd and self._product_center() is not None:
            return u"list"
        if has_jd:
            return u"igou"
        on_igou_tab = self._text_in_profile_region(
            u"igou_tab", IGOU_TAB_TEXT
        )
        if not on_igou_tab:
            on_igou_tab = self.bridge.text_exists(IGOU_TAB_TEXT)
        if on_igou_tab:
            return u"home"
        return u"unknown"

    def _recover_if_left_detail(self):
        """
        误触离开详情页（首页/π社区/小茅运/我的 任意 tab，或 i购页）时，
        立刻回 NAV 按 点 i购 → 点经典 → 点商品 的顺序重新进入。
        返回 True 表示已切换状态。
        """
        page = self._current_page()
        if page in (u"home", u"igou"):
            self._log(
                u"已离开详情页（当前在 %s），重新点击 i购/经典 进入"
                % page
            )
            self._goto(NAVIGATE_IGOU, u"误触离开详情，重新导航…")
            return True
        if page == u"list":
            self._log(u"已回到商品列表（可能是误触返回），重新点击商品")
            self._goto(ENTER_PRODUCT, u"回到列表，重新点击商品…")
            return True
        return False

    # ---------------- IDLE ----------------
    def _update_idle(self, now):
        """后台静默等待；到计划拉起时刻才拉起 i茅台并进入页面接入。"""
        if now < self.launch_target:
            self.status = u"等待拉起时刻 %s…" \
                % format_time_ms(self.launch_target)
            return
        # 到点：保证 i茅台 在前台（幂等，已在前台无副作用）
        self._log(u"到达拉起时刻，自行启动 i茅台，识别当前页面")
        if callable(self.on_launch_app):
            self.on_launch_app()
        self._goto(NAVIGATE_IGOU, u"已拉起，识别当前页面…")

    # ---------------- NAVIGATE_IGOU ----------------
    def _update_navigate(self, dt, now):
        """
        任意页面接入：先识别当前停在 i茅台 的哪个页面，再从该页面继续，
        不强制回到起点。每步用节点+区域识别点击，固定坐标仅兜底。
          detail → 直接进年份流程；
          list   → 点飞天进详情；
          igou   → 区域内点经典，等列表；
          home   → 区域内点 i购，等 i购；
          unknown→ 加载中，动态等待，限频拉起重试（不再重校）。
        """
        if not self.bridge.is_connected():
            self._finish(
                False,
                u"无障碍服务未开启，请先到设置中开启后重新定时",
            )
            return

        page = self._current_page()

        if page == u"detail":
            self._log(u"识别到当前已在详情页，直接进入年份/数量流程")
            self._goto(SELECT_YEAR, u"已在详情，识别年份规格…")
            return

        if page == u"list":
            center = self._list_ready()
            if center is not None:
                self.recorded_pos = center
                self._log(
                    u"识别到当前在经典列表，点击目标商品进入，位置 (%d, %d)"
                    % center
                )
                if self._click_product():
                    # 点完必须确认真的到了详情页（「数量」出现）：
                    # 没到就 2 秒内回 NAV 重判，而不是直接进年份、
                    # 然后在列表页上空等触发重校。
                    self._goto(WAIT_DETAIL, u"已点商品，等待详情页…")
                    return
                self.status = u"点击目标商品失败，重试…"
                return
            # 判定在列表但未取到中心，下轮重试（加载中不重校）
            self.status = u"列表确认中…"
            return

        if page == u"igou":
            # 点击冷却（M3）：0.3 秒内不重复点同一个 tab，
            # 防止页面过渡慢时 2~3 次/秒连点
            if self._nav_click_at is not None and (
                    now - self._nav_click_at).total_seconds() \
                    < NAV_CLICK_COOLDOWN_SECONDS:
                self.status = u"已点击经典，等待商品列表…"
                return
            self._nav_click_at = now
            jd_region = self._region(
                u"jingdian_tab", JINGDIAN_TAB_REGION_PX
            )
            self._log(u"识别到当前在 i购，区域内点击「经典」")
            if not self.bridge.click_text_in_px_region(
                JINGDIAN_TAB_TEXT, jd_region
            ):
                # 兜底：区域没命中（档案旧/布局变），全页点一次
                self._log(u"「经典」区域点击失败，改全页文字点击")
                self.bridge.click_text(JINGDIAN_TAB_TEXT)
            # 点完验证：还停在 i购 说明点到了不可点的祖先，补一次全页点击
            time.sleep(0.15)
            if self._current_page() == u"igou":
                self._log(u"点击经典后仍停在 i购，补点一次全页文字")
                self.bridge.click_text(JINGDIAN_TAB_TEXT)
            self.status = u"已点击经典，等待商品列表…"
            return

        if page == u"home":
            # 点击冷却（M3）：同上
            if self._nav_click_at is not None and (
                    now - self._nav_click_at).total_seconds() \
                    < NAV_CLICK_COOLDOWN_SECONDS:
                self.status = u"已点击 i购，等待页面加载…"
                return
            self._nav_click_at = now
            igou_region = self._region(
                u"igou_tab", IGOU_TAB_REGION_PX
            )
            self._log(u"识别到当前在首页，区域内点击「i购」")
            if not self.bridge.click_text_in_px_region(
                IGOU_TAB_TEXT, igou_region
            ):
                # 兜底：区域没命中（档案旧/布局变），全页点一次
                self._log(u"「i购」区域点击失败，改全页文字点击")
                self.bridge.click_text(IGOU_TAB_TEXT)
            # 点完验证：还停在首页说明没点进去。可能是活动弹窗挡住了
            # （节点级点击会命中浮层下方的 i购，但页面不会切），先补点
            # 一次全页文字，仍不动就尝试关掉浮层。
            time.sleep(0.15)
            if self._current_page() == u"home":
                self._log(u"点击 i购 后仍停在首页，补点一次全页文字")
                self.bridge.click_text(IGOU_TAB_TEXT)
                time.sleep(0.15)
                if self._current_page() == u"home":
                    self._dismiss_overlay(now)
            self.status = u"已点击 i购，等待页面加载…"
            return

        # 认不出页面：1 秒后先判是不是开屏广告/活动弹窗遮挡——
        # 关掉就继续等页面出现；关不掉才走「重新拉起」那条路。
        # 拉起对广告完全无效（11-12 实机空转 291 次就是这么来的）。
        if self._state_elapsed >= 1.0 and self._dismiss_overlay(now):
            return

        # unknown：冷启动/加载中，动态等待可识别页面出现；
        # 3 秒还认不出（广告页/登录页/卡住）→ 限频拉起 i茅台 重试
        if self._state_elapsed >= STUCK_RECOVER_SECONDS:
            self._state_elapsed = 0.0
            self._log(u"3 秒未识别到页面，拉起 i茅台 重试")
            if callable(self.on_launch_app):
                self.on_launch_app()
        self._heartbeat_log(
            dt, u"等待 i茅台加载可识别页面（首页/i购/列表/详情）…"
        )
        self.status = u"等待 i茅台页面加载…"


    # ---------------- ENTER_PRODUCT ----------------
    def _update_enter_product(self, dt, now):
        """列表查找商品：商品节点+列表标签双确认才进入（弹窗期有限等待）"""
        if not self.bridge.is_connected():
            self._finish(
                False,
                u"无障碍服务未开启，请先到设置中开启后重新定时",
            )
            return

        # 3 秒还点不进商品（列表未确认/点击失败）→ 回 NAV 重新识别
        if self._stuck_recover(NAVIGATE_IGOU, do_back=False):
            return

        center = self._list_ready()
        if center is not None:
            self.recorded_pos = center
            self._log(
                u"列表确认（完整商品名+列表标签），点击商品进入，"
                u"位置 (%d, %d)" % center
            )
            if self._click_product():
                self._goto(WAIT_DETAIL, u"已点商品，等待详情页…")
                return
            self.status = u"点击目标商品失败，重试…"
            return

        # 未确认在列表：可能弹窗未消失或停在详情页，动态等待（不重校）
        self._heartbeat_log(
            dt, u"未确认在商品列表（弹窗/详情页），继续等待…"
        )
        self.status = u"等待商品列表页…"

    # ---------------- 页面默认年份 ----------------
    def default_year(self):
        """
        详情页「默认选中」的年份——判断要不要点年份格的基准。

        优先用档案里建档时取色识别出来的值（controls['default_year']），
        这样年份换代（2024→2026→…）时自动跟着页面走；旧档案没有这个
        字段才退回 config.DETAIL_DEFAULT_YEAR。
        """
        controls = getattr(self.profile, u"controls", None) or {}
        value = controls.get(u"default_year")
        if value:
            return u"%s" % value
        return DETAIL_DEFAULT_YEAR

    def _refresh_default_year(self):
        """
        在详情页取一次色，重新确认「页面默认选中哪一年」并写回档案。

        只能在非点击关键路径调用（距开售还有 20 秒以上时）：取色要截图，
        耗时 0.3~3 秒。每场会话最多一次；取不到就保持原值。
        """
        if self._default_year_refreshed:
            return False
        self._default_year_refreshed = True
        controls = getattr(self.profile, u"controls", None)
        if not controls:
            return False
        cells = controls.get(u"year_cells")
        if not cells:
            return False
        year = detect_with_bridge(self.bridge, cells, self.logger)
        if not year:
            return False
        if year != controls.get(u"default_year"):
            self._log(
                u"页面默认年份已更新为 %s（原档案：%s）"
                % (year, controls.get(u"default_year") or u"未记录")
            )
        controls[u"default_year"] = year
        return True

    # ---------------- 切年份刷新 ----------------
    def _click_year_cell(self, year):
        """点某个年份格；成功返回 True。"""
        if not year:
            return False
        legacy_region = YEAR_CELL_REGION_PX.get(
            year, YEAR_CELL_REGION_PX.get(YEAR_TARGET_TEXT)
        )
        region = self._region(u"year_cells", legacy_region, sub_key=year)
        try:
            if self.bridge.click_text_in_px_region(year, region):
                return True
        except Exception:
            pass
        try:
            return bool(self.bridge.click_text(year))
        except Exception:
            return False

    def _other_year(self, target):
        """取一个与目标不同的年份：目标年份的下一格，越界绕回第一格。"""
        try:
            choices = [u"%s" % item for item in YEAR_CHOICES]
        except Exception:
            return None
        if not choices:
            return None
        if target not in choices:
            for candidate in choices:
                if candidate != target:
                    return candidate
            return None
        index = choices.index(target)
        for step in range(1, len(choices)):
            candidate = choices[(index + step) % len(choices)]
            if candidate != target:
                return candidate
        return None

    def _switch_year(self, target_year=None, retries=2):
        """
        切年份刷新：先点邻格年份，再点回目标年份。

        这是「页内刷新」——不离开详情页，靠切换 SKU 让页面重新拉数据，
        比「退回列表 → 再点商品 → 等整页重载」快得多（后者 2~6 秒）。

        本版本起**所有等待/复核/重进都用它，不再返回上一层**。
        每次尝试结束都确认仍停在详情页：切飞了说明点错了节点
        （例如点到标题里的年份数字），自动重试。
        """
        target = target_year or self.year_target or YEAR_TARGET_TEXT
        other = self._other_year(target)
        if other is None:
            self._log(u"切年份刷新失败：取不到「另一个年份」")
            return False
        for attempt in range(max(1, int(retries))):
            if not self._click_year_cell(other):
                self._log(
                    u"切年份刷新：点不中 %s（第 %d 次）"
                    % (other, attempt + 1)
                )
            else:
                time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
                if not self._click_year_cell(target):
                    self._log(
                        u"切年份刷新：点不回 %s（第 %d 次）"
                        % (target, attempt + 1)
                    )
                else:
                    time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
                    if self._detail_visible():
                        self._left_target_year = False
                        self._log(
                            u"切年份刷新完成：%s → %s → %s"
                            % (target, other, target)
                        )
                        return True
                    self._log(
                        u"切年份后已不在详情页（第 %d 次）" % (attempt + 1)
                    )
            time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
        return False

    def _leave_target_year(self, retries=2):
        """
        切到邻格年份并【留在那里】——等待期的占位状态。

        与 `_switch_year` 的区别：
          - `_switch_year`   切走再切回，用于「立刻刷新一次」；
          - `_leave_target_year` 只切走，停在邻格上。
        这样到点再点回目标年份才是一次真正的 SKU 切换（=刷新按钮）。
        如果等待期就切回来了，到点再点目标年份是空点，按钮不会刷新。
        """
        target = self.year_target or YEAR_TARGET_TEXT
        other = self._other_year(target)
        if other is None:
            self._log(u"取不到邻格年份，等待期仍停在 %s" % target)
            return False
        for attempt in range(max(1, int(retries))):
            if self._click_year_cell(other):
                time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
                self._left_target_year = True
                self._log(
                    u"已切到邻格年份 %s，等待整点点回 %s" % (other, target)
                )
                return True
            self._log(
                u"切到邻格年份 %s 失败（第 %d 次）" % (other, attempt + 1)
            )
            time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
        return False

    def _refresh_detail_in_place(self, reason):
        """
        启动非阻塞页内刷新；返回 True 只表示子状态机已成功启动。

        邻格→目标年份的点击、SKU 等待和详情确认由 ``REFRESH_YEAR`` 分拍
        完成。成功统一回 SELECT_QTY 复核数量；失败按来源状态返回，售罄
        复核无法完成时沿用原业务口径结束本场。
        """
        if self.state == REFRESH_YEAR:
            return True
        target = self.year_target or YEAR_TARGET_TEXT
        other = self._other_year(target)
        if other is None:
            self._log(u"%s：切年份刷新失败，取不到另一个年份" % reason)
            return False
        self._refresh_origin = self.state
        self._refresh_finish_soldout = (
            reason == u"售罄复核" and self._soldout_pending
        )
        self._refresh_reason = reason
        self._refresh_target = target
        self._refresh_other = other
        self._refresh_attempt = 1
        self._refresh_phase = u"other"
        self._refresh_wait_left = 0.0
        self._goto(REFRESH_YEAR, u"%s：准备切到 %s…" % (reason, other))
        return True

    def _refresh_retry_or_fail(self, detail):
        """当前往返失败：按原逻辑最多两次，间隔由状态机计时。"""
        self._log(
            u"%s（第 %d 次）" % (detail, self._refresh_attempt)
        )
        if self._refresh_attempt < 2:
            self._refresh_attempt += 1
            self._refresh_phase = u"other"
            self._refresh_wait_left = YEAR_SWITCH_SETTLE_SECONDS
            self.status = u"切年份刷新重试…"
            return
        reason = self._refresh_reason
        origin = self._refresh_origin
        finish_soldout = self._refresh_finish_soldout
        self._refresh_phase = None
        self._log(u"%s：切年份刷新失败" % reason)
        if finish_soldout:
            self._finish(
                True,
                u"商品已售罄（切年份不可用，未能二次复核，结束）",
            )
            return
        # 连点刷新失败回 READ；其余状态回到各自来源，不再 back 回列表。
        destination = READ_DETAIL if origin == RAPID_BUY else origin
        self._goto(destination, u"%s：刷新失败，继续识别…" % reason)

    def _update_refresh_year(self, dt, now):
        """推进一次切年份子状态机；本函数不调用 ``time.sleep``。"""
        del now  # 子状态机只消费单调的 dt，不依赖墙钟。
        if self._refresh_phase is None:
            self._goto(READ_DETAIL, u"刷新状态缺失，重新识别按钮…")
            return
        if self._refresh_wait_left > 0.0:
            self._refresh_wait_left -= dt
            if self._refresh_wait_left > 0.0:
                self.status = u"等待 SKU 刷新（第 %d 次）…" \
                    % self._refresh_attempt
                return

        if self._refresh_phase == u"other":
            if self._click_year_cell(self._refresh_other):
                self._refresh_phase = u"target"
                self._refresh_wait_left = YEAR_SWITCH_SETTLE_SECONDS
                self.status = u"已切到 %s，等待 SKU 数据…" \
                    % self._refresh_other
            else:
                self._refresh_retry_or_fail(
                    u"切年份刷新：点不中 %s" % self._refresh_other
                )
            return

        if self._refresh_phase == u"target":
            if self._click_year_cell(self._refresh_target):
                self._refresh_phase = u"confirm"
                self._refresh_wait_left = YEAR_SWITCH_SETTLE_SECONDS
                self.status = u"已点回 %s，确认详情页…" \
                    % self._refresh_target
            else:
                self._refresh_retry_or_fail(
                    u"切年份刷新：点不回 %s" % self._refresh_target
                )
            return

        if self._refresh_phase == u"confirm":
            # 必须直接读取当前详情节点；点击前的快照不能作为切换成功证据。
            if self._detail_visible():
                self._left_target_year = False
                self._log(
                    u"切年份刷新完成：%s → %s → %s"
                    % (self._refresh_target, self._refresh_other,
                       self._refresh_target)
                )
                self._refresh_phase = None
                self._goto(
                    SELECT_QTY,
                    u"%s（切年份刷新）…" % self._refresh_reason,
                )
            else:
                self._refresh_retry_or_fail(u"切年份后已不在详情页")
            return

        self._refresh_retry_or_fail(u"未知刷新阶段 %s" % self._refresh_phase)

    # ---------------- SELECT_YEAR ----------------
    def _update_select_year(self, dt, now):
        """
        进入详情页后第一步：先读按钮区（1 次调用）判断这一页能不能买。
        - 按钮还是「HH:MM投放」→ 不浪费时间选年份/数量，直接退回等待
          （重进刷新按钮，READ 不会再被这些无效页面拖慢）；
        - 按钮是「立即抢购」→ 选年份 → 数量 → 点抢购。
        年份区未渲染就动态等待；页面改版时按钮已渲染且等满宽限才放行。
        """
        if not self.bridge.is_connected():
            self._finish(
                False,
                u"无障碍服务未开启，请先到设置中开启后重新定时",
            )
            return

        # 0) 预检按钮区：仍是投放时间就直接退回，不选年份/数量
        hits = self._button_time_hits()
        if hits:
            self._log(
                u"详情页按钮仍为 %s，不选年份/数量，直接退回等待"
                % hits[0]
            )
            self._handle_sale_time(hits[0], now)
            return

        year = self.year_target or YEAR_TARGET_TEXT
        # 详情页每次进入都会重置回它自己的默认年份（档案里取色识别得到）：
        # 目标与它一致就不点年份格，直接进数量；不一致就必须点对应格，
        # 否则下的是另一年的货。
        page_default = self.default_year()
        if year == page_default:
            self._log(
                u"详情页默认已是 %s，无需点击年份" % year
            )
            self._goto(SELECT_QTY, u"年份默认%s，修改数量…" % year)
            return
        self._log(
            u"目标年份 %s 与页面默认 %s 不同，点击年份格"
            % (year, page_default)
        )
        # UI 选了未知年份时退回默认年份的识别框；
        # 档案年份格 bounds 优先，无档案退回固定 px
        legacy_region = YEAR_CELL_REGION_PX.get(
            year, YEAR_CELL_REGION_PX[YEAR_TARGET_TEXT]
        )
        region = self._region(u"year_cells", legacy_region, sub_key=year)

        # 1) 直接点该年份格：成功即进入数量修改（省掉一次存在性查询）
        if self.bridge.click_text_in_px_region(year, region):
            self._log(
                u"详情页识别到年份规格「%s」，点击选择年份" % year
            )
            self._goto(SELECT_QTY, u"已选择年份%s，修改数量…" % year)
            return

        # 2) 兜底：年份区域缺失但抢购按钮已渲染，
        #    仍尝试数量修改（数量状态有自己的兜底），再识别按钮
        button_region = self._button_region()
        button_ready = bool(self._button_time_hits())
        for texts in (BUY_NOW_TEXTS, SOLD_OUT_TEXTS):
            for t in texts:
                if self.bridge.text_exists_in_px_region(
                    t, button_region
                ):
                    button_ready = True
                    break
        # 2) 兜底：按钮已渲染且实际执行满宽限拍数（页面确实改版），
        #    才放行；宽限内即使按钮先出现也坚持等年份，防止跳过
        if button_ready and self._entry_ticks >= ENTRY_CONTROL_GRACE_TICKS:
            self._log(
                u"等待 %d 拍（约 %.1f 秒）仍无年份规格区域，按钮已出现，"
                u"跳过年份尝试数量修改"
                % (self._entry_ticks, self._entry_wait)
            )
            self._goto(SELECT_QTY, u"跳过年份，修改数量…")
            return

        # 3) 详情页加载中（含按钮先渲染但宽限未到）：动态等待
        self._entry_wait += dt
        self._entry_ticks += 1
        if self._entry_ticks % 50 == 0 and self._recover_if_left_detail():
            return
        if self._stuck_recover(ENTER_PRODUCT):
            return
        self._heartbeat_log(
            dt,
            u"等待详情页年份规格区域渲染（年份「%s」）…" % year,
        )
        self.status = u"等待详情页年份规格区域…"

    # ---------------- SELECT_QTY ----------------
    def _button_ready(self):
        """抢购按钮区是否已出现可识别内容（时间/立即抢购/售罄）"""
        if self._button_time_hits():
            return True
        region = self._button_region()
        for texts in (BUY_NOW_TEXTS, SOLD_OUT_TEXTS):
            for t in texts:
                if self.bridge.text_exists_in_px_region(t, region):
                    return True
        return False

    def _update_select_qty(self, dt, now):
        """
        年份确认后修改数量：读数量数字框（默认 2 瓶），点加号改为
        目标数量 QTY_TARGET（6 瓶）。
        - 读到 N<6：同一拍内连点 (6-N) 次加号（固定坐标，带抖动），
          下一拍复核数字；仍没到目标继续补点，累计上限 QTY_MAX_TAPS；
        - 读到 N>=6：放行到按钮识别；
        - 读不到数量（页面改版）：按钮已渲染就放行，否则动态等待。
        """
        if not self.bridge.is_connected():
            self._finish(
                False,
                u"无障碍服务未开启，请先到设置中开启后重新定时",
            )
            return

        value_region = self._region(
            u"qty_value", QTY_VALUE_REGION_PX
        )
        hits = self.bridge.find_regex_in_px_region(
            QTY_REGEX, value_region
        )
        # 兜底：档案数量区没读到数字时，用「数量」标签同一行的右侧带
        # 再读一次（防止旧档案的 qty_value 区域偏了）
        if not hits:
            label = self._profile_bounds(u"qty_label")
            if label and len(label) == 4:
                band = (label[2], label[1] - 10, 100000, label[3] + 10)
                hits = self.bridge.find_regex_in_px_region(
                    QTY_REGEX, band
                )
        value = None
        if hits:
            try:
                value = int(hits[0])
            except (ValueError, TypeError):
                value = None

        if value is not None:
            # 保存本拍真实读数；只有后续复核达标才会进入购买状态。
            self.purchase_quantity = max(0, value)
            if value >= QTY_TARGET:
                self._log(
                    u"数量已为 %d 瓶，开始识别抢购按钮" % value
                )
                self._goto(READ_DETAIL, u"数量%d瓶，识别抢购按钮…" % value)
                return
            need = QTY_TARGET - value
            if self._qty_taps >= QTY_MAX_TAPS:
                self._log(
                    u"数量加号点击已达 %d 次上限（当前 %d 瓶），"
                    u"跳过数量直接识别按钮"
                    % (QTY_MAX_TAPS, value)
                )
                self._goto(READ_DETAIL, u"数量修改异常，识别抢购按钮…")
                return
            # 同一拍内连续点完需要的次数（加号节点无文字）：
            # 档案加号中心优先；没有档案时按"数字框右侧"推算加号，
            # 最后才退回 OPPO 固定中心（换机型时固定 px 不通用）。
            # 一次手势派发多点（新 APK），旧 APK 自动退回逐个点击。
            plus_center = self._profile_center(u"qty_plus")
            if plus_center is None:
                box = self._profile_bounds(u"qty_value") \
                    or QTY_VALUE_REGION_PX
                plus_center = (
                    int(box[2]) + 30,
                    (int(box[1]) + int(box[3])) // 2,
                )
            px, py = plus_center
            need = min(need, QTY_MAX_TAPS - self._qty_taps)
            done = self._tap_plus(px, py, need)
            self._qty_taps += done
            self._log(
                u"当前数量 %d 瓶，连续点击加号 %d 次（累计 %d 次），"
                u"改为 %d 瓶"
                % (value, done, self._qty_taps, QTY_TARGET)
            )
            self.status = u"修改数量 %d→%d…" % (value, QTY_TARGET)
            return

        # 读不到数字但档案里采到了加号区域：盲点 4 次（默认 2→6）
        # 后下一拍复核；只盲点一次，避免把数量加爆。
        plus_center = self._profile_center(u"qty_plus")
        if plus_center is not None and not self._qty_blind_done:
            self._qty_blind_done = True
            self._log(
                u"数量数字读不到，按档案加号盲点 %d 次（默认 2→%d）"
                % (QTY_TARGET - 2, QTY_TARGET)
            )
            self._tap_plus(plus_center[0], plus_center[1], QTY_TARGET - 2)
            self.status = u"数量盲点后复核…"
            return

        # 读不到数量：按钮已渲染且实际执行满宽限拍数（页面改版）才放行；
        # 宽限内坚持等数量控件，保证正常加载时一定改 6 瓶。
        # 用拍数而不是墙钟：后台被冻结时墙钟会跳几十秒，不能因此跳过改数量。
        if self._button_ready() \
                and self._entry_ticks >= ENTRY_CONTROL_GRACE_TICKS:
            self._log(
                u"等待 %d 拍（约 %.1f 秒）仍无数量控件，按钮已出现，"
                u"直接识别按钮" % (self._entry_ticks, self._entry_wait)
            )
            self._goto(READ_DETAIL, u"跳过数量，识别抢购按钮…")
            return
        self._entry_wait += dt
        self._entry_ticks += 1
        if self._entry_ticks % 50 == 0 and self._recover_if_left_detail():
            return
        if self._stuck_recover(ENTER_PRODUCT):
            return
        self._heartbeat_log(
            dt, u"等待详情页数量区域渲染…"
        )
        self.status = u"等待详情页数量区域…"

    # ---------------- READ_DETAIL ----------------
    def _update_read_detail(self, dt, now):
        """
        详情页按钮判定（按颜色 + 文字，不看上下位置）：
        - 灰色按钮（已售罄 / xx:xx投放 / xx:xx备货中）→ 不点；
        - 黄/橙色按钮（立即抢购）→ 点；
        - 取不到颜色（旧 APK/低版本）→ 退回纯文字判断。

        扫描减负：每拍必查「立即抢购」（关键路径）；
        「已售罄」与「投放时间」分拍轮流查——每拍从 3 次全树扫描
        降到 2 次，按钮变黄到第一击的发现延迟约减半。
        """
        self._read_phase = not self._read_phase
        snapshot = self._latest_screen_snapshot()
        recognition = snapshot.recognition if snapshot is not None else None
        buy_visible = (
            recognition.buy_text is not None
            if recognition is not None else self._any_text(BUY_NOW_TEXTS)
        )
        color = self._button_color_state() if buy_visible else None

        # 1) 可点：按钮文字是立即抢购，且颜色不是灰
        if buy_visible and color != u"gray":
            # 刚点回目标年份时，SKU 可能还在半刷新：连读两次都是可点才动手
            if self._buy_confirm_pending:
                self._buy_confirm_count += 1
                self.status = (
                    u"确认按钮状态 %d/2…" % self._buy_confirm_count
                )
                if self._buy_confirm_count < 2:
                    return
                self._buy_confirm_pending = False
                self._buy_confirm_count = 0
                self._log(u"按钮状态连读两次均可点，开始点击")
            # 能点到按钮 = 真实进展，清零「无进展」计数
            self._stuck_switches = 0
            hit = self._tap_buy()
            if hit is None and color == u"buy":
                center = self._button_center()
                if center is not None:
                    self._log(
                        u"文字未识别但按钮为黄/橙色，按按钮中心兜底点击"
                    )
                    self.bridge.tap_px(
                        center[0], center[1], TAP_JITTER_PX
                    )
                    hit = u"按钮中心"
            if hit is not None:
                self._gray_elapsed = 0.0
                self._log(u"识别到「%s」，立即点击购买" % hit)
                self._soldout_pending = False
                self._goto(
                    RAPID_BUY,
                    u"已点击购买，进入连点模式…",
                )
                # 第一下已在 READ 点出，下一次点击前先等一个
                # 独立随机的 0.00~0.09 秒
                self._rapid_wait_left = self.click_delay()
                # 本轮连点达到该随机次数后自动 back 重进刷新
                self._rapid_reenter_limit = rapid_reenter_count()
                self._log(
                    u"本轮自动重进阈值：连点 %d 次后切年份刷新"
                    % self._rapid_reenter_limit
                )
                return

        # 1b) 文字是立即抢购但按钮还是灰的（禁用态）：不点，等它变黄。
        #     持续灰色超过阈值说明这次加载没刷新，切年份刷新。
        if buy_visible and color == u"gray":
            self._gray_elapsed += dt
            if self._gray_elapsed >= BUTTON_GRAY_REENTER_SECONDS:
                self._gray_elapsed = 0.0
                self._log(
                    u"按钮持续灰色 %.1f 秒仍未变黄，切年份刷新"
                    % BUTTON_GRAY_REENTER_SECONDS
                )
                self._refresh_detail_in_place(u"按钮持续灰色")
                return
            self._heartbeat_log(
                dt, u"按钮为灰色（未开售/未刷新），等待变黄…"
            )
            self.status = u"按钮灰色，等待变黄…"
            return

        self._gray_elapsed = 0.0

        # 2) 已售罄：需二次确认——先切年份刷新，
        #    再次读到的按钮仍为售罄才结束（防 H5 缓存旧状态误判）。
        #    合并一次遍历（L2）+ 分拍检查（减负：单数拍查售罄）
        sold_out = False
        if recognition is not None:
            sold_out = recognition.sold_out
        elif self._read_phase:
            sold_out = self._sold_out_visible()
        if sold_out:
            if self._soldout_pending:
                self._log(
                    u"二次确认仍为「已售罄」，结束启动器"
                )
                self._finish(True, u"商品已售罄（二次确认），启动器结束")
                return
            self._soldout_pending = True
            self._log(
                u"首次识别到「已售罄」，切年份刷新后复核"
            )
            if not self._refresh_detail_in_place(u"售罄复核"):
                self._finish(
                    True,
                    u"商品已售罄（切年份不可用，未能二次复核，结束）",
                )
            return

        # 3) 开售时间（整段精确匹配，排除按钮上方的说明文字）
        #    分拍检查（减负：双数拍查时间）；连续 N 次读数一致即采信
        hits = []
        if recognition is not None:
            if recognition.sale_time:
                hits = [recognition.sale_time]
        elif not self._read_phase:
            hits = self._button_time_hits()
        if hits:
            hhmm = hits[0]
            # 动态稳定判断：不设固定等待，连续 N 次读数一致即采信；
            # 期间数值一旦变化立即重新计数
            if hhmm == self._last_time_hit:
                self._stable_count += 1
            else:
                self._last_time_hit = hhmm
                self._stable_count = 1
            if self._stable_count < STABLE_READ_COUNT:
                self.status = u"等待详情页时间稳定…"
                return
            # 读到有效时间，说明未售罄，撤销售罄复核标记
            self._soldout_pending = False
            self._handle_sale_time(hhmm, now)
            return

        # 4) 按钮尚未刷新/弹窗遮挡：不中止、不返回，无限等待，
        #    每 5 秒记心跳；按钮一出现立即处理（识别在 1 秒内）。
        #    但若用户误触离开了详情页（首页/社区/小茅运/我的 任意 tab），
        #    立即回 NAV 点 i购 → 经典 → 商品，而不是在别的页面空等。
        self._entry_ticks += 1
        if self._entry_ticks % 20 == 0 and self._recover_if_left_detail():
            return
        if self._stuck_recover(ENTER_PRODUCT):
            return
        self._heartbeat_log(
            dt,
            u"详情页等待按钮刷新/弹窗消失（不做任何点击）…",
        )
        self.status = u"详情页等待按钮刷新…"

    # ---------------- RAPID_BUY ----------------
    def _update_rapid_buy(self, dt, now):
        """
        抢购连点（严格 0.00~0.09 秒间隔，无轮次、无连击）：
        - 每点一次「立即抢购/立即购买」，就重新随机 0.00~0.09 秒
          （两位数字各自 0-9）再点下一次；
        - 等待期间只做倒计时，不做任何节点扫描，保证间隔不被 JNI
          耗时吃掉；
        - 每次点完立刻判两类界面变化（各一次合并遍历）：
          a) 安全组件（填字/点选）验证弹窗 → 立即停止点击，
             转 WAIT_VERIFY 等待人工验证，期间绝不再点任何按钮；
          b) 界面刷新成订单/支付页 → 抢购成功，上报后结束；
        - 识别到「已售罄」→ 切年份刷新后二次复核（唯一正常退出）。
        """
        if not self.bridge.is_connected():
            self._finish(
                False, u"无障碍服务未开启，请先到设置中开启后重新定时"
            )
            return

        # 1) 还没到下一次点击时刻：纯等待，不扫描
        if self._rapid_wait_left > 0.0:
            self._rapid_wait_left -= dt
            if self._rapid_wait_left > 0.0:
                self.status = (
                    u"连点等待中（已点 %d 次，剩 %.2f 秒）…"
                    % (self._rapid_click_count,
                       max(0.0, self._rapid_wait_left))
                )
                return

        # 3) 点一次（按钮区优先，失败退回全页节点点击）。
        # 点击后的弹窗/订单判断只接受「点击结束后才开始 dump」的快照；
        # 本拍若尚未采到，立即回退直接桥接，绝不拿点击前页面停手。
        sample_sequence = self._latest_sample_sequence()
        hit = self._tap_buy()
        clicked = hit is not None
        clicked_at = time.monotonic() if clicked else None
        snapshot = self._latest_screen_snapshot(
            after_sequence=sample_sequence if clicked else None,
            started_after=clicked_at,
        )
        recognition = snapshot.recognition if snapshot is not None else None

        # 3b) 售罄检查：点不中时必查（按钮文字消失）；点位正常时
        #     每 5 次点击才查一次，且合并一次遍历（L2）。
        if not clicked or self._rapid_click_count % 5 == 0:
            sold_out = (
                recognition.sold_out
                if recognition is not None else self._sold_out_visible()
            )
            if sold_out:
                self._soldout_pending = True
                self._log(
                    u"识别到「已售罄」，停止连点，"
                    u"切年份刷新后复核"
                )
                if not self._refresh_detail_in_place(u"售罄复核"):
                    self._finish(
                        True,
                        u"商品已售罄（切年份不可用，未能二次复核，结束）",
                    )
                return

        if clicked:
            self._rapid_click_count += 1
            if self._rapid_click_count == 1:
                self._log(
                    u"连点模式：每点一次后随机等 0.00~0.09 秒"
                    u"（X 各自 0-9）再点下一次，点击「%s」" % hit
                )
            elif self._rapid_click_count % 20 == 0:
                self._log(
                    u"连点中：已点击「立即抢购」%d 次"
                    % self._rapid_click_count
                )

        # 4) 点完立刻判界面变化：订单/支付页 → 成功（只上报不操作）
        order_page = (
            recognition.order_page
            if recognition is not None else self._order_page_visible()
        )
        if order_page:
            self._on_order_page()
            return

        # 5) 安全组件验证弹窗 → 立即停手等待人工验证
        verify_popup = (
            recognition.verify_popup
            if recognition is not None else self._verify_popup_visible()
        )
        if verify_popup:
            self._log(
                u"出现安全组件验证弹窗，立即停止点击，等待人工验证"
            )
            self._verify_elapsed = 0.0
            self._goto(WAIT_VERIFY, u"安全验证弹窗，等待人工处理…")
            return

        # 6) 并发提示（人数过多 Toast）：页面不变，继续点，只统计+节流日志。
        #    每 SOFT_HINT_CHECK_EVERY 次点击才多付一次全树扫描。
        soft_hint = False
        if clicked and self._rapid_click_count % SOFT_HINT_CHECK_EVERY == 0:
            soft_hint = (
                recognition.soft_hint
                if recognition is not None else self._soft_hint_visible()
            )
        if soft_hint:
            self._soft_hint_count += 1
            last = self._soft_hint_logged
            if last is None or (now - last).total_seconds() \
                    >= SOFT_HINT_LOG_INTERVAL:
                self._soft_hint_logged = now
                self._log(
                    u"出现「人数过多」类提示（第 %d 次），"
                    u"继续按 0.00~0.09 秒间隔点击" % self._soft_hint_count
                )

        # 7) 没点中：连续多次说明页面已变，回详情重新识别
        if not clicked:
            self._rapid_misses += 1
            if self._rapid_misses >= 3:
                self._log(
                    u"连续 %d 次未点到买入按钮，回详情重新识别"
                    % self._rapid_misses
                )
                self._goto(READ_DETAIL, u"重新识别买入按钮…")
                return
        else:
            self._rapid_misses = 0

        # 7.5) 页内刷新：成功点击达到随机阈值后，切年份往返刷新按钮
        #      （不离开详情页）。订单页/验证弹窗/售罄已在前面优先处理，
        #      这里只处理"页面无变化"的情况。
        if clicked and self._rapid_reenter_limit > 0 \
                and self._rapid_click_count >= self._rapid_reenter_limit:
            if self._rapid_reenter_rounds < RAPID_REENTER_MAX_ROUNDS:
                self._rapid_reenter_rounds += 1
                self._log(
                    u"已连点 %d 次（阈值 %d），切年份刷新后继续"
                    u"详情刷新（第 %d 轮）"
                    % (self._rapid_click_count,
                       self._rapid_reenter_limit,
                       self._rapid_reenter_rounds)
                )
                if not self._refresh_detail_in_place(u"连点达阈值，刷新 SKU"):
                    self._goto(READ_DETAIL, u"刷新失败，继续识别按钮…")
                return
            self._log(
                u"自动重进已达 %d 轮上限，停止重进继续连点"
                % RAPID_REENTER_MAX_ROUNDS
            )

        # 8) 安排下一次点击的独立随机间隔
        self._rapid_wait_left = self.click_delay()
        self.status = (
            u"已点 %d 次，%.2f 秒后点下一次…"
            % (self._rapid_click_count, self._rapid_wait_left)
        )

    def _read_order_quantity(self):
        """成功时额外 dump 一次订单页，只读成交瓶数，不执行点击。"""
        try:
            raw_nodes = self.bridge.dump_nodes()
        except Exception:
            return 0
        if not raw_nodes:
            return 0
        try:
            return order_quantity_from_nodes(freeze_nodes(raw_nodes))
        except Exception:
            return 0

    def _on_order_page(self):
        """
        界面已刷新成订单/支付页（A 方案）：只上报记录，不做任何点击。
        同一场只上报一次，避免 READ↔RAPID 往返重复扣次。
        """
        if not self._buy_verified:
            self._buy_verified = True
            self._log(
                u"界面已刷新为订单/支付页，判定抢购成功，仅上报不操作"
            )
            order_quantity = self._read_order_quantity()
            if order_quantity > 0:
                self.purchase_quantity = order_quantity
                self._log(u"订单页实际成交瓶数：%d 瓶" % order_quantity)
            elif self.purchase_quantity > 0:
                self._log(
                    u"订单页瓶数未明确识别，回退详情页读数：%d 瓶"
                    % self.purchase_quantity
                )
            else:
                self._log(u"订单页和详情页均未识别瓶数，上报瓶数未知")
            if callable(getattr(self, "on_popup_success", None)):
                try:
                    self.on_popup_success()
                except Exception:
                    pass
        self._finish(True, u"已进入订单/支付页，请手动完成支付")

    # ---------------- WAIT_VERIFY ----------------
    def _update_wait_verify(self, dt, now):
        """
        安全组件（填字/点选）验证弹窗等待态：
        - 只观察，绝不点击（人工去完成验证）；
        - 每 VERIFY_POLL_INTERVAL 秒判一次：
          订单/支付页出现 → 上报成功，结束流程；
          验证弹窗消失且回到详情页 → 人工已关闭/完成，继续连点。
        """
        if not self.bridge.is_connected():
            self._finish(
                False, u"无障碍服务未开启，请先到设置中开启后重新定时"
            )
            return

        self._verify_elapsed += dt
        self._verify_total += dt
        if self._verify_elapsed < VERIFY_POLL_INTERVAL:
            self.status = u"等待人工完成安全验证…"
            return
        self._verify_elapsed = 0.0

        # 弹窗长时间无人处理：不能永远停在这里（会挡住后续场次），
        # 超时后切年份刷新（仍停在详情页，不返回上一层）。
        if self._verify_total >= VERIFY_TIMEOUT_SECONDS:
            self._log(
                u"安全验证弹窗持续 %.0f 秒未处理，切年份刷新"
                % self._verify_total
            )
            self._verify_total = 0.0
            self._refresh_detail_in_place(u"验证超时")
            return

        if self._order_page_visible():
            self._on_order_page()
            return

        if not self._verify_popup_visible() \
                and self.bridge.text_exists(u"数量"):
            self._log(u"验证弹窗已关闭，回到详情页，继续连点")
            self._rapid_wait_left = 0.0
            self._goto(RAPID_BUY, u"继续连点抢购…")
            return

        self.status = u"等待人工完成安全验证…"

    # ---------------- WAIT_TIME ----------------
    def _update_wait_time(self, dt, now):
        """列表等待开售整点。

        到点先保证 i茅台 在前台（等待期可能被回收/切走），再识别当前
        页面、节点确认进入：detail 直接走年份；list 节点点飞天（固定
        坐标仅兜底）；igou/home 交 NAV 快速接入；unknown 先拉起。
        每轮重新判定，天然重试，不盲目 goto。
        """
        # 预热：距开售 45~90 秒之间切一次年份，让 H5 先把该 SKU 的数据
        # 拉一遍（v1.8.2 起不再离开详情页）。每场只预热一次。
        if not self._preheated:
            remaining = (self.session_target - now).total_seconds()
            if PREHEAT_MIN_LEAD_SECONDS <= remaining <= PREHEAT_LEAD_SECONDS:
                self._preheated = True
                self._log(
                    u"距开售 %.0f 秒，先切一次年份预热 SKU…" % remaining
                )
                # 新模型不离开详情页：预热改成页内切到邻格年份，
                # 让 H5 把 SKU 数据先拉一遍；已经切过去了就跳过。
                if not self._left_target_year:
                    self._leave_target_year()
                return

        # 等待期间补做「切到邻格年份」：切失败也不返回上一层，只重试。
        # 5 秒一次，避免把等待期变成高频点击。
        if self._pending_switch and now < self.session_target:
            if self._reenter_next_at is None or now >= self._reenter_next_at:
                if self._leave_target_year():
                    self._pending_switch = False
                else:
                    self._reenter_next_at = now + timedelta(seconds=5.0)
            self.status = (
                u"等待开售整点 %s…"
                % format_time_ms(self.session_target)
            )
            return

        if now < self.session_target:
            self.status = u"等待开售整点 %s…" \
                % format_time_ms(self.session_target)
            return

        # 重进节流：两次刷新重进之间至少间隔 REENTER_MIN_INTERVAL
        if self._reenter_next_at is not None:
            if now < self._reenter_next_at:
                self.status = (
                    u"等待重进刷新（还剩 %.1f 秒）…"
                    % (self._reenter_next_at - now).total_seconds()
                )
                return
            self._reenter_next_at = None

        # 整点快速入页：不在详情页时，直接按完整商品名点一次
        # （1~2 次调用），不再做整页扫描；点中后只等「数量」出现。
        # 每个 WAIT 周期只尝试一次，失败再退回下面的页面判定。
        if not self._slot_fast_done:
            self._slot_fast_done = True
            if not self.bridge.text_exists(u"数量") \
                    and self._click_product():
                self._log(
                    u"开售整点到达，直接点击目标商品进入详情"
                    u"（零扫描，跳过页面判定）"
                )
                self._goto(WAIT_DETAIL, u"整点已到，等待详情页…")
                return

        page = self._current_page()

        if page == u"unknown":
            # 认不出页面（登录页/开屏广告/加载中）：限频拉起，
            # 每 1.5 秒最多一次；加载中等同首轮行为，不触发重校。
            last = self._last_launch_at
            if last is None or (now - last).total_seconds() >= 1.5:
                self._last_launch_at = now
                self._log(u"开售整点到达但页面不可识别，拉起 i茅台 并等待接入")
                if callable(self.on_launch_app):
                    self.on_launch_app()
            self.status = u"整点已到，等待 i茅台 页面…"
            return

        if page == u"detail":
            # 新模型：等待期一直停在详情页（用邻格年份占位）。
            # 到点把目标年份点回来，SKU 重新拉取 → 按钮刷新成「立即购买」。
            target_year = self.year_target or YEAR_TARGET_TEXT
            if self._pending_switch:
                # 等待期没切成功（还停在目标年份上）：整轮切一次触发刷新
                if self._switch_year():
                    self._pending_switch = False
                    self._log(
                        u"开售整点到达，补切年份刷新完成，确认数量"
                    )
                    self._goto(
                        SELECT_QTY, u"整点已到，切年份刷新后确认数量…"
                    )
                    self._buy_confirm_pending = True
                    self._buy_confirm_count = 0
                    return
            if self._click_year_cell(target_year):
                # 点回目标年份 = 一次真正的 SKU 切换，按钮随之刷新
                self._left_target_year = False
                self._log(
                    u"开售整点到达，点回目标年份 %s 刷新 SKU" % target_year
                )
                self._goto(SELECT_QTY, u"整点已到，点回年份并确认数量…")
                # SKU 刚切回来，按钮可能处于半刷新状态：连读两次再点
                self._buy_confirm_pending = True
                self._buy_confirm_count = 0
                return
            self._log(u"点不回目标年份，按当前页继续识别")
            self._goto(SELECT_YEAR, u"整点已在详情，识别年份规格…")
            return

        if page == u"list":
            center = self._list_ready()
            if center is None:
                # 列表未确认，下轮重试，不盲目点击（不重校）
                self.status = u"整点列表确认中…"
                return
            self.recorded_pos = center
            # 目标商品优先（档案卡位+全称），失败再按坐标兜底
            if self._click_product():
                self._log(
                    u"开售整点到达，节点点击目标商品进入，位置 (%d, %d)"
                    % center
                )
            elif self.recorded_pos is not None:
                # 节点失败：固定坐标兜底
                x, y = self.recorded_pos
                self._log(
                    u"节点点击失败，固定坐标兜底 tap (%d, %d)" % (x, y)
                )
                self.bridge.tap_px(x, y, TAP_JITTER_PX)
            self._goto(WAIT_DETAIL, u"整点已点商品，等待详情页…")
            return

        # igou/home：到点仍停在浅层，交 NAV 从当前页快速接入
        self._log(u"开售整点到达，当前在 %s，快速接入" % page)
        self._goto(NAVIGATE_IGOU, u"整点已到，快速接入…")

    # ---------------- WAIT_DETAIL ----------------
    def _update_wait_detail(self, dt, now):
        """
        整点快速入页后：等详情页渲染。
        只查「数量」是否出现（1 次调用），每 DETAIL_ENTER_POLL 秒查一次；
        超时先看按钮是否已渲染——渲染了就按详情页继续（YEAR 会预检按钮，
        不会误点）；按钮也没有才退回页面识别，避免点空后卡死。
        """
        if not self.bridge.is_connected():
            self._finish(
                False, u"无障碍服务未开启，请先到设置中开启后重新定时"
            )
            return

        self._detail_enter_elapsed += dt
        if self._detail_enter_next > 0.0:
            self._detail_enter_next -= dt
            self.status = u"等待详情页加载…"
            return
        self._detail_enter_next = DETAIL_ENTER_POLL

        if self.bridge.text_exists(u"数量"):
            self._log(u"已进入详情页，开始识别年份规格")
            self._goto(SELECT_YEAR, u"已进入商品，识别年份规格…")
            return

        if self._detail_enter_elapsed >= DETAIL_ENTER_TIMEOUT:
            # 超时不等于没进详情：「数量」行常比按钮晚渲染。先花一次扫描
            # 看按钮文字，已经出现就直接进 YEAR（YEAR 会先预检按钮状态，
            # 是投放时间会自己退回等待，不会误点）。这一步是为了避开
            # 「回 NAV 重新判页面再回来」那 3 秒——11-13 整点就是这么丢的。
            if self._any_text(BUY_NOW_TEXTS) or self._sold_out_visible():
                self._log(
                    u"未见「数量」但按钮已渲染，按详情页继续识别"
                )
                self._goto(SELECT_YEAR, u"按钮已渲染，识别年份规格…")
                return
            self._log(u"等待详情页超时，退回页面识别重进")
            self._goto(NAVIGATE_IGOU, u"详情未打开，重新接入…")
            return

        self.status = u"等待详情页加载…"

# -*- coding: utf-8 -*-
"""
核心流程模块（循环作战版）

首次触发时先自动导航：首页底部区域识别点「i购」→ i购页
子标签区域识别点「经典」→ 经典列表出现「飞天」+「%vol」后才进入商品
（i购默认「全部」视图有「鼓乐飞天」，不点经典会误点）。

总原则：
- 已售罄：需二次确认（切年份刷新后仍为售罄）才结束启动器，
  这是唯一正常结束；
- 其余所有情况（立即抢购 / 未来时间 / 已过时间 / 弹窗 / 无响应）
  一律循环，一场接一场，不主动结束。

详情页驻留（v1.8.2）：
  一旦进入商品详情页就不再离开。所有「刷新界面」的动作都是
  「点另一个年份 → 点回目标年份」的页内换 SKU，不再退回列表
  重新点商品（后者要整页重载 2~6 秒，太慢）。

列表确认（防误判）：
  必须同时看到「飞天」+「%vol」商品节点和列表独有标签
  （全部/经典/精品）才认定在列表；详情页标题也含"飞天"，
  靠标签排除，防止误点标题导致连点。

循环逻辑：
1. 定时到点 → 列表双确认 → 点击飞天文字节点（记录位置）→ 进详情
   （仅首次进入/兜底重进才走这条）；
2. 进详情第一步先选年份（规格区域内识别并点击目标年份，默认当前
   年份，如 2026），区域限定识别，动态轮询无固定等待；
   年份区域缺失但抢购按钮已渲染时直接放行（防页面改版卡死）；
2b. 年份确认后改数量：识别数量数字框（默认 2 瓶），点加号改为
   目标数量（6 瓶），同一拍内连续点完并下一拍复核，未到目标
   继续补点；数量控件缺失但按钮已渲染时放行（防改版卡死）；
3. 详情页（动态识别，无固定等待）：
   - 立即抢购/立即购买：识别到立刻点，随后进入连点模式：
     点一次 → 独立随机等 0.00~0.09 秒 → 再点一次 → 再随机等 …；
   - 开售时间（按钮"HH:MM投放"，右下角区域）：连续 2 次读数一致
     才采信；未来时间切到别的年份、在详情页内等整点（不加秒）；
     若读到本场时间但已过且仍在宽限内，说明没刷新到按钮，切年份刷新；
   - 已售罄：首次切年份刷新后复核，第二次仍售罄才结束；
   - 未识别到：不中止、不返回，无限等待（应对弹窗/未刷新）；
4. 连点模式（点击购买后）：
   - 每点一次后独立随机 0.00~0.09 秒（两位数字各自 0-9 随机）再点；
   - 节点级 ACTION_CLICK，不会误点到弹窗上的按钮；
   - 每次点完立刻判两类界面变化（各一次合并遍历）：
     a) 出现安全组件（填字/点选）验证弹窗 → 立即停止点击，转入
        WAIT_VERIFY 等待人工验证，等待期间绝不再点任何按钮；
     b) 界面刷新成订单/支付页 → 抢购成功，上报并结束（只上报）；
   - 切换界面前按钮变为开售时间 → 交回详情识别；
   - 连点到阈值 → 切年份刷新后继续连点；
   - 只有识别到「已售罄」才停止：切年份刷新复核，
     二次仍为售罄才结束；
5. 整点等待：等待期停在详情页（用别的年份占位），到点把目标年份
   点回来 → 复核数量 → 连读两次「立即购买」才开点；
6. 弹窗（含风控倒计时）：任何环节只等待，不点任何按钮。

全程通过 AppLogger 打印并写入 txt 日志。
"""

import random
import threading
import time
from datetime import datetime, timedelta

from config import (
    PRODUCT_FULL_TEXTS,
    BUTTON_REGION_PX,
    BUY_NOW_TEXTS,
    LIST_MARKER_TEXTS,
    VERIFY_POPUP_TEXTS,
    ORDER_PAGE_TEXTS,
    SOFT_HINT_TEXTS,
    SOFT_HINT_LOG_INTERVAL,
    SOFT_HINT_CHECK_EVERY,
    VERIFY_POLL_INTERVAL,
    rapid_click_delay,
    rapid_reenter_count,
    ENTRY_CONTROL_GRACE_SECONDS,
    ENTRY_CONTROL_GRACE_TICKS,
    VERIFY_TIMEOUT_SECONDS,
    RAPID_REENTER_MAX_ROUNDS,
    SOLD_OUT_TEXTS,
    SALE_TIME_REGEX,
    BUTTON_TIME_EXACT_REGEX,
    BUTTON_COLOR_BUY_R_MIN,
    BUTTON_COLOR_BUY_G_MIN,
    BUTTON_COLOR_BUY_B_MAX,
    BUTTON_COLOR_BUY_RB_MIN,
    BUTTON_COLOR_GRAY_SPREAD_MAX,
    BUTTON_COLOR_GRAY_MIN,
    BUTTON_COLOR_GRAY_MAX,
    BUTTON_COLOR_CACHE_SECONDS,
    BUTTON_GRAY_REENTER_SECONDS,
    REENTER_GRACE_SECONDS,
    REENTER_MIN_INTERVAL,
    DETAIL_ENTER_TIMEOUT,
    DETAIL_ENTER_POLL,
    STABLE_READ_COUNT,
    STUCK_RECOVER_SECONDS,
    STUCK_SWITCH_MAX,
    WAIT_HEARTBEAT,
    TAP_JITTER_PX,
    IGOU_TAB_TEXT,
    IGOU_TAB_REGION_PX,
    JINGDIAN_TAB_TEXT,
    JINGDIAN_TAB_REGION_PX,
    YEAR_TARGET_TEXT,
    YEAR_CHOICES,
    YEAR_SWITCH_SETTLE_SECONDS,
    DETAIL_DEFAULT_YEAR,
    YEAR_CELL_REGION_PX,
    QTY_TARGET,
    QTY_VALUE_REGION_PX,
    QTY_PLUS_CENTER_PX,
    QTY_REGEX,
    QTY_MAX_TAPS,
    RUNTIME_STALL_RECAL_SECONDS,
    STALL_RECAL_AFTER,
    FREEZE_JUMP_SECONDS,
    FREEZE_JUMP_TRIGGERS_RECAL,
    IGNORED_FOREGROUND_PACKAGES,
    NAV_CLICK_COOLDOWN_SECONDS,
    PREHEAT_LEAD_SECONDS,
    PREHEAT_MIN_LEAD_SECONDS,
    MANUAL_LAUNCH_LEAD_SECONDS,
    SPLASH_SKIP_TEXTS,
    SPLASH_SKIP_POINT_RATIO,
    AD_POPUP_TEXTS,
    AD_DISMISS_POINT_RATIO,
    OVERLAY_RETRY_SECONDS,
    OVERLAY_MAX_ATTEMPTS,
    RESYNC_MIN_INTERVAL,
    RESYNC_MIN_LEAD,
    PERMISSION_PROMPT_TEXTS,
    PERMISSION_ALLOW_TEXTS,
    RISK_SLOW_CLICK_MIN,
    RISK_SLOW_CLICK_MAX,
)

from android_launcher import MOUTAI_PACKAGE
from scheduler import format_datetime_ms, format_time_ms
from screen_sampler import ScreenSampler
from year_select import detect_with_bridge

# 状态
IDLE = u"IDLE"                # 等待首次倒计时
NAVIGATE_IGOU = u"NAV"        # 启动后导航：点 i购 → 点经典
ENTER_PRODUCT = u"ENTER"      # 列表查找商品并点击进入
WAIT_DETAIL = u"DETAIL"       # 已点商品，等详情页渲染（「数量」出现）
SELECT_YEAR = u"YEAR"         # 详情页先识别并点击年份（规格）
SELECT_QTY = u"QTY"           # 再把数量改为目标瓶数（6）
REFRESH_YEAR = u"YREFRESH"    # 非阻塞切年份刷新子状态机
READ_DETAIL = u"READ"         # 数量确认后识别抢购按钮
RAPID_BUY = u"RAPID"          # 立即抢购后按 0.00~0.09 秒间隔连点
WAIT_VERIFY = u"VERIFY"       # 安全组件验证弹窗：只等待，不点击
WAIT_TIME = u"WAIT"           # 列表等待开售整点
DONE = u"DONE"                # 结束（售罄）或中止（异常）


class FlowCore(object):
    """循环申购状态机"""

    def __init__(self, bridge, logger=None):
        """初始化 FlowCore 实例。"""
        self.bridge = bridge
        self.logger = logger
        # 设备档案（自动校准生成）：运行时以实时节点树为主，
        # 档案 bounds 作为兜底；由主程序武装前注入。
        self.profile = None
        self.first_target = None
        self.session_target = None
        self.display_target = None
        self.recorded_pos = None
        self.state = DONE
        self.status = u""
        self.success = False
        self._heartbeat = 0.0
        self._last_time_hit = None
        self._stable_count = 0
        self._buy_verified = False
        self._soldout_pending = False
        # 节点对不上停滞检测：同一状态累计找不到控件的秒数/次数
        self._stall_seconds = 0.0
        self._stall_count = 0
        self.needs_recalibration = False
        # 连点模式：累计点击次数 + 距离下一次点击还剩的随机间隔
        self._rapid_click_count = 0
        self._rapid_wait_left = 0.0
        # 连点连续点不中按钮的次数（页面已变则回详情重识别）
        self._rapid_misses = 0
        # 安全验证弹窗等待态的轮询计时
        self._verify_elapsed = 0.0
        # 并发提示（人数过多 Toast）：出现次数 + 上次记日志时刻
        self._soft_hint_count = 0
        self._soft_hint_logged = None
        # 整点重进计数 / 详情页退回次数（日志与防死循环用）
        self._reenter_count = 0
        # 数量修改：本拍/累计加号点击
        self._qty_taps = 0
        # 数字读不到时是否已盲点过一次加号
        self._qty_blind_done = False
        # 本次要选择的年份（UI 下拉菜单武装时写入；默认当前年份）
        self.year_target = YEAR_TARGET_TEXT
        # 弹窗确认成功回调（由 main 注入，用于状态上报置 1）
        self.on_popup_success = None
        # 拉起 i茅台 回调（由 main 注入 launch_moutai），
        # 状态机不直接依赖 android_launcher，便于单测
        self.on_launch_app = None
        # 计划拉起时刻（手动=目标-提前量；自启动=立即）
        self.launch_target = None
        # 详情页年份/数量控件等待宽限累计（跨 YEAR/QTY，不被 _goto 清）
        self._entry_wait = 0.0
        # 本轮自动重进的点击阈值 + 已重进轮次（防死循环）
        self._rapid_reenter_limit = 0
        self._rapid_reenter_rounds = 0
        # 整点快速入页：是否已尝试直接点商品、等详情页的计时
        self._slot_fast_done = False
        self._detail_enter_elapsed = 0.0
        self._detail_enter_next = 0.0
        # 重进刷新的最小间隔：下一次允许重进的最早时刻
        self._reenter_next_at = None
        # 按钮取色缓存：颜色状态（buy/gray/None）+ 采样时刻
        self._color_cache = None
        self._color_cache_at = 0.0
        self._color_pending = False
        self._color_state_last = None
        # 灰色按钮已持续秒数（超过阈值切年份刷新）
        self._gray_elapsed = 0.0
        # 验证弹窗累计等待（超时后切年份刷新）
        self._verify_total = 0.0
        # YEAR/QTY 宽限按实际执行拍数累计（冻结跳时不会一次吃光）
        self._entry_ticks = 0
        # 前台包名缓存（判断"是否还在 i茅台"）与上次拉起时刻
        self._pkg_cache = None
        self._pkg_cache_at = 0.0
        self._last_launch_at = None
        # NAV 点击冷却：上一次点 i购/经典 的时刻
        self._nav_click_at = None
        # READ 分拍扫描相位：单数拍查售罄、双数拍查时间（减负）
        self._read_phase = False
        # 预热：本场是否已预热过详情页 / 预热进行中
        self._preheated = False
        # 服务器时间偏移（秒）：time_sync 校准，整点判定用它
        self.time_offset = 0.0
        # 本次会话是否已刷新过「页面默认年份」（一次截图，非关键路径）
        self._default_year_refreshed = False
        # 开屏广告/活动弹窗自愈：下次允许尝试的时刻 + 本场已尝试次数
        self._overlay_next_at = None
        self._overlay_attempts = 0
        # 读到投放时间后重新校准服务器时间（由 main 注入 fetch_offset）
        self.on_resync_time = None
        self._last_resync_at = None
        # 本场被风控杀过几次：>0 时连点放慢，降低再次触发的概率
        self._risk_kills = 0
        # 到点「点回目标年份」后，按钮状态要连读两次再点（防半刷新误点）
        self._buy_confirm_pending = False
        self._buy_confirm_count = 0
        # 切到邻格年份失败时置真：等待期间继续重试，绝不退回上一层
        self._pending_switch = False
        # 是否已停在邻格年份上（等待期占位）；点回目标年份后置回 False
        self._left_target_year = False
        # 「3 秒无进展」连续切年份刷新的次数（超过上限结束本场）
        self._stuck_switches = 0
        # 当前状态已持续秒数（3 秒无进展触发本地恢复）
        self._state_elapsed = 0.0
        # 真机单线程节点采样：只发布识别快照，点击仍由本状态机串行执行
        self._screen_sampler = None
        self._sampler_lock = threading.Lock()
        # 非阻塞切年份刷新：阶段、剩余等待、重试次数和失败返回状态
        self._refresh_phase = None
        self._refresh_wait_left = 0.0
        self._refresh_attempt = 0
        self._refresh_other = None
        self._refresh_target = None
        self._refresh_reason = u""
        self._refresh_origin = READ_DETAIL
        self._refresh_finish_soldout = False
        # 风控线程只投递恢复命令，业务状态统一由 update() 所在线程修改
        self._risk_request_lock = threading.Lock()
        self._risk_restart_request = None

    # ---------------- 日志 ----------------
    def _log(self, message):
        """写一行日志。"""
        if self.logger is not None:
            self.logger.log(message)
        else:
            print(message)

    # ---------------- 档案 bounds 兜底 ----------------
    def _profile_controls(self):
        """当前档案的 controls 字典。"""
        if self.profile is None:
            return {}
        return self.profile.controls or {}

    def _profile_record(self, control_key, sub_key=None):
        """取某控件的档案记录。"""
        controls = self._profile_controls()
        if sub_key is None:
            record = controls.get(control_key)
        else:
            group = controls.get(control_key)
            record = group.get(sub_key) if isinstance(group, dict) else None
        return record if isinstance(record, dict) else None

    def _profile_bounds(self, control_key, sub_key=None):
        """取某控件的档案 bounds。"""
        record = self._profile_record(control_key, sub_key)
        if record is None:
            return None
        bounds = record.get(u"bounds")
        if not bounds or len(bounds) != 4:
            return None
        return tuple(int(v) for v in bounds)

    def _profile_center(self, control_key, sub_key=None):
        """取某控件的档案中心坐标。"""
        record = self._profile_record(control_key, sub_key)
        if record is None:
            return None
        center = record.get(u"center")
        if not center or len(center) != 2:
            return None
        return int(center[0]), int(center[1])

    def _region(self, control_key, legacy_region, sub_key=None):
        """
        实时节点树查询区域：档案 bounds 优先（非 OPPO 机型），
        无档案或字段缺失时退回固定 px 区域。
        区域内扫描的仍是实时节点，不是静态截图。
        """
        return self._profile_bounds(control_key, sub_key) or legacy_region

    def _button_region(self):
        """按钮识别区（档案优先，无档案用固定 px）。"""
        return self._region(u"action_button", BUTTON_REGION_PX)

    def _button_time_hits(self):
        """
        读按钮上的投放时间，返回 ["09:00"] 这样的列表。

        干扰（实拍确认）：按钮上方有一段整段说明文字
        「每日09:00、20:00投放」，其中 "20:00投放" 会被前瞻正则
        SALE_TIME_REGEX 命中，若按"区域包含"扫描就会把 20:00 误当成
        按钮时间，导致后续等错场次。

        处理：
        1) 优先整段精确匹配（Java findExactRegexTexts + 捕获分组）：
           只有按钮那种整段 "09:00投放" 会命中，说明段落不会；
        2) 旧 APK 没有该方法（返回 None）才退回按钮区域扫描
           （区域本身已收窄，且不再做兜底拼接）。
        """
        exact = getattr(self.bridge, "find_exact_regex_texts", None)
        if callable(exact):
            try:
                hits = exact(BUTTON_TIME_EXACT_REGEX)
            except Exception:
                hits = None
            if hits is not None:
                # [] 表示"页面确实没有按钮时间"，不能再退回区域扫描，
                # 否则会读到说明文字里的 20:00
                return [h for h in hits if h]
        return self.bridge.find_regex_in_px_region(
            SALE_TIME_REGEX, self._button_region()
        )

    # ---------------- 按钮颜色状态（不看上下位置） ----------------
    def _button_center(self):
        """按钮中心（档案优先，无档案用 OPPO 固定按钮区中心）"""
        center = self._profile_center(u"action_button")
        if center is not None:
            return center
        left, top, right, bottom = BUTTON_REGION_PX
        return (left + right) // 2, (top + bottom) // 2

    def _button_sample_region(self):
        """
        取色区域：按钮内部左侧竖带（避开中间文字笔画与圆角边框）。
        不同品牌宽高不同，但都来自档案里这颗按钮的 bounds，
        因此与"按钮在说明文字上方还是下方"无关。
        """
        bounds = self._profile_bounds(u"action_button") or BUTTON_REGION_PX
        left, top, right, bottom = [int(v) for v in bounds]
        width = max(1, right - left)
        height = max(1, bottom - top)
        x1 = left + max(6, int(width * 0.06))
        x2 = left + max(12, int(width * 0.20))
        y1 = top + int(height * 0.25)
        y2 = top + int(height * 0.75)
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1, y1, x2, y2)

    def _sample_button_rgb(self):
        """
        非阻塞取色（H4）：缓存命中直接返回；缓存过期则起后台线程采样，
        本拍返回 None——第一击按文字立即点，不被截图拖慢。
        截图只发生在后台线程里，最多等 800ms。
        """
        now = time.monotonic()
        if self._color_cache_at \
                and now - self._color_cache_at < BUTTON_COLOR_CACHE_SECONDS:
            return self._color_cache
        if not self._color_pending:
            self._color_pending = True
            threading.Thread(
                target=self._sample_button_rgb_bg, daemon=True
            ).start()
        return None

    def _sample_button_rgb_bg(self):
        """后台取色线程：采样完写入缓存，不阻塞点击路径。"""
        try:
            sampler = getattr(
                self.bridge, "average_color_in_px_region", None
            )
            region = self._button_sample_region()
            if callable(sampler) and region is not None:
                self._color_cache = sampler(region)
                self._color_cache_at = time.monotonic()
        except Exception:
            pass
        finally:
            self._color_pending = False

    @staticmethod
    def _classify_button_color(rgb):
        """
        按钮填充色 → buy / gray / None（未知）。
        灰：已售罄 / xx:xx投放 / xx:xx备货中 —— 不可点；
        黄橙：立即抢购 —— 可点。
        """
        if rgb is None:
            return None
        red, green, blue = rgb
        if red >= BUTTON_COLOR_BUY_R_MIN \
                and green >= BUTTON_COLOR_BUY_G_MIN \
                and blue <= BUTTON_COLOR_BUY_B_MAX \
                and (red - blue) >= BUTTON_COLOR_BUY_RB_MIN:
            return u"buy"
        if max(rgb) - min(rgb) <= BUTTON_COLOR_GRAY_SPREAD_MAX \
                and BUTTON_COLOR_GRAY_MIN <= red <= BUTTON_COLOR_GRAY_MAX:
            return u"gray"
        return None

    def _button_color_state(self):
        """
        按钮颜色状态（buy/gray/None）；取色是异步的，
        本拍没有缓存时返回 None，调用方按文字立即点击。
        """
        rgb = self._sample_button_rgb()
        state = self._classify_button_color(rgb)
        if state != self._color_state_last:
            self._color_state_last = state
            if rgb is not None:
                self._log(
                    u"按钮取色 RGB=(%d,%d,%d) → %s"
                    % (rgb[0], rgb[1], rgb[2],
                       {u"buy": u"黄/橙，可点",
                        u"gray": u"灰，不可点",
                        None: u"未知，按文字判断"}[state])
                )
        return state

    def _tick_stall(self, dt):
        """
        停滞计数（当前所有调用点已停用，函数保留可单测）。

        多轮次实拍：i茅台 从后台拉回要 10~18 秒加载，这期间页面认不出，
        停滞计数会在"加载中"误判"节点对不上"触发重校，重校又冷启动，
        恶性循环。结论：加载中一律动态等待（等同首轮行为），不再重校；
        各状态的本地恢复（_stuck_recover/限频拉起）继续兜底。
        """
        if dt > FREEZE_JUMP_SECONDS:
            if FREEZE_JUMP_TRIGGERS_RECAL:
                jumps = int(dt / RUNTIME_STALL_RECAL_SECONDS)
                jumps = min(max(1, jumps), STALL_RECAL_AFTER)
                self._stall_count += jumps
                self._log(
                    u"检测到 %.1f 秒跳时，按 %d 次停滞计"
                    % (dt, jumps)
                )
                if self._stall_count >= STALL_RECAL_AFTER:
                    self.needs_recalibration = True
                    self._log(
                        u"跳时后立即重新校准（累计 %d 次）"
                        % self._stall_count
                    )
            else:
                self._stall_seconds = 0.0
                self._stall_count = 0
                self._log(
                    u"检测到 %.1f 秒跳时（疑似冻结），"
                    u"不计入停滞，恢复后重新判定" % dt
                )
            return
        self._stall_seconds += dt
        if self._stall_seconds < RUNTIME_STALL_RECAL_SECONDS:
            return
        self._stall_count += 1
        self._stall_seconds = 0.0
        if self._stall_count < STALL_RECAL_AFTER:
            return
        self.needs_recalibration = True
        self._log(
            u"连续 %d 次 1 秒未推进，判定节点对不上，请求重新校准"
            % self._stall_count
        )

    def _stuck_recover(self, next_state, do_back=True):
        """
        当前状态 3 秒没有推进 → 本地恢复（不等重校）。

        优先「页内切年份刷新」：成功就留在详情页，回 SELECT_QTY 重新确认；
        切年份不可用（档案缺年份格 / 页面卡死点不动）才 back 回列表兜底。
        do_back=False 的调用点在列表侧，不做刷新动作，只换状态。
        """
        if self._state_elapsed < STUCK_RECOVER_SECONDS:
            return False
        self._log(
            u"%.1f 秒没有进展（state=%s），执行本地恢复"
            % (self._state_elapsed, self.state)
        )
        if do_back:
            if self.state in (
                SELECT_YEAR, SELECT_QTY, READ_DETAIL, RAPID_BUY,
            ) and self._switch_year():
                self._stuck_switches += 1
                if self._stuck_switches > STUCK_SWITCH_MAX:
                    self._finish(
                        False,
                        u"页面长时间无法识别（连续切年份 %d 次），结束本场"
                        % self._stuck_switches,
                    )
                    return True
                self._goto(
                    SELECT_QTY,
                    u"超时无进展，切年份刷新后重新确认…",
                )
                return True
            self.bridge.back()
        self._goto(next_state, u"超时无进展，重新进入…")
        return True

    # ---------------- 前台应用判定（桌面/其他 APP 恢复） ----------------
    def _foreground_package(self):
        """前台包名（缓存 0.5 秒，避免每拍都调 JNI）"""
        now = time.monotonic()
        if self._pkg_cache_at and now - self._pkg_cache_at < 0.5:
            return self._pkg_cache
        getter = getattr(self.bridge, "current_package", None)
        if not callable(getter):
            return None
        try:
            package = getter()
        except Exception:
            package = None
        self._pkg_cache = package
        self._pkg_cache_at = now
        return package

    def _ensure_moutai(self, now):
        """
        当前在手机桌面（如误触 Home）或其它 APP 时，把 i茅台 拉回前台。

        防误判（H1）：
        - 白名单包名（自己的进程/systemui/android）一律视为还在 i茅台；
        - RAPID 已点中过按钮（点击落在 i茅台）时不再拉回，防止把
          购买中的页面切走。
        1.5 秒内只拉一次；取不到包名（旧 APK）返回 False，交回文字判断。
        """
        package = self._foreground_package()
        if not package or package == MOUTAI_PACKAGE:
            return False
        if package in IGNORED_FOREGROUND_PACKAGES:
            return False
        if self.state == RAPID_BUY and self._rapid_click_count > 0:
            return False
        last = self._last_launch_at
        if last is not None and (now - last).total_seconds() < 1.5:
            return False
        self._last_launch_at = now
        self._log(u"当前不在 i茅台（前台 %s），拉起 i茅台" % package)
        if callable(self.on_launch_app):
            self.on_launch_app()
        self.status = u"等待 i茅台 回到前台…"
        return True

    # ---------------- 开屏广告 / 活动弹窗自愈 ----------------
    def _screen_size(self):
        """屏幕分辨率（档案指纹优先，取不到按 OPPO 1080x2400 兜底）。"""
        fingerprint = getattr(self.profile, u"fingerprint", None) or {}
        try:
            width = int(fingerprint.get(u"screen_w") or 0)
            height = int(fingerprint.get(u"screen_h") or 0)
        except (TypeError, ValueError):
            width, height = 0, 0
        if width <= 0 or height <= 0:
            width, height = 1080, 2400
        return width, height

    def _tap_ratio(self, ratio, what):
        """按屏幕比例点一下（用于没有可用文字节点的广告按钮/遮罩）。"""
        width, height = self._screen_size()
        x = int(width * ratio[0])
        y = int(height * ratio[1])
        self.bridge.tap_px(x, y, TAP_JITTER_PX)
        self._log(u"%s：按比例点击 (%d, %d)" % (what, x, y))
        return True

    def _dismiss_overlay(self, now):
        """
        开屏广告 / 首页活动弹窗的自愈，返回 True 表示刚做了关闭动作。

        顺序：
          0) 有权限弹窗（摄像头/存储/定位）→ 点「允许」；
          1) 有「跳过」→ 点它；文字节点点不动（0x0 占位）再按比例坐标补一次；
          2) 命中活动弹窗独有的文案 → 点浮层外的遮罩区把它关掉；
          3) 都没有 → 什么都不做，交回上层逻辑。

        为什么必须做：广告/弹窗会让 _current_page() 一直判成 unknown 或
        停在 home，旧逻辑只会「每 3 秒重新拉起一次」，对广告完全无效
        （11-12 实机连续空转 291 次，丢掉整场 20:00）。

        节流与上限：每 OVERLAY_RETRY_SECONDS 最多一次、单场最多
        OVERLAY_MAX_ATTEMPTS 次，避免广告关不掉时变成高频点击死循环。
        """
        if self._overlay_attempts >= OVERLAY_MAX_ATTEMPTS:
            return False
        if self._overlay_next_at is not None and now < self._overlay_next_at:
            return False

        # 0) 首次运行的权限弹窗：真机第一次启动就弹摄像头权限，
        #    不点「允许」会一直卡在 unknown。
        if self._any_text(PERMISSION_PROMPT_TEXTS):
            for text in PERMISSION_ALLOW_TEXTS:
                if not self.bridge.text_exists(text):
                    continue
                self._overlay_attempts += 1
                self._overlay_next_at = now + timedelta(
                    seconds=OVERLAY_RETRY_SECONDS
                )
                if self.bridge.click_text(text):
                    self._log(u"权限弹窗：已点击「%s」" % text)
                    return True
                break

        # 1) 开屏广告：优先文字，其次坐标
        if self._any_text(SPLASH_SKIP_TEXTS):
            for text in SPLASH_SKIP_TEXTS:
                if not self.bridge.text_exists(text):
                    continue
                self._overlay_attempts += 1
                self._overlay_next_at = now + timedelta(
                    seconds=OVERLAY_RETRY_SECONDS
                )
                if self.bridge.click_text(text):
                    self._log(u"识别到「%s」，已跳过开屏广告" % text)
                    return True
                return self._tap_ratio(
                    SPLASH_SKIP_POINT_RATIO,
                    u"「%s」节点点不动，补点跳过" % text,
                )

        # 2) 活动弹窗：点浮层外的遮罩
        if self._any_text(AD_POPUP_TEXTS):
            self._overlay_attempts += 1
            self._overlay_next_at = now + timedelta(
                seconds=OVERLAY_RETRY_SECONDS
            )
            return self._tap_ratio(
                AD_DISMISS_POINT_RATIO,
                u"识别到活动弹窗，点浮层外关闭",
            )
        return False

    # ---------------- 独立节点采样 ----------------
    def _start_screen_sampler(self):
        """仅真机启动单线程采样；旧测试桩继续走直接桥接回退。"""
        if not getattr(self.bridge, "is_android", False):
            return False
        with self._sampler_lock:
            if self._screen_sampler is not None \
                    and self._screen_sampler.is_alive:
                return False
            sampler = ScreenSampler(self.bridge, logger=self.logger)
            self._screen_sampler = sampler
            sampler.start()
            return True

    def stop_screen_sampler(self):
        """取消、重武装和结束时停止旧采样器；可安全重复调用。"""
        with self._sampler_lock:
            sampler = self._screen_sampler
            self._screen_sampler = None
        if sampler is not None:
            sampler.stop()

    def _sync_screen_sampler(self, now):
        """活跃页面采样；IDLE、结束和整点前长等待不空转 dump。"""
        waiting_far = (
            self.state == WAIT_TIME
            and self.session_target is not None
            and now < self.session_target - timedelta(seconds=1.0)
        )
        if self.state in (IDLE, DONE) or waiting_far:
            self.stop_screen_sampler()
        else:
            self._start_screen_sampler()

    def _latest_screen_snapshot(self, max_age=0.20, after_sequence=None,
                                started_after=None):
        """读取新鲜快照，可按序号和 dump 开始时刻排除点击前数据。"""
        sampler = self._screen_sampler
        if sampler is None:
            return None
        snapshot = sampler.latest(max_age=max_age)
        if snapshot is None:
            return None
        if after_sequence is not None \
                and snapshot.sequence <= after_sequence:
            return None
        if started_after is not None \
                and snapshot.started_at <= started_after:
            return None
        return snapshot

    def _latest_sample_sequence(self):
        """点击前记录采样水位；无快照时返回 None。"""
        sampler = self._screen_sampler
        if sampler is None:
            return None
        snapshot = sampler.latest(max_age=None)
        return snapshot.sequence if snapshot is not None else None

    # ---------------- 生命周期 ----------------
    def reset(self, first_target, launch_target=None, time_offset=0.0):
        """武装流程。

        first_target：开售整点（倒计时与抢购以此为准）；
        launch_target：拉起 i茅台 的时刻；不传则按
        MANUAL_LAUNCH_LEAD_SECONDS 在开售前提前拉起（手动定时），
        自启动可显式传入立即拉起的时刻；
        time_offset：服务器时间偏移（秒），见 server_now()。
        """
        self.stop_screen_sampler()
        with self._risk_request_lock:
            self._risk_restart_request = None
        self.time_offset = float(time_offset or 0.0)
        self.first_target = first_target
        if launch_target is None:
            launch_target = first_target - timedelta(
                seconds=MANUAL_LAUNCH_LEAD_SECONDS
            )
        self.launch_target = launch_target
        self.session_target = None
        # 倒计时始终指向开售整点，IDLE 等待期即显示正确剩余时间
        self.display_target = first_target
        self.recorded_pos = None
        self.state = IDLE
        self.status = u"等待启动时刻…"
        self.success = False
        self._heartbeat = 0.0
        self._last_time_hit = None
        self._stable_count = 0
        self._buy_verified = False
        self._soldout_pending = False
        self._stall_seconds = 0.0
        self._stall_count = 0
        self.needs_recalibration = False
        self._rapid_click_count = 0
        self._rapid_wait_left = 0.0
        self._rapid_misses = 0
        self._verify_elapsed = 0.0
        self._soft_hint_count = 0
        self._soft_hint_logged = None
        self._reenter_count = 0
        self._qty_taps = 0
        self._qty_blind_done = False
        self._entry_wait = 0.0
        self._rapid_reenter_limit = 0
        self._rapid_reenter_rounds = 0
        self._slot_fast_done = False
        self._detail_enter_elapsed = 0.0
        self._detail_enter_next = 0.0
        self._reenter_next_at = None
        self._color_cache = None
        self._color_cache_at = 0.0
        self._color_pending = False
        self._color_state_last = None
        self._gray_elapsed = 0.0
        self._verify_total = 0.0
        self._entry_ticks = 0
        self._pkg_cache = None
        self._pkg_cache_at = 0.0
        self._last_launch_at = None
        self._nav_click_at = None
        self._read_phase = False
        # 预热：每场只预热一次；预热进行中标记
        self._preheated = False
        # 新一场：允许重新识别一次「页面默认年份」
        self._default_year_refreshed = False
        # 新一场：广告自愈重新计数
        self._overlay_next_at = None
        self._overlay_attempts = 0
        # 新一场：允许重新校准一次服务器时间
        self._last_resync_at = None
        # 新一场：风控计数清零
        self._risk_kills = 0
        # 新一场：按钮状态确认重新计数
        self._buy_confirm_pending = False
        self._buy_confirm_count = 0
        # 新一场：切年份重试标记
        self._pending_switch = False
        self._left_target_year = False
        # 新一场：无进展计数清零
        self._stuck_switches = 0
        self._state_elapsed = 0.0
        self._refresh_phase = None
        self._refresh_wait_left = 0.0
        self._refresh_attempt = 0
        self._refresh_finish_soldout = False
        self._log(
            u"已设置定时，开售时刻 %s，计划拉起时刻 %s"
            % (
                format_datetime_ms(first_target),
                format_time_ms(launch_target),
            )
        )
        if self.time_offset:
            self._log(
                u"时间校准：服务器时间偏移 %+.2f 秒，整点判定按服务器时间"
                % self.time_offset
            )

    def server_now(self):
        """服务器当前时间（手机时间 + 校准偏移）。"""
        return datetime.now() + timedelta(seconds=self.time_offset)

    @property
    def is_done(self):
        """流程是否已结束。"""
        return self.state == DONE

    def _finish(self, success, message):
        """结束流程（成功/售罄/异常统一入口）。"""
        self.stop_screen_sampler()
        self.success = success
        self.state = DONE
        # 复盘用：本场被并发提示挡了多少次
        if self._soft_hint_count:
            message = u"%s（本场出现人数过多提示 %d 次）" % (
                message, self._soft_hint_count
            )
        self.status = message
        self._log(u"流程结束：%s" % message)

    # ---------------- 风控自愈 ----------------
    def request_restart_to_nav(self, reason=u"i茅台 被风控杀掉后重拉"):
        """风控线程只排队恢复请求；重复请求合并，由主循环单写者消费。"""
        with self._risk_request_lock:
            if self._risk_restart_request is not None:
                return False
            self._risk_restart_request = reason
            return True

    def _take_restart_request(self):
        """原子取出一条风控恢复请求，无请求时返回 None。"""
        with self._risk_request_lock:
            reason = self._risk_restart_request
            self._risk_restart_request = None
            return reason

    def force_restart_to_nav(self, reason=u"i茅台 被风控杀掉后重拉"):
        """
        立即应用风控重拉后的 NAV 复位；生产守护线程经 request 排队后主循环
        调用，本公开入口保留给既有同步调用与测试。

        为什么必须强制：被杀后页面状态完全不可知。沿用原来的 READ/RAPID
        会在首页上空等到「3 秒无进展」再慢慢退回来，白丢 6~10 秒；
        整点那一场可能就这么错过了。

        顺带把临时状态清干净（预热/重进/售罄复核/自动重进轮次），
        让重拉后走一遍干净的 i购→经典→商品。
        """
        self._risk_kills += 1
        self._log(
            u"风控重拉（本场第 %d 次）：%s，强制重新导航"
            % (self._risk_kills, reason)
        )
        self._preheated = False
        self._soldout_pending = False
        self._reenter_count = 0
        self._entry_ticks = 0
        self._entry_wait = 0.0
        self._slot_fast_done = False
        self._rapid_click_count = 0
        self._rapid_wait_left = 0.0
        self._rapid_misses = 0
        self._rapid_reenter_rounds = 0
        self._nav_click_at = None
        self._overlay_attempts = 0
        self._overlay_next_at = None
        self._refresh_phase = None
        self._refresh_wait_left = 0.0
        self._refresh_attempt = 0
        self._refresh_finish_soldout = False
        self._goto(NAVIGATE_IGOU, u"风控重拉，重新走 i购→经典→商品…")

    def click_delay(self):
        """
        本次连点间隔。

        被风控杀过就放慢到 RISK_SLOW_CLICK_MIN~MAX：同样一场里，
        宁可少点几次，也别再被判定成脚本。
        """
        if self._risk_kills > 0:
            span = RISK_SLOW_CLICK_MAX - RISK_SLOW_CLICK_MIN
            return RISK_SLOW_CLICK_MIN + random.random() * span
        return rapid_click_delay()

    # ---------------- 主循环 ----------------
    def update(self, dt, now):
        """
        推进状态机一帧。

        计时体系（L1 说明，按"谁先到谁先动"分层）：
        1. _state_elapsed（3 秒）→ _stuck_recover 本地恢复（back/回 NAV）；
        2. _entry_ticks（150 拍 ≈ 3 秒）→ YEAR/QTY 宽限跳过；
        3. _stall_seconds/_stall_count（1 秒 × STALL_RECAL_AFTER 次）
           → 最后兜底：重新校准。
        三层互不重置对方的计数，跳时（dt>2s）只清零停滞计数。
        """
        restart_reason = self._take_restart_request()
        if restart_reason is not None:
            self.force_restart_to_nav(restart_reason)
        self._sync_screen_sampler(now)
        self._state_elapsed += dt
        # 手机桌面/其他 APP（如误触 Home、切到微信）→ 先把 i茅台 拉回前台。
        # 用前台包名判断，比在桌面图标里找 i购/经典 可靠；
        # IDLE 未到点、VERIFY 人工处理时不打扰用户。
        # 注意：这里只"顺手拉起"，不 return——前台包名在部分 ROM 上
        # 可能取到别的窗口（自己的进程/桌面），一旦误判就会把流程
        # 卡在"反复拉起"里。拉完之后继续跑当前状态，页面节点能认
        # 就正常走，认不出再靠 3 秒本地恢复。
        if self.state in (
            NAVIGATE_IGOU, ENTER_PRODUCT, WAIT_DETAIL,
            SELECT_YEAR, SELECT_QTY, REFRESH_YEAR, READ_DETAIL, RAPID_BUY,
        ) or (self.state == WAIT_TIME and now >= self.session_target):
            self._ensure_moutai(now)

        if self.state == IDLE:
            self._update_idle(now)
        elif self.state == NAVIGATE_IGOU:
            self._update_navigate(dt, now)
        elif self.state == ENTER_PRODUCT:
            self._update_enter_product(dt, now)
        elif self.state == WAIT_DETAIL:
            self._update_wait_detail(dt, now)
        elif self.state == SELECT_YEAR:
            self._update_select_year(dt, now)
        elif self.state == SELECT_QTY:
            self._update_select_qty(dt, now)
        elif self.state == REFRESH_YEAR:
            self._update_refresh_year(dt, now)
        elif self.state == READ_DETAIL:
            self._update_read_detail(dt, now)
        elif self.state == RAPID_BUY:
            self._update_rapid_buy(dt, now)
        elif self.state == WAIT_VERIFY:
            self._update_wait_verify(dt, now)
        elif self.state == WAIT_TIME:
            self._update_wait_time(dt, now)

    def _goto(self, state, status):
        """切换状态并重置计时器"""
        self.state = state
        self.status = status
        self._state_elapsed = 0.0
        self._heartbeat = 0.0
        self._last_time_hit = None
        self._stable_count = 0
        # 注意：_buy_verified 表示"这一场已上报成功"，只在 reset()
        # 里清；READ↔RAPID 往返不能清，否则会重复上报扣次。
        self._rapid_click_count = 0
        self._rapid_wait_left = 0.0
        self._rapid_misses = 0
        self._verify_elapsed = 0.0
        self._qty_taps = 0
        if state == SELECT_QTY:
            self._qty_blind_done = False
        self._stall_seconds = 0.0
        self._stall_count = 0
        # 年份、数量各自独立计时 3 秒宽限：年份加载慢不能把数量的
        # 宽限一起吃掉，否则会跳过"改 6 瓶"。
        if state in (SELECT_YEAR, SELECT_QTY, READ_DETAIL):
            self._entry_wait = 0.0
            self._entry_ticks = 0
        if state == WAIT_VERIFY:
            self._verify_total = 0.0
        # 整点快速入页/等详情页：进入新状态时重新计时
        self._slot_fast_done = False
        self._detail_enter_elapsed = 0.0
        self._detail_enter_next = 0.0
        # 注意：_reenter_next_at 不在此重置——重进间隔由 _handle_sale_time
        # 在 _goto 之后设置，跨 WAIT 保留才有意义。
        # 注意：_soldout_pending 不在此重置，售罄复核要跨 ENTER→READ 保留

    def _heartbeat_log(self, dt, message):
        """等待期间按 WAIT_HEARTBEAT 周期记录心跳（附当前页面判定）"""
        self._heartbeat += dt
        if self._heartbeat >= WAIT_HEARTBEAT:
            try:
                page = self._current_page()
            except Exception:
                page = u"?"
            self._log(u"%s（当前页面判定：%s）" % (message, page))
            self._heartbeat = 0.0

    def _product_center(self):
        """整页按完整商品名取中心（兼容全角/半角括号），取不到返回 None"""
        for name in PRODUCT_FULL_TEXTS:
            center = self.bridge.node_center((name,))
            if center is not None:
                return center
        return None

    def _list_ready(self):
        """
        确认当前确实在目标商品列表页，返回商品节点中心，否则 None。
        识别顺序（越靠前越精准）：
        1) 档案 product_card 区域 + 完整商品名：只认校准过的卡位和
           全称，页面别处的「飞天」文字不会干扰；
        2) 整页完整商品名 + 列表标签（全部/经典/精品）：无档案时兜底；
        3) 都没有 → None（不点，等待）。
        「鼓乐飞天」等其它商品同样含「飞天」「%vol」，所以不再用
        两个关键词做商品判定。
        """
        region = self._profile_bounds(u"product_card")
        if region is not None:
            for name in PRODUCT_FULL_TEXTS:
                if self.bridge.text_exists_in_px_region(name, region):
                    center = self._profile_center(u"product_card")
                    if center is not None:
                        return center
        center = self._product_center()
        if center is None:
            return None
        for marker in LIST_MARKER_TEXTS:
            if self.bridge.text_exists(marker):
                return center
        return None

    def _click_product(self):
        """
        点目标商品进详情：档案卡位区域 + 完整名称优先，失败再按全称
        节点点击。
        这里**不做**「飞天」+「%vol」关键词兜底——那会点中
        「鼓乐飞天」等同样含这两个词的其它商品。点不到就返回 False，
        由调用方留在列表页重试。
        """
        region = self._profile_bounds(u"product_card")
        if region is not None:
            for name in PRODUCT_FULL_TEXTS:
                try:
                    if self.bridge.click_text_in_px_region(name, region):
                        return True
                except Exception:
                    pass
        for name in PRODUCT_FULL_TEXTS:
            try:
                if self.bridge.click_text(name):
                    return True
            except Exception:
                pass
        return False

    def _tap_buy(self):
        """
        点「立即抢购/立即购买」：按钮区（档案 action_button）内优先，
        失败退回全页节点点击。返回点中的文字，未点中返回 None。
        """
        region = self._button_region()
        for text in BUY_NOW_TEXTS:
            try:
                if self.bridge.click_text_in_px_region(text, region):
                    return text
            except Exception:
                pass
        for text in BUY_NOW_TEXTS:
            try:
                if self.bridge.click_text(text):
                    return text
            except Exception:
                pass
        return None

    def _tap_plus(self, px, py, count):
        """
        点数量加号 count 次：新 APK 用一次手势派发多点（少 count-1 次
        跨语言往返）；旧 APK/测试桩没有该方法时退回逐个 tap_px。
        单次手势最多 8 个 stroke（Android 上限 10），多出的分批发。
        返回实际点击次数。
        """
        count = int(count)
        if count <= 0:
            return 0
        multi = getattr(self.bridge, "tap_multi_px", None)
        done = 0
        remaining = count
        while remaining > 0:
            chunk = min(remaining, 8)
            used_multi = False
            if callable(multi):
                try:
                    if multi(px, py, chunk, TAP_JITTER_PX):
                        done += chunk
                        remaining -= chunk
                        used_multi = True
                except Exception:
                    multi = None
            if used_multi:
                continue
            for _ in range(chunk):
                try:
                    self.bridge.tap_px(px, py, TAP_JITTER_PX)
                    done += 1
                except Exception:
                    return done
            remaining -= chunk
        return done

    def _any_text(self, texts):
        """
        页面上是否存在给定文字中的任意一个。
        优先用桥接的合并遍历（anyTextExists，一次全树扫描）；
        电脑端/旧 APK 没有该能力时退回逐个 text_exists。
        """
        merged = getattr(self.bridge, "any_text_exists", None)
        if callable(merged):
            try:
                return bool(merged(texts))
            except Exception:
                pass
        for text in texts:
            try:
                if self.bridge.text_exists(text):
                    return True
            except Exception:
                pass
        return False

    def _verify_popup_visible(self):
        """安全组件（填字/点选）验证弹窗是否出现"""
        return self._any_text(VERIFY_POPUP_TEXTS)

    def _order_page_visible(self):
        """界面是否已刷新成订单/支付页（点击被受理的成功证据）"""
        return self._any_text(ORDER_PAGE_TEXTS)

    def _soft_hint_visible(self):
        """是否出现「人数过多」这类并发 Toast（不停止点击，只统计）"""
        return self._any_text(SOFT_HINT_TEXTS)

    def _sold_out_visible(self):
        """
        按钮是否显示售罄。

        先在**按钮区域**内逐词判（精准），区域没命中再整页兜底。
        之所以不能一上来就整页扫：「售罄」只有两个字，而详情页底部会
        推荐其它商品，那些卡片可能自带「售罄」标签，整页扫会误判成
        本场售罄而提前退出。
        """
        for text in SOLD_OUT_TEXTS:
            hit = self._text_in_profile_region(u"action_button", text)
            if hit:
                return True
        return self._any_text(SOLD_OUT_TEXTS)

    def _maybe_resync_time(self, target, now):
        """
        读到投放时间后重新校准服务器时间（NTP/UDP），返回是否真的校准了。

        为什么挑这一刻：整点判定靠 server_now()，而偏移是武装那一刻测的，
        两场之间可能隔几十分钟。读时间时人正在等（离整点还远），一次
        UDP（最坏 3 秒）不占关键路径。

        两道闸：20 秒内不重复（读时间会连续触发）；离目标不足 30 秒不做
        （别把 UDP 的阻塞堵在整点前）。
        """
        if not callable(getattr(self, "on_resync_time", None)):
            return False
        if self._last_resync_at is not None \
                and (now - self._last_resync_at).total_seconds() \
                < RESYNC_MIN_INTERVAL:
            return False
        if (target - now).total_seconds() < RESYNC_MIN_LEAD:
            return False
        self._last_resync_at = now
        try:
            offset = self.on_resync_time()
        except Exception as exc:
            self._log(u"时间重校准失败：%s" % exc)
            return False
        if offset is None:
            return False
        try:
            new_offset = float(offset)
        except (TypeError, ValueError):
            return False
        if abs(new_offset - self.time_offset) >= 0.05:
            self._log(
                u"时间重校准：偏移 %+.2f → %+.2f 秒"
                % (self.time_offset, new_offset)
            )
        self.time_offset = new_offset
        return True

    def _button_time_target(self, hhmm, now):
        """把按钮 HH:MM 落到今天；同场次保留用户设定的秒与毫秒。"""
        hour, minute = (int(v) for v in hhmm.split(u":"))
        target = now.replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        reference = self.first_target
        if reference is not None \
                and (reference.hour, reference.minute) == (hour, minute):
            target = target.replace(
                second=reference.second,
                microsecond=reference.microsecond,
            )
        return target

    def _handle_sale_time(self, hhmm, now):
        """
        读到按钮区开售时间后的统一处理（READ 和 YEAR 预检共用）：
        - 未来时间：替换当前目标，切到邻格年份，在详情页内等到点；
        - 已过但仍在宽限内（默认同一小时）：切年份立即刷新，
          不把本场判成"已过"；
        - 已过且超出宽限：顺延到次日同刻。
        全程**不返回上一层**；切年份失败只记标记，等待期间继续重试。
        返回 True 表示已处理（调用方直接 return）。
        """
        try:
            target = self._button_time_target(hhmm, now)
        except (TypeError, ValueError):
            return False
        # 读到有效时间 = 真实进展，清零「无进展」计数
        self._stuck_switches = 0
        # 读到投放时间：先打一次 UDP 校准本机时间（整点判定靠它），
        # 校准后按新偏移重算 now/target，避免继续用旧偏移差几百毫秒。
        if self._maybe_resync_time(target, now):
            now = self.server_now()
            target = self._button_time_target(hhmm, now)
        # 顺手确认「页面默认选中哪一年」：此刻人就在详情页，且距开售还有
        # 20 秒以上，一次截图不占关键路径。每场会话最多做一次；取不到就
        # 沿用档案/兜底常量，绝不影响本场流程。
        if not self._default_year_refreshed \
                and (target - now).total_seconds() >= 20.0:
            self._refresh_default_year()
        if target <= now:
            late = (now - target).total_seconds()
            if late <= REENTER_GRACE_SECONDS:
                self._reenter_count += 1
                if self._reenter_count % 5 == 1:
                    self._log(
                        u"读到开售时间 %s（已过 %.1f 秒），按钮未刷新，"
                        u"退出重进第 %d 次"
                        % (hhmm, late, self._reenter_count)
                    )
                if not self._switch_year():
                    self._pending_switch = True
                    self._log(
                        u"切年份失败：留在详情页，等待期间继续重试"
                    )
                # 目标仍是本场整点（已过），WAIT 下一拍立即刷新
                self.session_target = target
                self.display_target = target
                self._goto(
                    WAIT_TIME,
                    u"重新进入详情刷新按钮（第 %d 次）…"
                    % self._reenter_count,
                )
                self._reenter_next_at = now + timedelta(
                    seconds=REENTER_MIN_INTERVAL
                )
                return True
            target = target + timedelta(days=1)
            self._log(
                u"读取到开售时间 %s（已过 %.0f 秒），顺延至次日 %s"
                % (hhmm, late, target.strftime(u"%Y-%m-%d %H:%M"))
            )
        else:
            self._reenter_count = 0
            self._log(
                u"读取到开售时间 %s（未来），切到别的年份，等待整点" % hhmm
            )
        if not self._leave_target_year():
            self._pending_switch = True
            self._log(u"切到邻格年份失败：留在详情页，等待期间继续重试")
        self.session_target = target
        self.display_target = target
        self._goto(
            WAIT_TIME,
            u"等待开售 %s" % format_datetime_ms(target),
        )
        return True

    def _text_in_profile_region(self, control_key, text):
        """
        档案里有该控件的独立识别区时，优先在该区域内找文字（读取即可）；
        没有档案/字段缺失/区域没命中都返回 None 或 False，调用方
        一律再全页确认一次——区域只做加速，绝不能因为档案旧了
        就把明明在眼前的页面判成 unknown。
        """
        region = self._profile_bounds(control_key)
        if not region:
            return None
        try:
            return self.bridge.text_exists_in_px_region(text, region)
        except Exception:
            return None

    def _detail_visible(self):
        """详情页判定：优先读档案的「数量」标签区，其次全页找「数量」"""
        if self._text_in_profile_region(u"qty_label", u"数量"):
            return True
        return self.bridge.text_exists(u"数量")

    def _current_page(self):
        """
        任意页面接入：靠通用文字特征判定当前停在 i茅台 的哪个页面，
        全机型通用、不依赖 px。返回 detail/list/igou/home/unknown。
        有档案时优先在各自独立识别区内判断（读取档案参数），
        但区域未命中时一定退回全页文字确认（兜底）。
        列表页必须认到完整商品名：只认「飞天」+「%vol」会把 i购
        「全部」视图里的「鼓乐飞天」也当成目标商品。
        """
        snapshot = self._latest_screen_snapshot()
        if snapshot is not None:
            return snapshot.recognition.page
        if self._detail_visible():
            return u"detail"
        has_jd = self._text_in_profile_region(
            u"jingdian_tab", JINGDIAN_TAB_TEXT
        )
        if not has_jd:
            has_jd = self.bridge.text_exists(JINGDIAN_TAB_TEXT)
        if has_jd and self._product_center() is not None:
            return u"list"
        if has_jd:
            return u"igou"
        on_igou_tab = self._text_in_profile_region(
            u"igou_tab", IGOU_TAB_TEXT
        )
        if not on_igou_tab:
            on_igou_tab = self.bridge.text_exists(IGOU_TAB_TEXT)
        if on_igou_tab:
            return u"home"
        return u"unknown"

    def _recover_if_left_detail(self):
        """
        误触离开详情页（首页/π社区/小茅运/我的 任意 tab，或 i购页）时，
        立刻回 NAV 按 点 i购 → 点经典 → 点商品 的顺序重新进入。
        返回 True 表示已切换状态。
        """
        page = self._current_page()
        if page in (u"home", u"igou"):
            self._log(
                u"已离开详情页（当前在 %s），重新点击 i购/经典 进入"
                % page
            )
            self._goto(NAVIGATE_IGOU, u"误触离开详情，重新导航…")
            return True
        if page == u"list":
            self._log(u"已回到商品列表（可能是误触返回），重新点击商品")
            self._goto(ENTER_PRODUCT, u"回到列表，重新点击商品…")
            return True
        return False

    # ---------------- IDLE ----------------
    def _update_idle(self, now):
        """后台静默等待；到计划拉起时刻才拉起 i茅台并进入页面接入。"""
        if now < self.launch_target:
            self.status = u"等待拉起时刻 %s…" \
                % format_time_ms(self.launch_target)
            return
        # 到点：保证 i茅台 在前台（幂等，已在前台无副作用）
        self._log(u"到达拉起时刻，自行启动 i茅台，识别当前页面")
        if callable(self.on_launch_app):
            self.on_launch_app()
        self._goto(NAVIGATE_IGOU, u"已拉起，识别当前页面…")

    # ---------------- NAVIGATE_IGOU ----------------
    def _update_navigate(self, dt, now):
        """
        任意页面接入：先识别当前停在 i茅台 的哪个页面，再从该页面继续，
        不强制回到起点。每步用节点+区域识别点击，固定坐标仅兜底。
          detail → 直接进年份流程；
          list   → 点飞天进详情；
          igou   → 区域内点经典，等列表；
          home   → 区域内点 i购，等 i购；
          unknown→ 加载中，动态等待，限频拉起重试（不再重校）。
        """
        if not self.bridge.is_connected():
            self._finish(
                False,
                u"无障碍服务未开启，请先到设置中开启后重新定时",
            )
            return

        page = self._current_page()

        if page == u"detail":
            self._log(u"识别到当前已在详情页，直接进入年份/数量流程")
            self._goto(SELECT_YEAR, u"已在详情，识别年份规格…")
            return

        if page == u"list":
            center = self._list_ready()
            if center is not None:
                self.recorded_pos = center
                self._log(
                    u"识别到当前在经典列表，点击目标商品进入，位置 (%d, %d)"
                    % center
                )
                if self._click_product():
                    # 点完必须确认真的到了详情页（「数量」出现）：
                    # 没到就 2 秒内回 NAV 重判，而不是直接进年份、
                    # 然后在列表页上空等触发重校。
                    self._goto(WAIT_DETAIL, u"已点商品，等待详情页…")
                    return
                self.status = u"点击目标商品失败，重试…"
                return
            # 判定在列表但未取到中心，下轮重试（加载中不重校）
            self.status = u"列表确认中…"
            return

        if page == u"igou":
            # 点击冷却（M3）：0.3 秒内不重复点同一个 tab，
            # 防止页面过渡慢时 2~3 次/秒连点
            if self._nav_click_at is not None and (
                    now - self._nav_click_at).total_seconds() \
                    < NAV_CLICK_COOLDOWN_SECONDS:
                self.status = u"已点击经典，等待商品列表…"
                return
            self._nav_click_at = now
            jd_region = self._region(
                u"jingdian_tab", JINGDIAN_TAB_REGION_PX
            )
            self._log(u"识别到当前在 i购，区域内点击「经典」")
            if not self.bridge.click_text_in_px_region(
                JINGDIAN_TAB_TEXT, jd_region
            ):
                # 兜底：区域没命中（档案旧/布局变），全页点一次
                self._log(u"「经典」区域点击失败，改全页文字点击")
                self.bridge.click_text(JINGDIAN_TAB_TEXT)
            # 点完验证：还停在 i购 说明点到了不可点的祖先，补一次全页点击
            time.sleep(0.15)
            if self._current_page() == u"igou":
                self._log(u"点击经典后仍停在 i购，补点一次全页文字")
                self.bridge.click_text(JINGDIAN_TAB_TEXT)
            self.status = u"已点击经典，等待商品列表…"
            return

        if page == u"home":
            # 点击冷却（M3）：同上
            if self._nav_click_at is not None and (
                    now - self._nav_click_at).total_seconds() \
                    < NAV_CLICK_COOLDOWN_SECONDS:
                self.status = u"已点击 i购，等待页面加载…"
                return
            self._nav_click_at = now
            igou_region = self._region(
                u"igou_tab", IGOU_TAB_REGION_PX
            )
            self._log(u"识别到当前在首页，区域内点击「i购」")
            if not self.bridge.click_text_in_px_region(
                IGOU_TAB_TEXT, igou_region
            ):
                # 兜底：区域没命中（档案旧/布局变），全页点一次
                self._log(u"「i购」区域点击失败，改全页文字点击")
                self.bridge.click_text(IGOU_TAB_TEXT)
            # 点完验证：还停在首页说明没点进去。可能是活动弹窗挡住了
            # （节点级点击会命中浮层下方的 i购，但页面不会切），先补点
            # 一次全页文字，仍不动就尝试关掉浮层。
            time.sleep(0.15)
            if self._current_page() == u"home":
                self._log(u"点击 i购 后仍停在首页，补点一次全页文字")
                self.bridge.click_text(IGOU_TAB_TEXT)
                time.sleep(0.15)
                if self._current_page() == u"home":
                    self._dismiss_overlay(now)
            self.status = u"已点击 i购，等待页面加载…"
            return

        # 认不出页面：1 秒后先判是不是开屏广告/活动弹窗遮挡——
        # 关掉就继续等页面出现；关不掉才走「重新拉起」那条路。
        # 拉起对广告完全无效（11-12 实机空转 291 次就是这么来的）。
        if self._state_elapsed >= 1.0 and self._dismiss_overlay(now):
            return

        # unknown：冷启动/加载中，动态等待可识别页面出现；
        # 3 秒还认不出（广告页/登录页/卡住）→ 限频拉起 i茅台 重试
        if self._state_elapsed >= STUCK_RECOVER_SECONDS:
            self._state_elapsed = 0.0
            self._log(u"3 秒未识别到页面，拉起 i茅台 重试")
            if callable(self.on_launch_app):
                self.on_launch_app()
        self._heartbeat_log(
            dt, u"等待 i茅台加载可识别页面（首页/i购/列表/详情）…"
        )
        self.status = u"等待 i茅台页面加载…"


    # ---------------- ENTER_PRODUCT ----------------
    def _update_enter_product(self, dt, now):
        """列表查找商品：商品节点+列表标签双确认才进入（弹窗期有限等待）"""
        if not self.bridge.is_connected():
            self._finish(
                False,
                u"无障碍服务未开启，请先到设置中开启后重新定时",
            )
            return

        # 3 秒还点不进商品（列表未确认/点击失败）→ 回 NAV 重新识别
        if self._stuck_recover(NAVIGATE_IGOU, do_back=False):
            return

        center = self._list_ready()
        if center is not None:
            self.recorded_pos = center
            self._log(
                u"列表确认（完整商品名+列表标签），点击商品进入，"
                u"位置 (%d, %d)" % center
            )
            if self._click_product():
                self._goto(WAIT_DETAIL, u"已点商品，等待详情页…")
                return
            self.status = u"点击目标商品失败，重试…"
            return

        # 未确认在列表：可能弹窗未消失或停在详情页，动态等待（不重校）
        self._heartbeat_log(
            dt, u"未确认在商品列表（弹窗/详情页），继续等待…"
        )
        self.status = u"等待商品列表页…"

    # ---------------- 页面默认年份 ----------------
    def default_year(self):
        """
        详情页「默认选中」的年份——判断要不要点年份格的基准。

        优先用档案里建档时取色识别出来的值（controls['default_year']），
        这样年份换代（2024→2026→…）时自动跟着页面走；旧档案没有这个
        字段才退回 config.DETAIL_DEFAULT_YEAR。
        """
        controls = getattr(self.profile, u"controls", None) or {}
        value = controls.get(u"default_year")
        if value:
            return u"%s" % value
        return DETAIL_DEFAULT_YEAR

    def _refresh_default_year(self):
        """
        在详情页取一次色，重新确认「页面默认选中哪一年」并写回档案。

        只能在非点击关键路径调用（距开售还有 20 秒以上时）：取色要截图，
        耗时 0.3~3 秒。每场会话最多一次；取不到就保持原值。
        """
        if self._default_year_refreshed:
            return False
        self._default_year_refreshed = True
        controls = getattr(self.profile, u"controls", None)
        if not controls:
            return False
        cells = controls.get(u"year_cells")
        if not cells:
            return False
        year = detect_with_bridge(self.bridge, cells, self.logger)
        if not year:
            return False
        if year != controls.get(u"default_year"):
            self._log(
                u"页面默认年份已更新为 %s（原档案：%s）"
                % (year, controls.get(u"default_year") or u"未记录")
            )
        controls[u"default_year"] = year
        return True

    # ---------------- 切年份刷新 ----------------
    def _click_year_cell(self, year):
        """点某个年份格；成功返回 True。"""
        if not year:
            return False
        legacy_region = YEAR_CELL_REGION_PX.get(
            year, YEAR_CELL_REGION_PX.get(YEAR_TARGET_TEXT)
        )
        region = self._region(u"year_cells", legacy_region, sub_key=year)
        try:
            if self.bridge.click_text_in_px_region(year, region):
                return True
        except Exception:
            pass
        try:
            return bool(self.bridge.click_text(year))
        except Exception:
            return False

    def _other_year(self, target):
        """取一个与目标不同的年份：目标年份的下一格，越界绕回第一格。"""
        try:
            choices = [u"%s" % item for item in YEAR_CHOICES]
        except Exception:
            return None
        if not choices:
            return None
        if target not in choices:
            for candidate in choices:
                if candidate != target:
                    return candidate
            return None
        index = choices.index(target)
        for step in range(1, len(choices)):
            candidate = choices[(index + step) % len(choices)]
            if candidate != target:
                return candidate
        return None

    def _switch_year(self, target_year=None, retries=2):
        """
        切年份刷新：先点邻格年份，再点回目标年份。

        这是「页内刷新」——不离开详情页，靠切换 SKU 让页面重新拉数据，
        比「退回列表 → 再点商品 → 等整页重载」快得多（后者 2~6 秒）。

        本版本起**所有等待/复核/重进都用它，不再返回上一层**。
        每次尝试结束都确认仍停在详情页：切飞了说明点错了节点
        （例如点到标题里的年份数字），自动重试。
        """
        target = target_year or self.year_target or YEAR_TARGET_TEXT
        other = self._other_year(target)
        if other is None:
            self._log(u"切年份刷新失败：取不到「另一个年份」")
            return False
        for attempt in range(max(1, int(retries))):
            if not self._click_year_cell(other):
                self._log(
                    u"切年份刷新：点不中 %s（第 %d 次）"
                    % (other, attempt + 1)
                )
            else:
                time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
                if not self._click_year_cell(target):
                    self._log(
                        u"切年份刷新：点不回 %s（第 %d 次）"
                        % (target, attempt + 1)
                    )
                else:
                    time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
                    if self._detail_visible():
                        self._left_target_year = False
                        self._log(
                            u"切年份刷新完成：%s → %s → %s"
                            % (target, other, target)
                        )
                        return True
                    self._log(
                        u"切年份后已不在详情页（第 %d 次）" % (attempt + 1)
                    )
            time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
        return False

    def _leave_target_year(self, retries=2):
        """
        切到邻格年份并【留在那里】——等待期的占位状态。

        与 `_switch_year` 的区别：
          - `_switch_year`   切走再切回，用于「立刻刷新一次」；
          - `_leave_target_year` 只切走，停在邻格上。
        这样到点再点回目标年份才是一次真正的 SKU 切换（=刷新按钮）。
        如果等待期就切回来了，到点再点目标年份是空点，按钮不会刷新。
        """
        target = self.year_target or YEAR_TARGET_TEXT
        other = self._other_year(target)
        if other is None:
            self._log(u"取不到邻格年份，等待期仍停在 %s" % target)
            return False
        for attempt in range(max(1, int(retries))):
            if self._click_year_cell(other):
                time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
                self._left_target_year = True
                self._log(
                    u"已切到邻格年份 %s，等待整点点回 %s" % (other, target)
                )
                return True
            self._log(
                u"切到邻格年份 %s 失败（第 %d 次）" % (other, attempt + 1)
            )
            time.sleep(YEAR_SWITCH_SETTLE_SECONDS)
        return False

    def _refresh_detail_in_place(self, reason):
        """
        启动非阻塞页内刷新；返回 True 只表示子状态机已成功启动。

        邻格→目标年份的点击、SKU 等待和详情确认由 ``REFRESH_YEAR`` 分拍
        完成。成功统一回 SELECT_QTY 复核数量；失败按来源状态返回，售罄
        复核无法完成时沿用原业务口径结束本场。
        """
        if self.state == REFRESH_YEAR:
            return True
        target = self.year_target or YEAR_TARGET_TEXT
        other = self._other_year(target)
        if other is None:
            self._log(u"%s：切年份刷新失败，取不到另一个年份" % reason)
            return False
        self._refresh_origin = self.state
        self._refresh_finish_soldout = (
            reason == u"售罄复核" and self._soldout_pending
        )
        self._refresh_reason = reason
        self._refresh_target = target
        self._refresh_other = other
        self._refresh_attempt = 1
        self._refresh_phase = u"other"
        self._refresh_wait_left = 0.0
        self._goto(REFRESH_YEAR, u"%s：准备切到 %s…" % (reason, other))
        return True

    def _refresh_retry_or_fail(self, detail):
        """当前往返失败：按原逻辑最多两次，间隔由状态机计时。"""
        self._log(
            u"%s（第 %d 次）" % (detail, self._refresh_attempt)
        )
        if self._refresh_attempt < 2:
            self._refresh_attempt += 1
            self._refresh_phase = u"other"
            self._refresh_wait_left = YEAR_SWITCH_SETTLE_SECONDS
            self.status = u"切年份刷新重试…"
            return
        reason = self._refresh_reason
        origin = self._refresh_origin
        finish_soldout = self._refresh_finish_soldout
        self._refresh_phase = None
        self._log(u"%s：切年份刷新失败" % reason)
        if finish_soldout:
            self._finish(
                True,
                u"商品已售罄（切年份不可用，未能二次复核，结束）",
            )
            return
        # 连点刷新失败回 READ；其余状态回到各自来源，不再 back 回列表。
        destination = READ_DETAIL if origin == RAPID_BUY else origin
        self._goto(destination, u"%s：刷新失败，继续识别…" % reason)

    def _update_refresh_year(self, dt, now):
        """推进一次切年份子状态机；本函数不调用 ``time.sleep``。"""
        del now  # 子状态机只消费单调的 dt，不依赖墙钟。
        if self._refresh_phase is None:
            self._goto(READ_DETAIL, u"刷新状态缺失，重新识别按钮…")
            return
        if self._refresh_wait_left > 0.0:
            self._refresh_wait_left -= dt
            if self._refresh_wait_left > 0.0:
                self.status = u"等待 SKU 刷新（第 %d 次）…" \
                    % self._refresh_attempt
                return

        if self._refresh_phase == u"other":
            if self._click_year_cell(self._refresh_other):
                self._refresh_phase = u"target"
                self._refresh_wait_left = YEAR_SWITCH_SETTLE_SECONDS
                self.status = u"已切到 %s，等待 SKU 数据…" \
                    % self._refresh_other
            else:
                self._refresh_retry_or_fail(
                    u"切年份刷新：点不中 %s" % self._refresh_other
                )
            return

        if self._refresh_phase == u"target":
            if self._click_year_cell(self._refresh_target):
                self._refresh_phase = u"confirm"
                self._refresh_wait_left = YEAR_SWITCH_SETTLE_SECONDS
                self.status = u"已点回 %s，确认详情页…" \
                    % self._refresh_target
            else:
                self._refresh_retry_or_fail(
                    u"切年份刷新：点不回 %s" % self._refresh_target
                )
            return

        if self._refresh_phase == u"confirm":
            # 必须直接读取当前详情节点；点击前的快照不能作为切换成功证据。
            if self._detail_visible():
                self._left_target_year = False
                self._log(
                    u"切年份刷新完成：%s → %s → %s"
                    % (self._refresh_target, self._refresh_other,
                       self._refresh_target)
                )
                self._refresh_phase = None
                self._goto(
                    SELECT_QTY,
                    u"%s（切年份刷新）…" % self._refresh_reason,
                )
            else:
                self._refresh_retry_or_fail(u"切年份后已不在详情页")
            return

        self._refresh_retry_or_fail(u"未知刷新阶段 %s" % self._refresh_phase)

    # ---------------- SELECT_YEAR ----------------
    def _update_select_year(self, dt, now):
        """
        进入详情页后第一步：先读按钮区（1 次调用）判断这一页能不能买。
        - 按钮还是「HH:MM投放」→ 不浪费时间选年份/数量，直接退回等待
          （重进刷新按钮，READ 不会再被这些无效页面拖慢）；
        - 按钮是「立即抢购」→ 选年份 → 数量 → 点抢购。
        年份区未渲染就动态等待；页面改版时按钮已渲染且等满宽限才放行。
        """
        if not self.bridge.is_connected():
            self._finish(
                False,
                u"无障碍服务未开启，请先到设置中开启后重新定时",
            )
            return

        # 0) 预检按钮区：仍是投放时间就直接退回，不选年份/数量
        hits = self._button_time_hits()
        if hits:
            self._log(
                u"详情页按钮仍为 %s，不选年份/数量，直接退回等待"
                % hits[0]
            )
            self._handle_sale_time(hits[0], now)
            return

        year = self.year_target or YEAR_TARGET_TEXT
        # 详情页每次进入都会重置回它自己的默认年份（档案里取色识别得到）：
        # 目标与它一致就不点年份格，直接进数量；不一致就必须点对应格，
        # 否则下的是另一年的货。
        page_default = self.default_year()
        if year == page_default:
            self._log(
                u"详情页默认已是 %s，无需点击年份" % year
            )
            self._goto(SELECT_QTY, u"年份默认%s，修改数量…" % year)
            return
        self._log(
            u"目标年份 %s 与页面默认 %s 不同，点击年份格"
            % (year, page_default)
        )
        # UI 选了未知年份时退回默认年份的识别框；
        # 档案年份格 bounds 优先，无档案退回固定 px
        legacy_region = YEAR_CELL_REGION_PX.get(
            year, YEAR_CELL_REGION_PX[YEAR_TARGET_TEXT]
        )
        region = self._region(u"year_cells", legacy_region, sub_key=year)

        # 1) 直接点该年份格：成功即进入数量修改（省掉一次存在性查询）
        if self.bridge.click_text_in_px_region(year, region):
            self._log(
                u"详情页识别到年份规格「%s」，点击选择年份" % year
            )
            self._goto(SELECT_QTY, u"已选择年份%s，修改数量…" % year)
            return

        # 2) 兜底：年份区域缺失但抢购按钮已渲染，
        #    仍尝试数量修改（数量状态有自己的兜底），再识别按钮
        button_region = self._button_region()
        button_ready = bool(self._button_time_hits())
        for texts in (BUY_NOW_TEXTS, SOLD_OUT_TEXTS):
            for t in texts:
                if self.bridge.text_exists_in_px_region(
                    t, button_region
                ):
                    button_ready = True
                    break
        # 2) 兜底：按钮已渲染且实际执行满宽限拍数（页面确实改版），
        #    才放行；宽限内即使按钮先出现也坚持等年份，防止跳过
        if button_ready and self._entry_ticks >= ENTRY_CONTROL_GRACE_TICKS:
            self._log(
                u"等待 %d 拍（约 %.1f 秒）仍无年份规格区域，按钮已出现，"
                u"跳过年份尝试数量修改"
                % (self._entry_ticks, self._entry_wait)
            )
            self._goto(SELECT_QTY, u"跳过年份，修改数量…")
            return

        # 3) 详情页加载中（含按钮先渲染但宽限未到）：动态等待
        self._entry_wait += dt
        self._entry_ticks += 1
        if self._entry_ticks % 50 == 0 and self._recover_if_left_detail():
            return
        if self._stuck_recover(ENTER_PRODUCT):
            return
        self._heartbeat_log(
            dt,
            u"等待详情页年份规格区域渲染（年份「%s」）…" % year,
        )
        self.status = u"等待详情页年份规格区域…"

    # ---------------- SELECT_QTY ----------------
    def _button_ready(self):
        """抢购按钮区是否已出现可识别内容（时间/立即抢购/售罄）"""
        if self._button_time_hits():
            return True
        region = self._button_region()
        for texts in (BUY_NOW_TEXTS, SOLD_OUT_TEXTS):
            for t in texts:
                if self.bridge.text_exists_in_px_region(t, region):
                    return True
        return False

    def _update_select_qty(self, dt, now):
        """
        年份确认后修改数量：读数量数字框（默认 2 瓶），点加号改为
        目标数量 QTY_TARGET（6 瓶）。
        - 读到 N<6：同一拍内连点 (6-N) 次加号（固定坐标，带抖动），
          下一拍复核数字；仍没到目标继续补点，累计上限 QTY_MAX_TAPS；
        - 读到 N>=6：放行到按钮识别；
        - 读不到数量（页面改版）：按钮已渲染就放行，否则动态等待。
        """
        if not self.bridge.is_connected():
            self._finish(
                False,
                u"无障碍服务未开启，请先到设置中开启后重新定时",
            )
            return

        value_region = self._region(
            u"qty_value", QTY_VALUE_REGION_PX
        )
        hits = self.bridge.find_regex_in_px_region(
            QTY_REGEX, value_region
        )
        # 兜底：档案数量区没读到数字时，用「数量」标签同一行的右侧带
        # 再读一次（防止旧档案的 qty_value 区域偏了）
        if not hits:
            label = self._profile_bounds(u"qty_label")
            if label and len(label) == 4:
                band = (label[2], label[1] - 10, 100000, label[3] + 10)
                hits = self.bridge.find_regex_in_px_region(
                    QTY_REGEX, band
                )
        value = None
        if hits:
            try:
                value = int(hits[0])
            except (ValueError, TypeError):
                value = None

        if value is not None:
            if value >= QTY_TARGET:
                self._log(
                    u"数量已为 %d 瓶，开始识别抢购按钮" % value
                )
                self._goto(READ_DETAIL, u"数量%d瓶，识别抢购按钮…" % value)
                return
            need = QTY_TARGET - value
            if self._qty_taps >= QTY_MAX_TAPS:
                self._log(
                    u"数量加号点击已达 %d 次上限（当前 %d 瓶），"
                    u"跳过数量直接识别按钮"
                    % (QTY_MAX_TAPS, value)
                )
                self._goto(READ_DETAIL, u"数量修改异常，识别抢购按钮…")
                return
            # 同一拍内连续点完需要的次数（加号节点无文字）：
            # 档案加号中心优先；没有档案时按"数字框右侧"推算加号，
            # 最后才退回 OPPO 固定中心（换机型时固定 px 不通用）。
            # 一次手势派发多点（新 APK），旧 APK 自动退回逐个点击。
            plus_center = self._profile_center(u"qty_plus")
            if plus_center is None:
                box = self._profile_bounds(u"qty_value") \
                    or QTY_VALUE_REGION_PX
                plus_center = (
                    int(box[2]) + 30,
                    (int(box[1]) + int(box[3])) // 2,
                )
            px, py = plus_center
            need = min(need, QTY_MAX_TAPS - self._qty_taps)
            done = self._tap_plus(px, py, need)
            self._qty_taps += done
            self._log(
                u"当前数量 %d 瓶，连续点击加号 %d 次（累计 %d 次），"
                u"改为 %d 瓶"
                % (value, done, self._qty_taps, QTY_TARGET)
            )
            self.status = u"修改数量 %d→%d…" % (value, QTY_TARGET)
            return

        # 读不到数字但档案里采到了加号区域：盲点 4 次（默认 2→6）
        # 后下一拍复核；只盲点一次，避免把数量加爆。
        plus_center = self._profile_center(u"qty_plus")
        if plus_center is not None and not self._qty_blind_done:
            self._qty_blind_done = True
            self._log(
                u"数量数字读不到，按档案加号盲点 %d 次（默认 2→%d）"
                % (QTY_TARGET - 2, QTY_TARGET)
            )
            self._tap_plus(plus_center[0], plus_center[1], QTY_TARGET - 2)
            self.status = u"数量盲点后复核…"
            return

        # 读不到数量：按钮已渲染且实际执行满宽限拍数（页面改版）才放行；
        # 宽限内坚持等数量控件，保证正常加载时一定改 6 瓶。
        # 用拍数而不是墙钟：后台被冻结时墙钟会跳几十秒，不能因此跳过改数量。
        if self._button_ready() \
                and self._entry_ticks >= ENTRY_CONTROL_GRACE_TICKS:
            self._log(
                u"等待 %d 拍（约 %.1f 秒）仍无数量控件，按钮已出现，"
                u"直接识别按钮" % (self._entry_ticks, self._entry_wait)
            )
            self._goto(READ_DETAIL, u"跳过数量，识别抢购按钮…")
            return
        self._entry_wait += dt
        self._entry_ticks += 1
        if self._entry_ticks % 50 == 0 and self._recover_if_left_detail():
            return
        if self._stuck_recover(ENTER_PRODUCT):
            return
        self._heartbeat_log(
            dt, u"等待详情页数量区域渲染…"
        )
        self.status = u"等待详情页数量区域…"

    # ---------------- READ_DETAIL ----------------
    def _update_read_detail(self, dt, now):
        """
        详情页按钮判定（按颜色 + 文字，不看上下位置）：
        - 灰色按钮（已售罄 / xx:xx投放 / xx:xx备货中）→ 不点；
        - 黄/橙色按钮（立即抢购）→ 点；
        - 取不到颜色（旧 APK/低版本）→ 退回纯文字判断。

        扫描减负：每拍必查「立即抢购」（关键路径）；
        「已售罄」与「投放时间」分拍轮流查——每拍从 3 次全树扫描
        降到 2 次，按钮变黄到第一击的发现延迟约减半。
        """
        self._read_phase = not self._read_phase
        snapshot = self._latest_screen_snapshot()
        recognition = snapshot.recognition if snapshot is not None else None
        buy_visible = (
            recognition.buy_text is not None
            if recognition is not None else self._any_text(BUY_NOW_TEXTS)
        )
        color = self._button_color_state() if buy_visible else None

        # 1) 可点：按钮文字是立即抢购，且颜色不是灰
        if buy_visible and color != u"gray":
            # 刚点回目标年份时，SKU 可能还在半刷新：连读两次都是可点才动手
            if self._buy_confirm_pending:
                self._buy_confirm_count += 1
                self.status = (
                    u"确认按钮状态 %d/2…" % self._buy_confirm_count
                )
                if self._buy_confirm_count < 2:
                    return
                self._buy_confirm_pending = False
                self._buy_confirm_count = 0
                self._log(u"按钮状态连读两次均可点，开始点击")
            # 能点到按钮 = 真实进展，清零「无进展」计数
            self._stuck_switches = 0
            hit = self._tap_buy()
            if hit is None and color == u"buy":
                center = self._button_center()
                if center is not None:
                    self._log(
                        u"文字未识别但按钮为黄/橙色，按按钮中心兜底点击"
                    )
                    self.bridge.tap_px(
                        center[0], center[1], TAP_JITTER_PX
                    )
                    hit = u"按钮中心"
            if hit is not None:
                self._gray_elapsed = 0.0
                self._log(u"识别到「%s」，立即点击购买" % hit)
                self._soldout_pending = False
                self._goto(
                    RAPID_BUY,
                    u"已点击购买，进入连点模式…",
                )
                # 第一下已在 READ 点出，下一次点击前先等一个
                # 独立随机的 0.00~0.09 秒
                self._rapid_wait_left = self.click_delay()
                # 本轮连点达到该随机次数后自动 back 重进刷新
                self._rapid_reenter_limit = rapid_reenter_count()
                self._log(
                    u"本轮自动重进阈值：连点 %d 次后切年份刷新"
                    % self._rapid_reenter_limit
                )
                return

        # 1b) 文字是立即抢购但按钮还是灰的（禁用态）：不点，等它变黄。
        #     持续灰色超过阈值说明这次加载没刷新，切年份刷新。
        if buy_visible and color == u"gray":
            self._gray_elapsed += dt
            if self._gray_elapsed >= BUTTON_GRAY_REENTER_SECONDS:
                self._gray_elapsed = 0.0
                self._log(
                    u"按钮持续灰色 %.1f 秒仍未变黄，切年份刷新"
                    % BUTTON_GRAY_REENTER_SECONDS
                )
                self._refresh_detail_in_place(u"按钮持续灰色")
                return
            self._heartbeat_log(
                dt, u"按钮为灰色（未开售/未刷新），等待变黄…"
            )
            self.status = u"按钮灰色，等待变黄…"
            return

        self._gray_elapsed = 0.0

        # 2) 已售罄：需二次确认——先切年份刷新，
        #    再次读到的按钮仍为售罄才结束（防 H5 缓存旧状态误判）。
        #    合并一次遍历（L2）+ 分拍检查（减负：单数拍查售罄）
        sold_out = False
        if recognition is not None:
            sold_out = recognition.sold_out
        elif self._read_phase:
            sold_out = self._sold_out_visible()
        if sold_out:
            if self._soldout_pending:
                self._log(
                    u"二次确认仍为「已售罄」，结束启动器"
                )
                self._finish(True, u"商品已售罄（二次确认），启动器结束")
                return
            self._soldout_pending = True
            self._log(
                u"首次识别到「已售罄」，切年份刷新后复核"
            )
            if not self._refresh_detail_in_place(u"售罄复核"):
                self._finish(
                    True,
                    u"商品已售罄（切年份不可用，未能二次复核，结束）",
                )
            return

        # 3) 开售时间（整段精确匹配，排除按钮上方的说明文字）
        #    分拍检查（减负：双数拍查时间）；连续 N 次读数一致即采信
        hits = []
        if recognition is not None:
            if recognition.sale_time:
                hits = [recognition.sale_time]
        elif not self._read_phase:
            hits = self._button_time_hits()
        if hits:
            hhmm = hits[0]
            # 动态稳定判断：不设固定等待，连续 N 次读数一致即采信；
            # 期间数值一旦变化立即重新计数
            if hhmm == self._last_time_hit:
                self._stable_count += 1
            else:
                self._last_time_hit = hhmm
                self._stable_count = 1
            if self._stable_count < STABLE_READ_COUNT:
                self.status = u"等待详情页时间稳定…"
                return
            # 读到有效时间，说明未售罄，撤销售罄复核标记
            self._soldout_pending = False
            self._handle_sale_time(hhmm, now)
            return

        # 4) 按钮尚未刷新/弹窗遮挡：不中止、不返回，无限等待，
        #    每 5 秒记心跳；按钮一出现立即处理（识别在 1 秒内）。
        #    但若用户误触离开了详情页（首页/社区/小茅运/我的 任意 tab），
        #    立即回 NAV 点 i购 → 经典 → 商品，而不是在别的页面空等。
        self._entry_ticks += 1
        if self._entry_ticks % 20 == 0 and self._recover_if_left_detail():
            return
        if self._stuck_recover(ENTER_PRODUCT):
            return
        self._heartbeat_log(
            dt,
            u"详情页等待按钮刷新/弹窗消失（不做任何点击）…",
        )
        self.status = u"详情页等待按钮刷新…"

    # ---------------- RAPID_BUY ----------------
    def _update_rapid_buy(self, dt, now):
        """
        抢购连点（严格 0.00~0.09 秒间隔，无轮次、无连击）：
        - 每点一次「立即抢购/立即购买」，就重新随机 0.00~0.09 秒
          （两位数字各自 0-9）再点下一次；
        - 等待期间只做倒计时，不做任何节点扫描，保证间隔不被 JNI
          耗时吃掉；
        - 每次点完立刻判两类界面变化（各一次合并遍历）：
          a) 安全组件（填字/点选）验证弹窗 → 立即停止点击，
             转 WAIT_VERIFY 等待人工验证，期间绝不再点任何按钮；
          b) 界面刷新成订单/支付页 → 抢购成功，上报后结束；
        - 识别到「已售罄」→ 切年份刷新后二次复核（唯一正常退出）。
        """
        if not self.bridge.is_connected():
            self._finish(
                False, u"无障碍服务未开启，请先到设置中开启后重新定时"
            )
            return

        # 1) 还没到下一次点击时刻：纯等待，不扫描
        if self._rapid_wait_left > 0.0:
            self._rapid_wait_left -= dt
            if self._rapid_wait_left > 0.0:
                self.status = (
                    u"连点等待中（已点 %d 次，剩 %.2f 秒）…"
                    % (self._rapid_click_count,
                       max(0.0, self._rapid_wait_left))
                )
                return

        # 3) 点一次（按钮区优先，失败退回全页节点点击）。
        # 点击后的弹窗/订单判断只接受「点击结束后才开始 dump」的快照；
        # 本拍若尚未采到，立即回退直接桥接，绝不拿点击前页面停手。
        sample_sequence = self._latest_sample_sequence()
        hit = self._tap_buy()
        clicked = hit is not None
        clicked_at = time.monotonic() if clicked else None
        snapshot = self._latest_screen_snapshot(
            after_sequence=sample_sequence if clicked else None,
            started_after=clicked_at,
        )
        recognition = snapshot.recognition if snapshot is not None else None

        # 3b) 售罄检查：点不中时必查（按钮文字消失）；点位正常时
        #     每 5 次点击才查一次，且合并一次遍历（L2）。
        if not clicked or self._rapid_click_count % 5 == 0:
            sold_out = (
                recognition.sold_out
                if recognition is not None else self._sold_out_visible()
            )
            if sold_out:
                self._soldout_pending = True
                self._log(
                    u"识别到「已售罄」，停止连点，"
                    u"切年份刷新后复核"
                )
                if not self._refresh_detail_in_place(u"售罄复核"):
                    self._finish(
                        True,
                        u"商品已售罄（切年份不可用，未能二次复核，结束）",
                    )
                return

        if clicked:
            self._rapid_click_count += 1
            if self._rapid_click_count == 1:
                self._log(
                    u"连点模式：每点一次后随机等 0.00~0.09 秒"
                    u"（X 各自 0-9）再点下一次，点击「%s」" % hit
                )
            elif self._rapid_click_count % 20 == 0:
                self._log(
                    u"连点中：已点击「立即抢购」%d 次"
                    % self._rapid_click_count
                )

        # 4) 点完立刻判界面变化：订单/支付页 → 成功（只上报不操作）
        order_page = (
            recognition.order_page
            if recognition is not None else self._order_page_visible()
        )
        if order_page:
            self._on_order_page()
            return

        # 5) 安全组件验证弹窗 → 立即停手等待人工验证
        verify_popup = (
            recognition.verify_popup
            if recognition is not None else self._verify_popup_visible()
        )
        if verify_popup:
            self._log(
                u"出现安全组件验证弹窗，立即停止点击，等待人工验证"
            )
            self._verify_elapsed = 0.0
            self._goto(WAIT_VERIFY, u"安全验证弹窗，等待人工处理…")
            return

        # 6) 并发提示（人数过多 Toast）：页面不变，继续点，只统计+节流日志。
        #    每 SOFT_HINT_CHECK_EVERY 次点击才多付一次全树扫描。
        soft_hint = False
        if clicked and self._rapid_click_count % SOFT_HINT_CHECK_EVERY == 0:
            soft_hint = (
                recognition.soft_hint
                if recognition is not None else self._soft_hint_visible()
            )
        if soft_hint:
            self._soft_hint_count += 1
            last = self._soft_hint_logged
            if last is None or (now - last).total_seconds() \
                    >= SOFT_HINT_LOG_INTERVAL:
                self._soft_hint_logged = now
                self._log(
                    u"出现「人数过多」类提示（第 %d 次），"
                    u"继续按 0.00~0.09 秒间隔点击" % self._soft_hint_count
                )

        # 7) 没点中：连续多次说明页面已变，回详情重新识别
        if not clicked:
            self._rapid_misses += 1
            if self._rapid_misses >= 3:
                self._log(
                    u"连续 %d 次未点到买入按钮，回详情重新识别"
                    % self._rapid_misses
                )
                self._goto(READ_DETAIL, u"重新识别买入按钮…")
                return
        else:
            self._rapid_misses = 0

        # 7.5) 页内刷新：成功点击达到随机阈值后，切年份往返刷新按钮
        #      （不离开详情页）。订单页/验证弹窗/售罄已在前面优先处理，
        #      这里只处理"页面无变化"的情况。
        if clicked and self._rapid_reenter_limit > 0 \
                and self._rapid_click_count >= self._rapid_reenter_limit:
            if self._rapid_reenter_rounds < RAPID_REENTER_MAX_ROUNDS:
                self._rapid_reenter_rounds += 1
                self._log(
                    u"已连点 %d 次（阈值 %d），切年份刷新后继续"
                    u"详情刷新（第 %d 轮）"
                    % (self._rapid_click_count,
                       self._rapid_reenter_limit,
                       self._rapid_reenter_rounds)
                )
                if not self._refresh_detail_in_place(u"连点达阈值，刷新 SKU"):
                    self._goto(READ_DETAIL, u"刷新失败，继续识别按钮…")
                return
            self._log(
                u"自动重进已达 %d 轮上限，停止重进继续连点"
                % RAPID_REENTER_MAX_ROUNDS
            )

        # 8) 安排下一次点击的独立随机间隔
        self._rapid_wait_left = self.click_delay()
        self.status = (
            u"已点 %d 次，%.2f 秒后点下一次…"
            % (self._rapid_click_count, self._rapid_wait_left)
        )

    def _on_order_page(self):
        """
        界面已刷新成订单/支付页（A 方案）：只上报记录，不做任何点击。
        同一场只上报一次，避免 READ↔RAPID 往返重复扣次。
        """
        if not self._buy_verified:
            self._buy_verified = True
            self._log(
                u"界面已刷新为订单/支付页，判定抢购成功，仅上报不操作"
            )
            if callable(getattr(self, "on_popup_success", None)):
                try:
                    self.on_popup_success()
                except Exception:
                    pass
        self._finish(True, u"已进入订单/支付页，请手动完成支付")

    # ---------------- WAIT_VERIFY ----------------
    def _update_wait_verify(self, dt, now):
        """
        安全组件（填字/点选）验证弹窗等待态：
        - 只观察，绝不点击（人工去完成验证）；
        - 每 VERIFY_POLL_INTERVAL 秒判一次：
          订单/支付页出现 → 上报成功，结束流程；
          验证弹窗消失且回到详情页 → 人工已关闭/完成，继续连点。
        """
        if not self.bridge.is_connected():
            self._finish(
                False, u"无障碍服务未开启，请先到设置中开启后重新定时"
            )
            return

        self._verify_elapsed += dt
        self._verify_total += dt
        if self._verify_elapsed < VERIFY_POLL_INTERVAL:
            self.status = u"等待人工完成安全验证…"
            return
        self._verify_elapsed = 0.0

        # 弹窗长时间无人处理：不能永远停在这里（会挡住后续场次），
        # 超时后切年份刷新（仍停在详情页，不返回上一层）。
        if self._verify_total >= VERIFY_TIMEOUT_SECONDS:
            self._log(
                u"安全验证弹窗持续 %.0f 秒未处理，切年份刷新"
                % self._verify_total
            )
            self._verify_total = 0.0
            self._refresh_detail_in_place(u"验证超时")
            return

        if self._order_page_visible():
            self._on_order_page()
            return

        if not self._verify_popup_visible() \
                and self.bridge.text_exists(u"数量"):
            self._log(u"验证弹窗已关闭，回到详情页，继续连点")
            self._rapid_wait_left = 0.0
            self._goto(RAPID_BUY, u"继续连点抢购…")
            return

        self.status = u"等待人工完成安全验证…"

    # ---------------- WAIT_TIME ----------------
    def _update_wait_time(self, dt, now):
        """列表等待开售整点。

        到点先保证 i茅台 在前台（等待期可能被回收/切走），再识别当前
        页面、节点确认进入：detail 直接走年份；list 节点点飞天（固定
        坐标仅兜底）；igou/home 交 NAV 快速接入；unknown 先拉起。
        每轮重新判定，天然重试，不盲目 goto。
        """
        # 预热：距开售 45~90 秒之间切一次年份，让 H5 先把该 SKU 的数据
        # 拉一遍（v1.8.2 起不再离开详情页）。每场只预热一次。
        if not self._preheated:
            remaining = (self.session_target - now).total_seconds()
            if PREHEAT_MIN_LEAD_SECONDS <= remaining <= PREHEAT_LEAD_SECONDS:
                self._preheated = True
                self._log(
                    u"距开售 %.0f 秒，先切一次年份预热 SKU…" % remaining
                )
                # 新模型不离开详情页：预热改成页内切到邻格年份，
                # 让 H5 把 SKU 数据先拉一遍；已经切过去了就跳过。
                if not self._left_target_year:
                    self._leave_target_year()
                return

        # 等待期间补做「切到邻格年份」：切失败也不返回上一层，只重试。
        # 5 秒一次，避免把等待期变成高频点击。
        if self._pending_switch and now < self.session_target:
            if self._reenter_next_at is None or now >= self._reenter_next_at:
                if self._leave_target_year():
                    self._pending_switch = False
                else:
                    self._reenter_next_at = now + timedelta(seconds=5.0)
            self.status = (
                u"等待开售整点 %s…"
                % format_time_ms(self.session_target)
            )
            return

        if now < self.session_target:
            self.status = u"等待开售整点 %s…" \
                % format_time_ms(self.session_target)
            return

        # 重进节流：两次刷新重进之间至少间隔 REENTER_MIN_INTERVAL
        if self._reenter_next_at is not None:
            if now < self._reenter_next_at:
                self.status = (
                    u"等待重进刷新（还剩 %.1f 秒）…"
                    % (self._reenter_next_at - now).total_seconds()
                )
                return
            self._reenter_next_at = None

        # 整点快速入页：不在详情页时，直接按完整商品名点一次
        # （1~2 次调用），不再做整页扫描；点中后只等「数量」出现。
        # 每个 WAIT 周期只尝试一次，失败再退回下面的页面判定。
        if not self._slot_fast_done:
            self._slot_fast_done = True
            if not self.bridge.text_exists(u"数量") \
                    and self._click_product():
                self._log(
                    u"开售整点到达，直接点击目标商品进入详情"
                    u"（零扫描，跳过页面判定）"
                )
                self._goto(WAIT_DETAIL, u"整点已到，等待详情页…")
                return

        page = self._current_page()

        if page == u"unknown":
            # 认不出页面（登录页/开屏广告/加载中）：限频拉起，
            # 每 1.5 秒最多一次；加载中等同首轮行为，不触发重校。
            last = self._last_launch_at
            if last is None or (now - last).total_seconds() >= 1.5:
                self._last_launch_at = now
                self._log(u"开售整点到达但页面不可识别，拉起 i茅台 并等待接入")
                if callable(self.on_launch_app):
                    self.on_launch_app()
            self.status = u"整点已到，等待 i茅台 页面…"
            return

        if page == u"detail":
            # 新模型：等待期一直停在详情页（用邻格年份占位）。
            # 到点把目标年份点回来，SKU 重新拉取 → 按钮刷新成「立即购买」。
            target_year = self.year_target or YEAR_TARGET_TEXT
            if self._pending_switch:
                # 等待期没切成功（还停在目标年份上）：整轮切一次触发刷新
                if self._switch_year():
                    self._pending_switch = False
                    self._log(
                        u"开售整点到达，补切年份刷新完成，确认数量"
                    )
                    self._goto(
                        SELECT_QTY, u"整点已到，切年份刷新后确认数量…"
                    )
                    self._buy_confirm_pending = True
                    self._buy_confirm_count = 0
                    return
            if self._click_year_cell(target_year):
                # 点回目标年份 = 一次真正的 SKU 切换，按钮随之刷新
                self._left_target_year = False
                self._log(
                    u"开售整点到达，点回目标年份 %s 刷新 SKU" % target_year
                )
                self._goto(SELECT_QTY, u"整点已到，点回年份并确认数量…")
                # SKU 刚切回来，按钮可能处于半刷新状态：连读两次再点
                self._buy_confirm_pending = True
                self._buy_confirm_count = 0
                return
            self._log(u"点不回目标年份，按当前页继续识别")
            self._goto(SELECT_YEAR, u"整点已在详情，识别年份规格…")
            return

        if page == u"list":
            center = self._list_ready()
            if center is None:
                # 列表未确认，下轮重试，不盲目点击（不重校）
                self.status = u"整点列表确认中…"
                return
            self.recorded_pos = center
            # 目标商品优先（档案卡位+全称），失败再按坐标兜底
            if self._click_product():
                self._log(
                    u"开售整点到达，节点点击目标商品进入，位置 (%d, %d)"
                    % center
                )
            elif self.recorded_pos is not None:
                # 节点失败：固定坐标兜底
                x, y = self.recorded_pos
                self._log(
                    u"节点点击失败，固定坐标兜底 tap (%d, %d)" % (x, y)
                )
                self.bridge.tap_px(x, y, TAP_JITTER_PX)
            self._goto(WAIT_DETAIL, u"整点已点商品，等待详情页…")
            return

        # igou/home：到点仍停在浅层，交 NAV 从当前页快速接入
        self._log(u"开售整点到达，当前在 %s，快速接入" % page)
        self._goto(NAVIGATE_IGOU, u"整点已到，快速接入…")

    # ---------------- WAIT_DETAIL ----------------
    def _update_wait_detail(self, dt, now):
        """
        整点快速入页后：等详情页渲染。
        只查「数量」是否出现（1 次调用），每 DETAIL_ENTER_POLL 秒查一次；
        超时先看按钮是否已渲染——渲染了就按详情页继续（YEAR 会预检按钮，
        不会误点）；按钮也没有才退回页面识别，避免点空后卡死。
        """
        if not self.bridge.is_connected():
            self._finish(
                False, u"无障碍服务未开启，请先到设置中开启后重新定时"
            )
            return

        self._detail_enter_elapsed += dt
        if self._detail_enter_next > 0.0:
            self._detail_enter_next -= dt
            self.status = u"等待详情页加载…"
            return
        self._detail_enter_next = DETAIL_ENTER_POLL

        if self.bridge.text_exists(u"数量"):
            self._log(u"已进入详情页，开始识别年份规格")
            self._goto(SELECT_YEAR, u"已进入商品，识别年份规格…")
            return

        if self._detail_enter_elapsed >= DETAIL_ENTER_TIMEOUT:
            # 超时不等于没进详情：「数量」行常比按钮晚渲染。先花一次扫描
            # 看按钮文字，已经出现就直接进 YEAR（YEAR 会先预检按钮状态，
            # 是投放时间会自己退回等待，不会误点）。这一步是为了避开
            # 「回 NAV 重新判页面再回来」那 3 秒——11-13 整点就是这么丢的。
            if self._any_text(BUY_NOW_TEXTS) or self._sold_out_visible():
                self._log(
                    u"未见「数量」但按钮已渲染，按详情页继续识别"
                )
                self._goto(SELECT_YEAR, u"按钮已渲染，识别年份规格…")
                return
            self._log(u"等待详情页超时，退回页面识别重进")
            self._goto(NAVIGATE_IGOU, u"详情未打开，重新接入…")
            return

        self.status = u"等待详情页加载…"

