# -*- coding: utf-8 -*-
"""Web 上墙的共享状态（v4.1.0 新增）。

为什么单独一个模块
------------------
HTTP 服务跑在后台线程里，需要读主线程（Qt）维护的计时状态。
如果把状态直接挂在 ``TimerWindow`` 上，HTTP 线程就不得不持有窗口对象引用 ——
窗口销毁时存在竞态；而且 ``timer_web_server`` / ``timer_web_page`` 就不得不
import PySide6，一旦在没有 QApplication 的场景（例如单独跑服务调页面）导入就炸
（这条约定是从 ``Mahjong_Calculator`` 的 ``mahjong_wall_web.py`` 学来的，
那边踩过同样的坑）。

所以本模块**只依赖标准库**，任何模块都可以安全 import。

时间为什么用「基准值 + 本地推算」
--------------------------------
秒级推送有两个坑，实测都会踩到：

1. 每秒推一次「当前秒数」，浏览器显示会一秒跳一格，不是平滑走；
2. 靠浏览器自己每秒加 1，会因为轮询延迟、标签页切后台降频而累积漂移，
   跑了半小时能差出好几秒。

做法是：主程序每收到一次 ``update_signal`` 就把
「那一瞬间的秒数」+「那一瞬间的服务器时间戳」一起写进来；
浏览器拿到后按 ``(now - server_ms) / 1000`` 自己在本地推算，
于是显示是连续的，基准又每秒被真实值校正一次，误差不累积。

线程安全
--------
HTTP 线程读、Qt 主线程写，全部走一把 ``threading.Lock``。
对外只暴露 ``snapshot()``（返回深拷贝的 dict）与几个 ``update_*()``，
不允许外部直接摸 ``_data``。
"""
from __future__ import annotations

import threading
import time
import re
from typing import Any, Dict, Optional

# 状态取值，与 TimerWindow.timer_state / countdown_state 完全一致
STATE_STOPPED = "stopped"
STATE_RUNNING = "running"
STATE_PAUSED = "paused"

# 模式取值
MODE_IDLE = "idle"
MODE_TIMER = "timer"          # 正向计时
MODE_COUNTDOWN = "countdown"  # 倒计时

# 颜色主题（与桌面 TimeDisplayWindow.update_time_style 同一套）
STATE_COLORS = {
    STATE_STOPPED: "#2196F3",   # 蓝
    STATE_RUNNING: "#4CAF50",   # 绿
    STATE_PAUSED: "#FF9800",    # 橙
}

# 桌面上「纯时间显示」窗口可选手动配色（右键菜单里的蓝/绿/红/白）
THEME_COLORS = {
    "blue": "#2196F3",
    "green": "#4CAF50",
    "red": "#F44336",
    "white": "#FFFFFF",
}

# 允许的时钟显示格式，与设置页下拉框 data 值一一对应
CLOCK_FORMATS = ("24h", "12h", "hm", "12h_hm", "ms", "datetime")

# 自定义颜色（桌面右键「自定义颜色...」选出来的 #RRGGBB）
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")



def _now_ms() -> int:
    """当前服务器时间（毫秒）。用 time.time() 而不是 monotonic()：
    浏览器和服务器是两个进程，只有墙钟时间才对得上。"""
    return int(time.time() * 1000)


class WebWallState:
    """Web 上墙状态容器（线程安全）"""

    def __init__(self, app_name: str = "多功能计时器",
                 app_version: str = "") -> None:
        self._lock = threading.Lock()
        self._data: Dict[str, Any] = {
            # ---- 计时本体
            "mode": MODE_IDLE,
            "state": STATE_STOPPED,
            # 基准秒数：server_ms 那一刻的显示秒数（倒计时=剩余，计时=已用）
            "base_seconds": 0.0,
            "server_ms": _now_ms(),
            # 倒计时总时长，用于算进度；计时模式为 0
            "total_seconds": 0,
            "progress": 0,
            # ---- 显示配置
            "clock_format": "24h",
            "color_theme": "auto",
            "show_progress": True,
            # ---- 元信息
            "app_name": app_name or "多功能计时器",
            "app_version": app_version or "",
            "server_started_ms": _now_ms(),
            "revision": 0,
        }

    # ------------------------------------------------------------------ 写
    def update_clock(self, mode: str, state: str, seconds: float,
                     total_seconds: Optional[float] = None,
                     progress: Optional[int] = None) -> None:
        """主程序每收到一次秒级信号就调一次。

        参数
        ----
        mode            ``timer`` / ``countdown`` / ``idle``
        state           ``stopped`` / ``running`` / ``paused``
        seconds         当前应显示的秒数（倒计时给剩余，计时给已用）
        total_seconds   倒计时总时长；计时模式传 0 或 None
        progress        0~100；不传则由 seconds / total_seconds 反算
        """
        sec = float(seconds or 0)
        if sec < 0:
            sec = 0.0
        total = 0
        if total_seconds is not None:
            try:
                total = max(0, int(total_seconds))
            except (TypeError, ValueError):
                total = 0

        if progress is None:
            if mode == MODE_COUNTDOWN and total > 0:
                progress = int((total - sec) * 100 / total)
            else:
                progress = 0
        try:
            prog = max(0, min(100, int(progress)))
        except (TypeError, ValueError):
            prog = 0

        with self._lock:
            self._data["mode"] = mode if mode in (
                MODE_TIMER, MODE_COUNTDOWN, MODE_IDLE) else MODE_IDLE
            self._data["state"] = state if state in STATE_COLORS else STATE_STOPPED
            self._data["base_seconds"] = sec
            self._data["server_ms"] = _now_ms()
            self._data["total_seconds"] = total
            self._data["progress"] = prog
            self._data["revision"] += 1

    def reset(self) -> None:
        """回到空闲（窗口关闭 / 程序退出前调用）"""
        with self._lock:
            self._data.update({
                "mode": MODE_IDLE,
                "state": STATE_STOPPED,
                "base_seconds": 0.0,
                "server_ms": _now_ms(),
                "total_seconds": 0,
                "progress": 0,
                "revision": self._data["revision"] + 1,
            })

    def set_config(self, clock_format: Optional[str] = None,
                   color_theme: Optional[str] = None,
                   show_progress: Optional[bool] = None) -> None:
        """改显示配置（改设置页 / 右键菜单时调）"""
        with self._lock:
            if clock_format is not None:
                self._data["clock_format"] = (
                    clock_format if clock_format in CLOCK_FORMATS else "24h")
            if color_theme is not None:
                self._data["color_theme"] = str(color_theme or "auto")
            if show_progress is not None:
                self._data["show_progress"] = bool(show_progress)
            self._data["revision"] += 1

    # ------------------------------------------------------------------ 读
    def snapshot(self) -> Dict[str, Any]:
        """给 /api/wall 用的完整快照（深拷贝，调用方随便改都不会污染内部）"""
        with self._lock:
            data = dict(self._data)
        data["stateColor"] = self._resolve_color(data)
        data["direction"] = ("down" if data["mode"] == MODE_COUNTDOWN else "up")
        data["advancing"] = data["state"] == STATE_RUNNING
        data["serverMs"] = _now_ms()
        return data

    def _resolve_color(self, data: Dict[str, Any]) -> str:
        """配色优先级：手动主题 > 状态自动色。

        与桌面端一致：``color_theme == 'auto'`` 时按状态取色，
        否则用用户右键菜单里选定的固定颜色。
        也接受 ``#RRGGBB`` 形式的自定义颜色（桌面对话框选出来的那种）。
        """
        theme = str(data.get("color_theme") or "auto")
        if theme in THEME_COLORS:
            return THEME_COLORS[theme]
        if _HEX_COLOR_RE.match(theme):
            return theme.upper()
        return STATE_COLORS.get(data.get("state", STATE_STOPPED),
                                STATE_COLORS[STATE_STOPPED])



# 全局单例：主程序与 HTTP 服务共用同一份
DEFAULT_STATE = WebWallState()
