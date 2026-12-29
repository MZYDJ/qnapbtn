#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qnapbtn - QNAP 前面板按键触发守护进程（fnOS）

不依赖第三方库，直接读取 /dev/input/eventX 的 input_event 结构体。
仅监听 EV_KEY 事件的按下（value=1），按 cooldown 做去抖。
"""

import atexit
import glob
import html
import json
import os
import signal
import socketserver
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import pwd
except ImportError:  # 非 POSIX 环境（本地调试）
    pwd = None

# struct input_event { struct timeval time; __u16 type; __u16 code; __s32 value; }
# 注意：'<' 前缀会强制使用标准尺寸，'l' 恒定 4 字节，写成 "<llHHi" 只有 16 字节。
# 这里用 'q'（8 字节）显式表示 timeval 的两个 64 位字段，总长 24。
EVENT_FMT = "<qqHHi"
EVENT_SIZE = struct.calcsize(EVENT_FMT)  # 24

EV_SYN = 0
EV_KEY = 1

KEY_CODES = {
    "BTN_0": 0x100,
    "BTN_1": 0x101,
    "BTN_2": 0x102,
    "BTN_3": 0x103,
}

MAX_LOG_BYTES = 1024 * 1024
LOG_LOCK = threading.Lock()

SETPRIV = "/usr/bin/setpriv"
DEFAULT_CTL_SOCKET = "/run/qnapbtn/ctl.sock"


def log(msg, logfile=None):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    with LOG_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
        if not logfile:
            return
        try:
            if os.path.getsize(logfile) > MAX_LOG_BYTES:
                os.replace(logfile, logfile + ".1")
        except OSError:
            pass
        try:
            with open(logfile, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def read_config(path):
    cfg = {
        "enabled": "1",
        "device_name": "qnap8528",
        "button": "BTN_2",
        "cooldown": "3",
        "command": "",
        "action": "command",
        "unit": "",
        "boot_stop": "0",
        "led": "qnap8528::usb",
        "led_mode": "solid",
        "led_blink_ms": "200",
        "http_port": "",
        "debug": "0",
        "cmd_user": "root",
        "ctl_socket": "",
    }
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                cfg[key.strip()] = value.strip()
    except OSError as e:
        log("读取配置失败：%r" % (e,))
    return cfg


def find_device(dev_name):
    """按输入设备名查找 /dev/input/eventN，返回 (设备路径, sysfs 目录)。"""
    for sysdir in sorted(glob.glob("/sys/class/input/input*")):
        try:
            with open(os.path.join(sysdir, "name"), "r") as f:
                name = f.read().strip()
        except OSError:
            continue
        if name != dev_name:
            continue
        events = sorted(os.path.basename(p) for p in glob.glob(os.path.join(sysdir, "event*")))
        if events:
            return "/dev/input/" + events[0], sysdir
    return None, None


class Led:
    """前面板 LED 指示灯：命令执行期间点亮（或闪烁），结束后熄灭。

    mode: solid=常亮 / blink=闪烁 / off=不用指示灯
    计数式运行状态：并发触发时等最后一个命令结束才熄灭。
    """

    def __init__(self, name, mode, blink_ms, debug, logfile):
        self.dir = os.path.join("/sys/class/leds", name)
        self.mode = mode if mode in ("solid", "blink", "off") else "solid"
        self.blink_ms = blink_ms
        self.debug = debug
        self.logfile = logfile
        self.lock = threading.Lock()
        self.running = 0
        self.locked = False
        self.available = os.path.isdir(self.dir)
        if self.mode == "off":
            return
        if not self.available:
            log("未找到指示灯 %s，跳过指示灯功能" % self.dir, logfile)
        else:
            log(
                "指示灯 %s（%s），模式=%s，当前亮度=%s"
                % (self.dir, name, self.mode, self._read("brightness")),
                logfile,
            )

    def _read(self, rel):
        try:
            with open(os.path.join(self.dir, rel), "r") as f:
                return f.read().strip()
        except OSError:
            return "?"

    def _write(self, rel, value):
        try:
            with open(os.path.join(self.dir, rel), "w") as f:
                f.write(str(value))
            return True
        except OSError as e:
            log("写 LED %s=%s 失败：%r" % (rel, value, e), self.logfile)
            return False

    def _off(self):
        self._write("trigger", "none")
        self._write("brightness", 0)

    def _on_value(self):
        """点亮时写多少。qnap8528 的节点 max_brightness 有的是 1、有的是 2
        （hdd/status 是 0/1/2 三档），写 1 在 max=2 的节点上只是"半亮"。"""
        try:
            n = int(self._read("max_brightness"))
        except (TypeError, ValueError):
            return 1
        return n if n >= 1 else 1

    def start(self):
        if self.mode == "off" or not self.available:
            return
        with self.lock:
            if self.locked:
                return
            self.running += 1
            if self.running > 1:
                return
            self._write("trigger", "none")
            self._write("brightness", self._on_value())
            if self.mode == "blink":
                if self._write("trigger", "timer"):
                    self._write("delay_on", self.blink_ms)
                    self._write("delay_off", self.blink_ms)
            if self.debug:
                log("指示灯亮（%s）" % self.mode, self.logfile)

    def stop(self):
        if self.mode == "off" or not self.available:
            return
        with self.lock:
            if self.locked:
                return
            if self.running > 0:
                self.running -= 1
            if self.running > 0:
                return
            self._off()
            if self.debug:
                log("指示灯灭", self.logfile)

    def set_state(self, on):
        """把灯锁成固定状态：亮=目标服务在跑，灭=目标服务停着。

        锁定后 start()/stop() 不再改灯，避免命令执行完被误熄灭。
        """
        if self.mode == "off" or not self.available:
            return
        with self.lock:
            self.locked = True
            self.running = 0
            if on:
                self._write("trigger", "none")
                self._write("brightness", self._on_value())
            else:
                self._off()
            if self.debug:
                log("指示灯锁定为%s" % ("亮" if on else "灭"), self.logfile)

    def force_off(self):
        if self.mode == "off" or not self.available:
            return
        with self.lock:
            self.locked = False
            self.running = 0
            self._off()


def package_user():
    """本应用对应的包用户（取安装时 config/privilege 里 username 声明的那个）。

    守护进程本身以 root 运行（读 LED、切 systemd 需要），但「命令」可以按需
    降权到包用户执行。环境变量 TRIM_RUN_USERNAME 在 run-as=root 时会返回
    root，不能直接当成包用户名，所以优先读 privilege 文件。
    """
    appname = os.path.basename((os.environ.get("TRIM_APPDEST") or "").rstrip("/"))
    cands = []
    etc = (os.environ.get("TRIM_PKGETC") or "").strip()
    if etc:
        cands.append(os.path.join(etc, "config", "privilege"))
    if appname:
        cands.append("/var/apps/%s/etc/config/privilege" % appname)
        cands.append("/usr/local/apps/@appconf/%s/config/privilege" % appname)
    for path in cands:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        user = (data.get("username") or "").strip() if isinstance(data, dict) else ""
        if user and user != "root":
            return user
    for env in ("TRIM_RUN_USERNAME", "TRIM_USERNAME"):
        value = (os.environ.get(env) or "").strip()
        if value and value != "root":
            return value
    return "qnapbtn"


def child_argv(command, run_as_root):
    """返回 (argv, preexec_fn, env)，供 subprocess 使用。

    run_as_root=True：/bin/sh -c，保持 0.5 及以前的行为。
    run_as_root=False：优先 setpriv（不经过 shell、不依赖 PAM，包用户是
    nologin shell 也能用）；没有 setpriv 再退回 preexec_fn 里自己 setuid。
    """
    if run_as_root:
        return ["/bin/sh", "-c", command], None, None

    user = package_user()
    info = None
    if pwd is not None:
        try:
            info = pwd.getpwnam(user)
        except KeyError:
            info = None
    if info is None:
        log("找不到包用户 %r，本次改以 root 执行" % (user,))
        return ["/bin/sh", "-c", command], None, None

    env = dict(os.environ)
    env["HOME"] = info.pw_dir or "/"
    env["USER"] = env["LOGNAME"] = user
    env.pop("SUDO_USER", None)

    if os.path.exists(SETPRIV):
        argv = [
            SETPRIV,
            "--reuid=%d" % info.pw_uid,
            "--regid=%d" % info.pw_gid,
            "--init-groups",
            "--",
            "/bin/sh",
            "-c",
            command,
        ]
        return argv, None, env

    def _drop():
        try:
            if hasattr(os, "getgrouplist"):
                os.setgroups(os.getgrouplist(user, info.pw_gid))
            else:
                os.setgroups([info.pw_gid])
        except OSError:
            pass
        os.setgid(info.pw_gid)
        os.setuid(info.pw_uid)

    return ["/bin/sh", "-c", command], _drop, env


def exec_async(command, logfile, led, run_as_root=True):
    def _run():
        who = "root" if run_as_root else package_user()
        log("执行命令（%s）：%s" % (who, command), logfile)
        led.start()
        try:
            argv, preexec, env = child_argv(command, run_as_root)
            rc = subprocess.Popen(argv, preexec_fn=preexec, env=env).wait()
        except Exception as e:  # noqa: BLE001
            log("命令执行异常：%r" % (e,), logfile)
            return
        finally:
            led.stop()
        log("命令返回码：%d" % rc, logfile)

    t = threading.Thread(target=_run, daemon=True)
    t.start()


def unit_active(unit):
    """systemd 单元是否处于 active 状态。查不到就当未运行。"""
    if not unit:
        return False
    try:
        return subprocess.call(
            ["systemctl", "is-active", "--quiet", unit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) == 0
    except Exception:  # noqa: BLE001
        return False


TOGGLE_LOCK = threading.Lock()


def toggle_unit(unit, logfile, led):
    """按一下切换 systemd 单元：active → stop，inactive → start；灯跟着状态走。"""

    def _run():
        if not TOGGLE_LOCK.acquire(blocking=False):
            log("上一次切换还没结束，忽略本次请求", logfile)
            return
        try:
            before = unit_active(unit)
            verb = "stop" if before else "start"
            log(
                "切换 %s：当前 %s，执行 systemctl %s"
                % (unit, "运行中" if before else "已停止", verb),
                logfile,
            )
            try:
                rc = subprocess.call(["systemctl", verb, unit])
            except Exception as e:  # noqa: BLE001
                log("systemctl %s 执行异常：%r" % (verb, e), logfile)
                return
            after = unit_active(unit)
            log(
                "systemctl %s 返回码 %d，现在%s"
                % (verb, rc, "运行中" if after else "已停止"),
                logfile,
            )
            if rc != 0:
                log("注意：systemctl 返回非 0，请检查该单元日志", logfile)
            if led is not None:
                led.set_state(after)
        finally:
            TOGGLE_LOCK.release()

    threading.Thread(target=_run, daemon=True).start()


PAGE_TMPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>面板按键</title>
<style>
:root{--bg:#f5f6f8;--card:#ffffff;--line:#e3e5e8;--fg:#1f2328;--muted:#6b7280}
@media (prefers-color-scheme:dark){:root{--bg:#17181b;--card:#212226;--line:#2e3035;--fg:#e6e8eb;--muted:#8b9199}}
*{box-sizing:border-box}
body{margin:0;padding:20px;font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
background:var(--bg);color:var(--fg);-webkit-text-size-adjust:100%}
.wrap{max-width:880px;margin:0 auto}
h1{font-size:18px;margin:0 0 4px}
.sub{font-size:12px;color:var(--muted);margin:0 0 14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:14px}
.kv .row{display:flex;gap:14px;padding:8px 0;border-bottom:1px solid var(--line)}
.kv .row:last-child{border-bottom:0;padding-bottom:0}
.kv .k{flex:0 0 104px;color:var(--muted);font-size:14px}
.kv .v{flex:1 1 auto;min-width:0;font-size:14px;line-height:1.55;word-break:break-word;overflow-wrap:anywhere}
pre{background:#0f1115;color:#d6dae0;border-radius:8px;padding:12px;overflow:auto;
font:12px/1.6 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;max-height:420px;margin:0}
code{font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:rgba(127,127,127,.16);
border-radius:4px;padding:1px 5px;word-break:break-all}
.ok{color:#1a7f37}.bad{color:#cf222e}
.tip{font-size:12px;color:var(--muted);margin-top:8px;line-height:1.7}
.head{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:8px}
.head strong{font-size:14px}
.head a{font-size:13px;color:#2f6feb;text-decoration:none;white-space:nowrap}
footer{font-size:12px;color:var(--muted);text-align:center;padding:2px 0 10px;line-height:2}
footer a{color:#2f6feb;text-decoration:none;word-break:break-all}
@media (max-width:560px){
body{padding:14px}
h1{font-size:17px}
.card{padding:14px}
.kv .row{display:block;padding:9px 0}
.kv .k{display:block;flex:none;font-size:12px;margin-bottom:3px}
pre{font-size:11px;max-height:320px}
}
</style></head><body><div class="wrap">
<h1>面板按键</h1>
<p class="sub">QNAP 前面板按键监听 · 本页只读</p>
<div class="card"><div class="kv">
<div class="row"><span class="k">驱动</span><span class="v">__DRIVER__</span></div>
<div class="row"><span class="k">输入设备</span><span class="v">__DEVICE__</span></div>
<div class="row"><span class="k">监听按键</span><span class="v">__BUTTON__</span></div>
<div class="row"><span class="k">防抖间隔</span><span class="v">__COOLDOWN__ 秒</span></div>
<div class="row"><span class="k">按键动作</span><span class="v">__ACTION__</span></div>
<div class="row"><span class="k">执行身份</span><span class="v">__CMDUSER__</span></div>
<div class="row"><span class="k">指示灯</span><span class="v">__LED__</span></div>
<div class="row"><span class="k">开机先停服务</span><span class="v">__BOOTSTOP__</span></div>
<div class="row"><span class="k">状态页端口</span><span class="v">__PORT__</span></div>
<div class="row"><span class="k">控制接口</span><span class="v"><code>__CTLSOCK__</code></span></div>
<div class="row"><span class="k">调试日志</span><span class="v">__DEBUG__</span></div>
<div class="row"><span class="k">配置文件</span><span class="v"><code>__CONF__</code></span></div>
</div>
<div class="tip">以上为 config.conf 的当前生效值；设置页输入框被清空时以此为准。</div>
<div class="tip" style="margin-top:10px">__ACTIONTIP__</div>
</div>
<div class="card">
<div class="head"><strong>在本机手动触发一次</strong></div>
<div class="tip" style="margin-top:0">控制接口只监听 unix socket，不对外开放 TCP；需要在 NAS 上以 root（sudo）执行：</div>
<pre>__CTLCMD__</pre>
</div>
<div class="card">
<div class="head"><strong>最近日志</strong><a href="/">刷新</a></div>
<pre>__LOG__</pre>
</div>
<footer>源码与问题反馈：<a href="https://github.com/MZYDJ/qnapbtn" target="_blank" rel="noreferrer">github.com/MZYDJ/qnapbtn</a></footer>
</div></body></html>
"""


def _read_tail(path, n):
    if n <= 0:
        return []
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            back = min(size, 128 * 1024)
            f.seek(-back, os.SEEK_END)
            data = f.read()
    except OSError:
        return []
    return data.decode("utf-8", "replace").splitlines()[-n:]


def tail_lines(path, n=40):
    """取日志末尾 n 行。主日志超过上限会被轮转成 .1，这里不足 n 行时从 .1 补齐。"""
    if not path:
        return []
    if not os.path.exists(path) and not os.path.exists(path + ".1"):
        return ["（还没有日志：%s）" % path]
    lines = _read_tail(path, n)
    if len(lines) < n:
        lines = _read_tail(path + ".1", n - len(lines)) + lines
    if lines:
        return lines
    try:
        if os.path.exists(path) and os.path.getsize(path) == 0:
            return ["（日志为空）"]
    except OSError:
        pass
    return ["（读不到日志内容：%s）" % path]


def render_page(cfg, logfile, dev_name, conf_path="", ctl_socket=None):
    driver_ok = os.path.isdir("/sys/devices/platform/qnap8528")
    dev, sysdir = find_device(dev_name)
    if driver_ok:
        driver_html = '<span class="ok">已加载</span>'
    else:
        driver_html = '<span class="bad">未加载（按键不会响应）</span>'
    if dev:
        device_html = "%s ← %s" % (html.escape(dev), html.escape(sysdir or ""))
    else:
        device_html = '<span class="bad">未找到名为 %s 的输入设备</span>' % html.escape(dev_name)
    lines = tail_lines(logfile, 40)
    log_html = html.escape("\n".join(lines)) if lines else "（暂无日志）"

    action = (cfg.get("action") or "command").strip().lower()
    unit = (cfg.get("unit") or "").strip()
    if action == "toggle_unit" and unit:
        running = unit_active(unit)
        action_html = "切换服务 <code>%s</code> — 当前 %s" % (
            html.escape(unit),
            '<span class="ok">运行中（灯亮）</span>'
            if running
            else '<span class="bad">已停止（灯灭）</span>',
        )
        tip_html = "按下实体按键或在上面点一次，会在启动与停止之间切换，指示灯跟随服务状态。"
    else:
        action_html = "执行命令 <code>%s</code>" % html.escape(cfg.get("command") or "（未配置）")
        tip_html = "等同于按下实体按键，仅执行上面这条命令。"

    if action == "toggle_unit" and unit:
        boot_stop = (cfg.get("boot_stop") or "0").strip()
        boot_html = (
            "是（应用启动时先 stop 一次，每次开机只做一次）"
            if boot_stop == "1"
            else "否"
        )
    else:
        boot_html = "（不适用：当前为命令模式）"

    port_html = html.escape((cfg.get("http_port") or "").strip() or "未设置")
    debug_html = "开启（记录每个输入事件）" if (cfg.get("debug") or "0").strip() == "1" else "关闭"
    conf_html = html.escape(conf_path or "（未指定）")

    if (cfg.get("cmd_user") or "root").strip().lower() == "package":
        cmd_user_html = "包用户 <code>%s</code>（已降权，不能改服务/LED）" % html.escape(
            package_user()
        )
    else:
        cmd_user_html = "root（可改服务、写 LED，权限最大）"
    sock = ctl_socket or (cfg.get("ctl_socket") or "").strip() or DEFAULT_CTL_SOCKET
    sock_html = html.escape(sock)
    ctl_cmd = html.escape(
        "sudo curl --unix-socket %s -X POST http://localhost/trigger" % sock
    )

    html_text = PAGE_TMPL
    for key, value in (
        ("__DRIVER__", driver_html),
        ("__DEVICE__", device_html),
        ("__BUTTON__", html.escape(cfg.get("button") or "")),
        ("__COOLDOWN__", html.escape(cfg.get("cooldown") or "")),
        ("__LED__", html.escape("%s / %s" % (cfg.get("led") or "-", cfg.get("led_mode") or "-"))),
        ("__ACTION__", action_html),
        ("__CMDUSER__", cmd_user_html),
        ("__ACTIONTIP__", tip_html),
        ("__BOOTSTOP__", boot_html),
        ("__PORT__", port_html),
        ("__CTLSOCK__", sock_html),
        ("__CTLCMD__", ctl_cmd),
        ("__DEBUG__", debug_html),
        ("__CONF__", conf_html),
        ("__LOG__", log_html),
    ):
        html_text = html_text.replace(key, value)
    return html_text


class _TcpServer(ThreadingHTTPServer):
    """状态页：只读。POST 一律拒绝，避免把动作接口暴露到网络上。"""

    allow_control = False
    is_unix = False


_UnixBase = getattr(socketserver, "UnixStreamServer", None)

if _UnixBase is not None:

    class _UnixServer(socketserver.ThreadingMixIn, _UnixBase):
        """控制接口：只监听本机 unix socket，可以做动作（等同按一下按键）。"""

        allow_control = True
        is_unix = True
        daemon_threads = True

        def server_bind(self):
            # 上次异常退出可能留下 socket 文件，先清掉再 bind
            try:
                os.unlink(self.server_address)
            except OSError:
                pass
            socketserver.TCPServer.server_bind(self)

else:  # 没有 AF_UNIX 的平台（例如本地 Windows 调试），只保留只读状态页
    _UnixServer = None


def start_servers(port, sock_path, cfg, logfile, led, dev_name, conf_path="", run_as_root=True):
    class Handler(BaseHTTPRequestHandler):
        server_version = "qnapbtn"

        def address_string(self):
            return "unix" if getattr(self.server, "is_unix", False) else "tcp"

        def log_message(self, fmt, *args):  # 不往日志里刷访问记录
            pass

        def _send(self, code, body, ctype="text/plain; charset=utf-8"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/health":
                self._send(200, "ok")
                return
            if path in ("/", "/index.html"):
                self._send(
                    200,
                    render_page(cfg, logfile, dev_name, conf_path, sock_path),
                    "text/html; charset=utf-8",
                )
                return
            self._send(404, "not found")

        def do_POST(self):
            if not getattr(self.server, "allow_control", False):
                self._send(
                    403,
                    "动作接口只在 unix socket 上开放：%s（TCP 端口仅提供只读状态页）"
                    % sock_path,
                )
                return
            path = self.path.split("?")[0]
            if path != "/trigger":
                self._send(404, "not found")
                return
            if (cfg.get("action") or "").strip().lower() == "toggle_unit" and (
                cfg.get("unit") or ""
            ).strip():
                unit = cfg["unit"].strip()
                toggle_unit(unit, logfile, led)
                self._send(200, "已切换：%s" % unit)
                return
            command = (cfg.get("command") or "").strip()
            if not command:
                self._send(400, "未配置命令")
                return
            exec_async(command, logfile, led, run_as_root)
            self._send(200, "已触发：%s" % command)

    if port:
        try:
            srv = _TcpServer(("0.0.0.0", port), Handler)
        except OSError as e:
            log("状态页启动失败（端口 %d）：%r" % (port, e), logfile)
        else:
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            log("状态页已启动（只读）：http://0.0.0.0:%d/" % port, logfile)

    if not sock_path:
        return
    if _UnixServer is None:
        log("当前平台不支持 unix socket，控制接口不启动（按键照常工作）", logfile)
        return
    d = os.path.dirname(sock_path)
    try:
        if d:
            os.makedirs(d, exist_ok=True)
        srv = _UnixServer(sock_path, Handler)
    except OSError as e:
        log("控制接口启动失败（%s）：%r" % (sock_path, e), logfile)
        return
    try:
        os.chmod(sock_path, 0o660)
    except OSError:
        pass

    def _cleanup():
        try:
            os.unlink(sock_path)
        except OSError:
            pass

    atexit.register(_cleanup)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log("控制接口已启动（unix socket，root 可访问）：%s" % sock_path, logfile)


def run(cfg_path, logfile, http_port=None, ctl_socket=None):
    cfg = read_config(cfg_path)
    button = cfg["button"].strip().upper()
    if button in KEY_CODES:
        target_code = KEY_CODES[button]
    else:
        try:
            target_code = int(button, 0)
        except ValueError:
            log("按键名无法识别：%r（应填 BTN_0 / BTN_1 / BTN_2 或十进制码）" % cfg["button"], logfile)
            return 2

    try:
        cooldown = float(cfg["cooldown"])
    except ValueError:
        cooldown = 3.0
    if cooldown < 0:
        cooldown = 0.0

    enabled = str(cfg["enabled"]).lower() not in ("0", "false", "no", "off", "")
    debug = str(cfg.get("debug", "0")).lower() in ("1", "true", "yes", "on")
    dev_name = cfg["device_name"] or "qnap8528"

    # 命令执行身份：root（默认，0.5 及以前的行为）/ package（降权到包用户）
    cmd_user = (cfg.get("cmd_user") or "root").strip().lower()
    run_as_root = cmd_user != "package"
    cmd_user = "root" if run_as_root else "package"

    try:
        led_blink_ms = int(cfg.get("led_blink_ms") or 200)
    except ValueError:
        led_blink_ms = 200

    led = Led(
        cfg.get("led") or "qnap8528::usb",
        (cfg.get("led_mode") or "solid").lower(),
        led_blink_ms,
        debug,
        logfile,
    )

    def _on_term(_signum, _frame):
        led.force_off()
        os._exit(0)

    for _name in ("SIGTERM", "SIGINT", "SIGHUP"):
        _sig = getattr(signal, _name, None)
        if _sig is None:
            continue
        try:
            signal.signal(_sig, _on_term)
        except (ValueError, OSError):
            pass

    log(
        "启动：pid=%d 设备名=%s 按键=%s(0x%x) 防抖=%.1fs 触发=%s 结构长度=%d 调试=%s 执行身份=%s 命令=%r"
        % (os.getpid(), dev_name, button, target_code, cooldown,
           "启用" if enabled else "停用", EVENT_SIZE, "开" if debug else "关",
           cmd_user, cfg["command"]),
        logfile,
    )

    # 状态页端口：配置文件里的 http_port 优先，没写才用平台注入的端口。
    # 这样把 http_port 写成 0 就能真正关掉状态页，不被 --http-port 覆盖。
    _raw_port = (cfg.get("http_port") or "").strip()
    port = 0
    if _raw_port:
        try:
            port = int(_raw_port)
        except ValueError:
            log("配置里的 http_port 不是数字（%r），状态页不启动" % (_raw_port,), logfile)
            port = 0
    elif http_port:
        port = http_port

    # 控制接口（能真正触发动作的那一个）走 unix socket，不经网络。
    sock_path = (
        (cfg.get("ctl_socket") or "").strip()
        or (ctl_socket or "").strip()
        or DEFAULT_CTL_SOCKET
    )
    start_servers(port, sock_path, cfg, logfile, led, dev_name, cfg_path, run_as_root)

    last_trigger = 0.0
    warned_missing = False

    action = (cfg.get("action") or "command").strip().lower()
    unit = (cfg.get("unit") or "").strip()
    if action == "toggle_unit" and not unit:
        log("配置 action=toggle_unit 但 unit 为空，退回命令模式", logfile)
        action = "command"

    if action == "toggle_unit":
        log(
            "动作模式：切换服务 %s（当前%s）"
            % (unit, "运行中" if unit_active(unit) else "已停止"),
            logfile,
        )
        boot_stop = str(cfg.get("boot_stop") or "0").strip().lower() in ("1", "true", "yes", "on")
        # /run 是 tmpfs，重启即清空 —— 这样每次开机只停一次，
        # 之后改配置重载服务不会再把手动启动的服务关掉。
        boot_flag = "/run/qnapbtn.booted"
        if boot_stop and not os.path.exists(boot_flag):
            log("开机动作：停止 %s" % unit, logfile)
            try:
                rc = subprocess.call(["systemctl", "stop", unit])
                log("systemctl stop 返回码 %d" % rc, logfile)
            except Exception as e:  # noqa: BLE001
                log("systemctl stop 执行异常：%r" % (e,), logfile)
            try:
                with open(boot_flag, "w") as f:
                    f.write("%d\n" % int(time.time()))
            except OSError as e:
                log("写开机标记 %s 失败：%r" % (boot_flag, e), logfile)
        if led is not None:
            led.set_state(unit_active(unit))
    else:
        boot_stop = False

    while True:
        dev, sysdir = find_device(dev_name)
        if not dev:
            if not warned_missing:
                log("未找到输入设备 %r，每 5 秒重试一次" % dev_name, logfile)
                warned_missing = True
            time.sleep(5)
            continue

        warned_missing = False
        log("已连接 %s（%s）" % (dev, sysdir), logfile)
        try:
            fd = os.open(dev, os.O_RDONLY)
        except OSError as e:
            log("打开设备失败：%r，5 秒后重试" % (e,), logfile)
            time.sleep(5)
            continue

        try:
            pending = b""
            while True:
                chunk = os.read(fd, EVENT_SIZE * 32)
                if not chunk:
                    log("设备返回空数据，重新连接", logfile)
                    break
                buf = pending + chunk
                usable = len(buf) - (len(buf) % EVENT_SIZE)
                pending = buf[usable:]
                for off in range(0, usable, EVENT_SIZE):
                    _, _, etype, ecode, value = struct.unpack(
                        EVENT_FMT, buf[off:off + EVENT_SIZE]
                    )
                    if etype != EV_KEY:
                        continue
                    if debug:
                        log("事件 code=%d value=%d" % (ecode, value), logfile)
                    if ecode != target_code or value != 1:
                        continue
                    now = time.time()
                    if cooldown and (now - last_trigger) < cooldown:
                        log("按键按下，距上次 %.1fs，处于防抖期，忽略" % (now - last_trigger), logfile)
                        continue
                    last_trigger = now
                    if not enabled:
                        log("按键按下，但触发功能已停用，只记录不执行", logfile)
                        continue
                    if action == "toggle_unit":
                        log("按键按下，切换 %s" % unit, logfile)
                        toggle_unit(unit, logfile, led)
                        continue
                    command = (cfg.get("command") or "").strip()
                    if not command:
                        log("按键按下，但未配置命令", logfile)
                        continue
                    log("按键按下，触发", logfile)
                    exec_async(command, logfile, led, run_as_root)
        except OSError as e:
            log("读取中断：%r，2 秒后重新连接" % (e,), logfile)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        time.sleep(2)


def main(argv):
    cfg_path = None
    logfile = None
    pidfile = None
    http_port = None
    ctl_socket = None
    i = 1
    while i < len(argv):
        if argv[i] == "--config" and i + 1 < len(argv):
            cfg_path = argv[i + 1]
            i += 2
        elif argv[i] == "--log" and i + 1 < len(argv):
            logfile = argv[i + 1]
            i += 2
        elif argv[i] == "--pidfile" and i + 1 < len(argv):
            pidfile = argv[i + 1]
            i += 2
        elif argv[i] == "--ctl-socket" and i + 1 < len(argv):
            ctl_socket = argv[i + 1]
            i += 2
        elif argv[i] == "--http-port" and i + 1 < len(argv):
            try:
                http_port = int(argv[i + 1])
            except ValueError:
                http_port = 0
            i += 2
        else:
            i += 1
    if not cfg_path:
        sys.stderr.write(
            "用法：qnapbtn.py --config <配置文件> [--log <日志>] [--pidfile <pid 文件>] "
            "[--http-port <端口>] [--ctl-socket <unix socket 路径>]\n"
        )
        return 1
    if pidfile:
        try:
            with open(pidfile, "w", encoding="utf-8") as f:
                f.write("%d\n" % os.getpid())
        except OSError as e:
            log("写 pid 文件失败：%r" % (e,))
    return run(cfg_path, logfile, http_port, ctl_socket)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
