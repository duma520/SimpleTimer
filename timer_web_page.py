# -*- coding: utf-8 -*-
"""Web 上墙的 HTML 页面（v4.1.0 新增）。

设计目标：当贝盒子的浏览器打开 ``http://<本机IP>:8630/wall`` 就当作一块表。

为什么页面是「纯静态 + 自己算」
------------------------------
页面只做两件事：定期拉 ``/api/wall`` 拿基准值、然后每帧本地推算。
理由见 ``timer_web_state`` 的模块注释（避免一秒一跳与轮询抖动漂移）。
所以这里**没有任何后端渲染逻辑**，``render_wall_page()`` 只是把占位符
换成常量，返回一整段字符串。

为什么要内联所有 CSS/JS
----------------------
盒子上的浏览器可能是很老的 Chromium（当贝 B1 是 Android 6/7），
外链资源、ES6 模块、``fetch`` 的 polyfill 都不可靠。全部内联 + ES5 语法
（``var`` / ``function``，不用箭头函数与模板字符串）是最稳的。

字体：不写死某一种商用字体。只用系统字体栈，并且**不引用「微软雅黑」**
（授权问题）；
在安卓盒子上会落到 Roboto / Noto Sans，都能正常显示数字。
"""
from __future__ import annotations

from typing import Optional

# 路由常量：服务端与页面共用，改一处就够
WALL_ROUTE = "/wall"
WALL_API_ROUTE = "/api/wall"

# 前端默认轮询间隔（毫秒）。只用于「校正基准」，不是显示刷新频率 ——
# 显示是每帧本地算的，所以这个值可以放得很松，1 秒足够。
DEFAULT_REFRESH_MS = 1000

# 防烧屏：每隔多少毫秒挪一次、挪多大
BURNIN_SHIFT_MS = 60000
BURNIN_SHIFT_PX = 4


WALL_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, user-scalable=no">
<!-- 两个都要写：老 WebView（当贝盒子 Android 6/7）认 apple- 前缀，
     新 Chromium 认不带前缀的，只写一个会在另一种上失效并报弃用警告 -->
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="icon" href="data:,">
<title>__APP__ - 上墙显示</title>
<style>
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%;
    background: #000; color: #4CAF50;
    overflow: hidden;
    /* 不指定需授权的商业字体（雅黑/苹方/方正/汉仪都不写），只用系统免费栈 */
    font-family: -apple-system, "Segoe UI", "Noto Sans SC",
                 "Source Han Sans SC", "HarmonyOS Sans SC", Roboto, Arial, sans-serif;
    -webkit-user-select: none; user-select: none;
    -webkit-tap-highlight-color: transparent;
  }
  /* 整个显示区做成一个可整体位移的容器，用于防烧屏像素移动 */
  #stage {
    position: absolute; top: 0; left: 0; right: 0; bottom: 0;
    display: -webkit-box; display: -webkit-flex; display: flex;
    -webkit-box-orient: vertical; -webkit-flex-direction: column;
    flex-direction: column;
    -webkit-box-pack: center; -webkit-justify-content: center;
    justify-content: center;
    -webkit-box-align: center; -webkit-align-items: center;
    align-items: center;
    /* 位移由 JS 改，过渡做慢一点，避免看着像闪 */
    -webkit-transition: -webkit-transform 2s ease-in-out;
    transition: transform 2s ease-in-out;
  }
  #time {
    /* 字号用 vw/vh 混合，任何分辨率/宽高比都填满且不溢出 */
    font-size: 34vh;
    line-height: 1;
    font-weight: 700;
    letter-spacing: 0.01em;
    white-space: nowrap;
    /* 数字等宽，秒变化时不会左右跳 */
    font-variant-numeric: tabular-nums;
    -webkit-font-feature-settings: "tnum" 1;
    font-feature-settings: "tnum" 1;
    text-align: center;
    text-shadow: 0 0 0.02em currentColor;
  }
  /* 时间串较长时间（含 AM/PM、日期）自动变小，靠 JS 加 class */
  #time.compact { font-size: 22vh; }
  #time.tiny    { font-size: 14vh; }

  #bar {
    width: 82%;
    height: 1.6vh;
    min-height: 8px;
    margin-top: 2.2vh;
    background: rgba(255, 255, 255, 0.10);
    border-radius: 1vh;
    overflow: hidden;
  }
  #bar.hidden { display: none; }
  #fill {
    height: 100%;
    width: 0%;
    background: currentColor;
    border-radius: 1vh;
    -webkit-transition: width 0.35s linear;
    transition: width 0.35s linear;
    opacity: 0.85;
  }
  #hint {
    position: absolute; left: 0; right: 0; bottom: 1.6vh;
    text-align: center;
    font-size: 1.6vh;
    color: #4a4a4a;
    -webkit-transition: opacity 1s;
    transition: opacity 1s;
  }
  #hint.gone { opacity: 0; }
  /* 断线提示：只在真的拿不到数据时出现，正常时不打扰 */
  #offline {
    position: absolute; top: 1.6vh; left: 0; right: 0;
    text-align: center; font-size: 1.8vh; color: #FF5252;
    display: none;
  }
  #offline.on { display: block; }
</style>
</head>
<body>
<div id="stage">
  <div id="time">--:--:--</div>
  <div id="bar" class="hidden"><div id="fill"></div></div>
</div>
<div id="hint">双击或按 F11 全屏</div>
<div id="offline">与主程序断开，正在重连…</div>

<script>
(function () {
  "use strict";

  var API = "__API__";
  var REFRESH_MS = __MS__;
  var SHIFT_MS = __SHIFT_MS__;
  var SHIFT_PX = __SHIFT_PX__;

  var elTime = document.getElementById("time");
  var elBar = document.getElementById("bar");
  var elFill = document.getElementById("fill");
  var elHint = document.getElementById("hint");
  var elOffline = document.getElementById("offline");
  var elStage = document.getElementById("stage");

  // 最近一次服务端基准。没有它时页面显示占位符。
  var last = null;
  // 本地收到基准的时刻（performance.now 基准的毫秒）
  var lastRecvAt = 0;

  // ---------------- 取数据 ----------------
  function load() {
    var xhr = new XMLHttpRequest();
    xhr.open("GET", API + "?t=" + (new Date().getTime()), true);
    xhr.timeout = 4000;
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      if (xhr.status === 200) {
        try {
          var d = JSON.parse(xhr.responseText);
          if (d && d.ok !== false) {
            last = d;
            lastRecvAt = nowMs();
            elOffline.className = "";
            applyStatic(d);
            return;
          }
        } catch (e) { /* 落到下面的断线分支 */ }
      }
      elOffline.className = "on";
    };
    xhr.onerror = function () { elOffline.className = "on"; };
    xhr.ontimeout = function () { elOffline.className = "on"; };
    try { xhr.send(); } catch (e) { elOffline.className = "on"; }
  }

  function nowMs() {
    if (window.performance && performance.now) return performance.now();
    return new Date().getTime();
  }

  // ---------------- 渲染 ----------------
  // 与桌面端一致的配色规则：服务端已经算好 stateColor
  function applyStatic(d) {
    document.body.style.color = d.stateColor || "#4CAF50";
    if (d.show_progress && d.mode === "countdown") {
      elBar.className = "";
    } else {
      elBar.className = "hidden";
    }
  }

  // 把秒数按 clock_format 变成字符串
  function fmt(sec, fmtKey) {
    if (sec < 0) sec = 0;
    var total = Math.floor(sec);
    var h = Math.floor(total / 3600);
    var m = Math.floor((total % 3600) / 60);
    var s = total % 60;
    var ms = Math.floor((sec - total) * 1000);
    var pad = function (n, w) {
      var str = String(n);
      while (str.length < w) str = "0" + str;
      return str;
    };
    if (fmtKey === "hm") {
      return pad(h, 2) + ":" + pad(m, 2);
    }
    if (fmtKey === "12h" || fmtKey === "12h_hm") {
      var h12 = h % 12;
      if (h12 === 0) h12 = 12;
      var ap = (h % 24) < 12 ? "AM" : "PM";
      if (fmtKey === "12h_hm") {
        return pad(h12, 2) + ":" + pad(m, 2) + " " + ap;
      }
      return pad(h12, 2) + ":" + pad(m, 2) + ":" + pad(s, 2) + " " + ap;
    }
    if (fmtKey === "ms") {
      return pad(h, 2) + ":" + pad(m, 2) + ":" + pad(s, 2) +
             "." + pad(ms, 3);
    }
    if (fmtKey === "datetime") {
      // 日期取浏览器本地日期（盒子与主机同一时区，够用）
      var d0 = new Date();
      return d0.getFullYear() + "-" + pad(d0.getMonth() + 1, 2) + "-" +
             pad(d0.getDate(), 2) + " " +
             pad(h, 2) + ":" + pad(m, 2) + ":" + pad(s, 2);
    }
    // 默认 24h
    return pad(h, 2) + ":" + pad(m, 2) + ":" + pad(s, 2);
  }

  // 当前应该显示多少秒：基准 + 从收到基准到现在的真实流逝
  function currentSeconds() {
    if (!last) return 0;
    var base = Number(last.base_seconds || 0);
    if (!last.advancing) return base;
    var drift = (nowMs() - lastRecvAt) / 1000;
    if (drift < 0) drift = 0;
    var v = last.direction === "down" ? (base - drift) : (base + drift);
    return v < 0 ? 0 : v;
  }

  var lastText = "";

  function tick() {
    if (!last) return;
    var sec = currentSeconds();
    var text = fmt(sec, last.clock_format || "24h");
    if (text !== lastText) {
      lastText = text;
      elTime.textContent = text;
      // 长文本自动缩小，避免溢出
      var n = text.length;
      if (n > 19) {
        elTime.className = "tiny";
      } else if (n > 11) {
        elTime.className = "compact";
      } else {
        elTime.className = "";
      }
    }
    // 进度条：倒计时按 (总-剩余)/总
    if (last.show_progress && last.mode === "countdown") {
      var total = Number(last.total_seconds || 0);
      var pct = 0;
      if (total > 0) {
        pct = (total - sec) * 100 / total;
      }
      if (pct < 0) pct = 0;
      if (pct > 100) pct = 100;
      elFill.style.width = pct.toFixed(1) + "%";
    }
  }

  // ---------------- 防烧屏 ----------------
  // 每隔 SHIFT_MS 把整个显示区挪几像素，绕一个小方框，永远不压在原位。
  var shiftIdx = 0;
  function shift() {
    var offs = [
      [0, 0], [SHIFT_PX, 0], [SHIFT_PX, SHIFT_PX],
      [0, SHIFT_PX], [-SHIFT_PX, SHIFT_PX], [-SHIFT_PX, 0],
      [-SHIFT_PX, -SHIFT_PX], [0, -SHIFT_PX], [SHIFT_PX, -SHIFT_PX]
    ];
    var p = offs[shiftIdx % offs.length];
    shiftIdx++;
    elStage.style.transform =
      "translate(" + p[0] + "px," + p[1] + "px)";
  }

  // ---------------- 全屏 ----------------
  function toggleFS() {
    var el = document.documentElement;
    if (!document.fullscreenElement &&
        !document.webkitFullscreenElement) {
      if (el.requestFullscreen) {
        el.requestFullscreen();
      } else if (el.webkitRequestFullscreen) {
        el.webkitRequestFullscreen();
      }
    } else {
      if (document.exitFullscreen) {
        document.exitFullscreen();
      } else if (document.webkitExitFullscreen) {
        document.webkitExitFullscreen();
      }
    }
  }

  document.addEventListener("keydown", function (e) {
    if (e.key === "F11") { e.preventDefault(); toggleFS(); }
    if (e.keyCode === 122) { e.preventDefault(); toggleFS(); }
  });
  document.addEventListener("dblclick", function () { toggleFS(); });

  // 点一下隐藏底部提示，别让它一直亮着
  document.addEventListener("click", function () {
    elHint.className = "gone";
  });
  setTimeout(function () { elHint.className = "gone"; }, 8000);

  // ---------------- 启动 ----------------
  load();
  setInterval(load, REFRESH_MS);
  // 每帧算，保证秒数是平滑走的（盒子性能足够，纯文本更新）
  function loop() {
    tick();
    if (window.requestAnimationFrame) {
      requestAnimationFrame(loop);
    } else {
      setTimeout(loop, 100);
    }
  }
  loop();
  setInterval(shift, SHIFT_MS);
})();
</script>
</body>
</html>
"""


def render_wall_page(app_name: str = "多功能计时器",
                     refresh_ms: int = DEFAULT_REFRESH_MS,
                     shift_ms: int = BURNIN_SHIFT_MS,
                     shift_px: int = BURNIN_SHIFT_PX) -> str:
    """生成 /wall 页面 HTML。

    只做占位符替换，不查任何状态 —— 页面自己去 /api/wall 拉，
    这样右上角的「断开重连」提示才能真实反映连接情况。
    """
    try:
        ms = max(300, int(refresh_ms or DEFAULT_REFRESH_MS))
    except (TypeError, ValueError):
        ms = DEFAULT_REFRESH_MS
    try:
        sms = max(5000, int(shift_ms or BURNIN_SHIFT_MS))
    except (TypeError, ValueError):
        sms = BURNIN_SHIFT_MS
    try:
        spx = max(0, int(shift_px if shift_px is not None else BURNIN_SHIFT_PX))
    except (TypeError, ValueError):
        spx = BURNIN_SHIFT_PX

    html = WALL_HTML
    html = html.replace("__APP__", _escape(str(app_name or "多功能计时器")))
    html = html.replace("__API__", WALL_API_ROUTE)
    html = html.replace("__MS__", str(ms))
    html = html.replace("__SHIFT_MS__", str(sms))
    html = html.replace("__SHIFT_PX__", str(spx))
    return html


def _escape(text: str) -> str:
    """只做 HTML 标题需要的转义，避免程序名里的特殊字符破坏页面"""
    return (text.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;"))
