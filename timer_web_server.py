# -*- coding: utf-8 -*-
"""Web 上墙的 HTTP 服务（v4.1.0 新增）。

结构照搬 ``Mahjong_Calculator`` 里已经跑通的 ``ApiServer``（那只鞋合脚，
没必要重新设计），但只保留两个路由：

    GET /wall        → 上墙页面（黑底大数字）
    GET /api/wall    → 状态 JSON（基准秒数 + 服务器时间戳）

设计要点
--------
1. **静音**：盒子浏览器刷新页面、切后台、关标签页都会直接把 TCP 连接掐断，
   标准库会在 ``handle_one_request`` 里抛 ``ConnectionResetError`` 并打印一整屏
   traceback。那是噪声不是故障（麻将项目实测过），所以继承
   ``QuietHTTPServer`` 把这类错误吞掉，其余异常照常打印。
2. **不 import PySide6**：本模块与 ``timer_web_page`` / ``timer_web_state``
   都只依赖标准库，可以在没有 QApplication 的场合单独导入（例如写脚本验证页面）。
3. **端口被占用要如实告知**：``start()`` 会从请求端口往后自动递增（规则沿用
   Media_Wall：默认端口 + 20 为上限），但递增**绝不静默** —— ``auto_shifted``
   置 True、``port_shift_note`` 写人话原因，主程序必须把它显示在设置页里。
   （这条是本机反复踩过的坑：端口冲突后程序看起来"启动了"，其实服务没起来，
   或者悄悄换了端口，用户还照旧端口去盒子上打开，打不开也不知道为什么。）
4. **局域网可达**：绑定 ``0.0.0.0`` 而不是 ``127.0.0.1``，否则盒子打不开。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from timer_web_page import (
    DEFAULT_REFRESH_MS,
    WALL_API_ROUTE,
    WALL_ROUTE,
    render_wall_page,
)
from timer_web_state import WebWallState

DEFAULT_HOST = "0.0.0.0"
# 8630：避开麻将工具占着的 8080，也不是常用 Web 端口，撞车概率低
DEFAULT_PORT = 8630
# 端口被占用时继续往后试多少个：沿用 Media_Wall 的规则「默认端口 + 20」
DEFAULT_MAX_PORT_SCAN = 20

# 客户端断开类错误：只当噪声，不打 traceback
CLIENT_GONE_ERRORS: Tuple[type, ...] = (
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
    TimeoutError,
)


def local_ip() -> str:
    """取本机在局域网里的 IP（供设置页显示可访问地址）。

    用 UDP ``connect`` 探路：UDP 不发包，只是让系统选出「去外网会走哪张网卡」，
    因此不会真的产生网络流量。取不到就退回 127.0.0.1（不影响服务本身）。
    """
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.3)
        sock.connect(("223.5.5.5", 80))
        return str(sock.getsockname()[0])
    except Exception:                      # noqa: BLE001
        return "127.0.0.1"
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:              # noqa: BLE001
                pass


class QuietHTTPServer(ThreadingHTTPServer):
    """把「客户端主动断开」当噪声处理，其余异常照常抛出/打印。

    ★ 端口复用必须按平台分开（这是 Windows 的坑，不处理会静默出事）：
    Linux 上 ``allow_reuse_address``（SO_REUSEADDR）只是允许「TIME_WAIT 残留的
    端口立刻重用」，语义是安全的；**Windows 上同名选项语义完全不同** ——
    它允许两个进程绑定同一个端口，内核把连接随机分给其中之一。
    结果就是：服务「启动成功」了，但盒子的一半请求打到了别的程序上，
    或者反过来别的程序收不到请求，现象非常像“网络时好时坏”。
    所以 Windows 必须改用 SO_EXCLUSIVEADDRUSE，让绑定失败如实报错，
    由用户去换端口（``start()`` 会把错误文案给设置页显示）。
    """

    daemon_threads = True
    # ★ Windows 上必须为 False：socketserver 的 server_bind() 见到 True 就会设
    #   SO_REUSEADDR，而 Windows 的 SO_REUSEADDR 与 SO_EXCLUSIVEADDRUSE 互斥，
    #   先设后者再被前者覆盖会直接抛 WinError 10022（实测）。
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            # Windows：独占绑定，端口被别人占着时绑定必须失败（而不是共享端口）
            try:
                self.socket.setsockopt(socket.SOL_SOCKET,
                                       socket.SO_EXCLUSIVEADDRUSE, 1)
            except (AttributeError, OSError):
                pass
        super().server_bind()

    def handle_error(self, request, client_address):   # noqa: D401
        exc = sys.exc_info()[1]
        if isinstance(exc, CLIENT_GONE_ERRORS):
            return
        super().handle_error(request, client_address)


class WallHandler(BaseHTTPRequestHandler):
    """只处理 /wall 与 /api/wall"""

    server_version = "SimpleTimerWall/1.0"
    protocol_version = "HTTP/1.1"

    # 由 WallServer.start() 注入（实时回查，避免复制导致改配置要重启）
    wall_owner: Any = None

    # ---- 基础工具
    def log_message(self, fmt, *args):        # noqa: A003
        # 默认实现会往 stderr 打每一行访问日志；盒子每秒轮询一次会刷屏
        if getattr(self.server, "verbose", False):
            sys.stderr.write("[wall] %s - %s\n" % (self.address_string(), fmt % args))

    def handle_one_request(self):             # noqa: N802
        try:
            super().handle_one_request()
        except CLIENT_GONE_ERRORS:
            self.close_connection = True

    def _send(self, body: str, status: int = 200,
              ctype: str = "text/html; charset=utf-8") -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        # 页面与数据一并不缓存：程序升级后盒子还拿旧页面会看起来像「功能没实现」
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except Exception:                     # noqa: BLE001
            pass

    def _json(self, obj: Dict[str, Any], status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False)
        self._send(body, status, "application/json; charset=utf-8")

    # ---- 路由
    def do_GET(self):                         # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        owner = self.wall_owner

        if path == WALL_ROUTE:
            app_name = "多功能计时器"
            if owner is not None:
                try:
                    app_name = owner.app_name
                except Exception:             # noqa: BLE001
                    pass
            self._send(render_wall_page(
                app_name,
                refresh_ms=getattr(owner, "refresh_ms", DEFAULT_REFRESH_MS),
            ))
            return

        if path == WALL_API_ROUTE:
            if owner is None or owner.state is None:
                self._json({"ok": False, "error": "服务未就绪"}, 503)
                return
            try:
                data = owner.state.snapshot()
            except Exception as exc:          # noqa: BLE001
                self._json({"ok": False, "error": repr(exc)}, 500)
                return
            data["ok"] = True
            self._json(data)
            return

        # 根路径给个指路页，避免用户只输 IP 看到 404 以为坏了
        if path == "/":
            self._send(
                "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<title>多功能计时器 · Web 上墙</title>"
                "<style>body{background:#111;color:#ddd;font-family:sans-serif;"
                "padding:40px;line-height:1.9}h1{color:#4CAF50}a{color:#4FC3F7}"
                "</style></head><body><h1>多功能计时器 · Web 上墙</h1>"
                "<p>上墙显示请打开：<a href='%s'>%s</a></p>"
                "<p>状态数据接口：<a href='%s'>%s</a></p>"
                "</body></html>" % (WALL_ROUTE, WALL_ROUTE,
                                    WALL_API_ROUTE, WALL_API_ROUTE))
            return

        # 浏览器会主动来要 /favicon.ico；直接给 204 而不是 404，
        # 免得盒子的控制台里永远挂一条红字报错（不影响功能，但很碍眼）
        if path in ("/favicon.ico", "/apple-touch-icon.png"):
            self.send_response(204)
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        self._json({"ok": False, "error": "未知路径: %s" % path}, 404)

    def do_HEAD(self):                        # noqa: N802
        # 有些盒子浏览器会先发 HEAD 探活
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path in (WALL_ROUTE, WALL_API_ROUTE, "/"):
            self.send_response(200)
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class WallServer:
    """Web 上墙服务（可启停，端口可改）"""

    def __init__(self, state: WebWallState,
                 host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 app_name: str = "多功能计时器",
                 refresh_ms: int = DEFAULT_REFRESH_MS,
                 verbose: bool = False,
                 max_port_scan: int = DEFAULT_MAX_PORT_SCAN) -> None:
        self.state = state
        self.host = host or DEFAULT_HOST
        self.port = int(port or DEFAULT_PORT)
        # requested_port = 用户/设置里写的端口；port_actual = 真正监听上的端口。
        # 两者不同就说明发生了自动递增，界面必须把这个差异说出来。
        self.requested_port = self.port
        self.max_port_scan = max(0, int(max_port_scan))
        self.auto_shifted = False
        self.port_shift_note = ""
        self.app_name = app_name or "多功能计时器"
        self.refresh_ms = refresh_ms or DEFAULT_REFRESH_MS
        self.verbose = bool(verbose)
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.last_error: str = ""

    # ---- 状态查询
    @property
    def running(self) -> bool:
        return self._httpd is not None

    @property
    def port_actual(self) -> int:
        """实际监听端口（传 0 让系统分配时用得上）"""
        if self._httpd is None:
            return self.port
        try:
            return int(self._httpd.server_address[1])
        except Exception:                     # noqa: BLE001
            return self.port

    @property
    def urls(self) -> List[str]:
        """可在浏览器打开的地址清单（局域网 IP 优先）"""
        p = self.port_actual
        ip = local_ip()
        if ip and ip != "127.0.0.1":
            return ["http://%s:%d%s" % (ip, p, WALL_ROUTE),
                    "http://127.0.0.1:%d%s" % (p, WALL_ROUTE)]
        return ["http://127.0.0.1:%d%s" % (p, WALL_ROUTE)]

    @property
    def url(self) -> str:
        return self.urls[0]

    # ---- 生命周期
    def _candidate_ports(self) -> List[int]:
        """从请求端口开始，依次往后排的候选端口（含请求端口本身）。

        上限沿用 Media_Wall 定下的规则：「默认端口 + 20」，即最多再往后试
        ``max_port_scan`` 个。超出 65535 的部分直接截掉。
        """
        start = int(self.port)
        last = min(65535, start + self.max_port_scan)
        return list(range(start, last + 1))

    @staticmethod
    def _is_port_busy(exc: BaseException) -> bool:
        """判断 OSError 是不是「端口被占用」（跨平台）。

        Windows: WinError 10048；Linux/macOS: errno 98 / 48。
        注意 Windows 上我们用了 SO_EXCLUSIVEADDRUSE，重复绑定报的正是 10048。
        """
        return getattr(exc, "errno", None) in (48, 98, 10048)

    def start(self) -> bool:
        """启动服务。成功返回 True；失败返回 False 并把原因写进 ``last_error``，
        调用方必须把它显示出来 —— 静默失败会让用户以为一切正常。

        **端口被占用时自动往后递增**（规则照 Media_Wall：默认端口 + 20 为上限）。
        递增后 ``port_actual`` 会变大，``auto_shifted`` 为 True，
        ``port_shift_note`` 里有人话说明；调用方必须把这条说明显示出来，
        否则用户还按旧端口去盒子上打开，会打不开却不知道为什么。
        """
        if self._httpd is not None:
            return True
        self.last_error = ""
        self.auto_shifted = False
        self.port_shift_note = ""
        self.requested_port = int(self.port)

        handler = type("_WallHandler", (WallHandler,), {
            "wall_owner": self,
        })

        candidates = self._candidate_ports()
        skipped: List[int] = []
        other_error = ""

        for idx, candidate in enumerate(candidates):
            try:
                httpd = QuietHTTPServer((self.host, candidate), handler)
            except OSError as exc:
                if self._is_port_busy(exc):
                    skipped.append(candidate)
                    # 还有下一个候选就继续试；已经试到上限才算失败
                    if idx < len(candidates) - 1:
                        continue
                    self.last_error = (
                        "端口 %s 全都被占用（已从 %d 试到 %d），"
                        "请在设置页换一个端口"
                        % ("、".join(str(p) for p in skipped),
                           candidates[0], candidates[-1]))
                    return False
                # 非「占用」类错误（地址不可用、权限不足等）：重试同款错误没意义
                other_error = "启动失败: %s" % exc
                self.last_error = other_error
                return False
            except Exception as exc:          # noqa: BLE001
                self.last_error = "启动失败: %r" % (exc,)
                return False

            # 绑定成功
            httpd.verbose = self.verbose
            self._httpd = httpd
            self.port = candidate
            if candidate != self.requested_port:
                self.auto_shifted = True
                self.port_shift_note = (
                    "端口 %d 已被占用，已自动改用 %d（设置里的端口仍是 %d，"
                    "关掉占用它的程序后重启本程序即可回到原端口）"
                    % (self.requested_port, candidate, self.requested_port))
            th = threading.Thread(target=httpd.serve_forever,
                                  kwargs={"poll_interval": 0.3},
                                  name="SimpleTimerWall", daemon=True)
            self._thread = th
            th.start()
            return True

        # 候选列表为空（理论上不会发生：requested 本身总在列表里）
        self.last_error = other_error or "启动失败: 没有可用端口"
        return False

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        th, self._thread = self._thread, None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:                 # noqa: BLE001
                pass
            try:
                httpd.server_close()
            except Exception:                 # noqa: BLE001
                pass
        if th is not None and th.is_alive():
            try:
                th.join(timeout=2.0)
            except Exception:                 # noqa: BLE001
                pass

    def restart(self, port: Optional[int] = None) -> bool:
        """改端口重启（设置页改了端口时调）"""
        self.stop()
        if port is not None:
            try:
                self.port = int(port)
            except (TypeError, ValueError):
                pass
            self.requested_port = self.port
        return self.start()
