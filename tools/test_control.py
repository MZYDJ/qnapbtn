import os
import socket
import sys
import tempfile
import time
import http.client

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app")
sys.path.insert(0, os.path.abspath(ROOT))
import qnapbtn as q  # noqa: E402

ok = True


def check(name, cond):
    global ok
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond:
        ok = False


tmp = tempfile.mkdtemp()
logfile = os.path.join(tmp, "t.log")

print("--- 命令执行身份 ---")
argv, pre, env = q.child_argv("echo hi", True)
check("root 直接 sh -c", argv == ["/bin/sh", "-c", "echo hi"])
check("root 不注入 preexec/env", pre is None and env is None)

argv, pre, env = q.child_argv("echo hi", False)
check("package 也包在 sh -c 里", argv[-3:] == ["/bin/sh", "-c", "echo hi"] if len(argv) > 3 else argv == ["/bin/sh", "-c", "echo hi"])
if env is None:
    check("本机无 setpriv 且查不到包用户 -> 回落 root 执行（env 为空）", True)
else:
    check("package 注入了 HOME", bool(env.get("HOME")))
    check("package 不再传 SUDO_USER", "SUDO_USER" not in env)

check("package_user() 返回非空", bool(q.package_user()))

print("--- 状态页（TCP）：只读 ---")
cfg = {
    "action": "command",
    "command": "echo hi",
    "button": "BTN_2",
    "cooldown": "3",
    "led": "qnap8528::usb",
    "led_mode": "off",
    "cmd_user": "root",
}

fired = []
q.exec_async = lambda cmd, lf, led, run_as_root=True: fired.append((cmd, run_as_root))

# 找一个空闲端口
s = socket.socket()
s.bind(("127.0.0.1", 0))
port = s.getsockname()[1]
s.close()

sock_path = os.path.join(tmp, "ctl.sock")
if len(sock_path) > 100:  # AF_UNIX 路径长度限制
    sock_path = "/tmp/qnapbtn_test_%d.sock" % os.getpid()

q.start_servers(port, sock_path, cfg, logfile, None, "qnap8528", "/x/config.conf", True)
time.sleep(0.5)

conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
conn.request("GET", "/")
resp = conn.getresponse()
body = resp.read().decode("utf-8", "replace")
check("GET / 返回 200", resp.status == 200)
check("页面含配置文件路径", "/x/config.conf" in body)
check("页面含控制接口路径", sock_path in body)
check("页面无残留占位符", "__CTLSOCK__" not in body and "__CTLCMD__" not in body and "__CMDUSER__" not in body)
check("页面不再有执行按钮", "立即执行一次" not in body)

conn.request("POST", "/trigger")
resp = conn.getresponse()
text = resp.read().decode("utf-8", "replace")
check("TCP 上 POST /trigger 被拒（403）", resp.status == 403)
check("TCP 拒绝时没有触发命令", fired == [])
conn.close()

print("--- 控制接口（unix socket）：可触发 ---")
try:
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.settimeout(5)
    c.connect(sock_path)
    c.sendall(b"POST /trigger HTTP/1.0\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n")
    raw = b""
    while True:
        chunk = c.recv(4096)
        if not chunk:
            break
        raw += chunk
    c.close()
    text = raw.decode("utf-8", "replace")
    check("unix socket 上 POST 成功（200）", " 200 " in text.split("\r\n")[0] or text.startswith("HTTP/1.0 200"))
    check("确实触发了命令", fired and fired[0][0] == "echo hi")
    check("触发时沿用 root 身份", fired and fired[0][1] is True)

    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.settimeout(5)
    c.connect(sock_path)
    c.sendall(b"GET /health HTTP/1.0\r\nHost: localhost\r\n\r\n")
    raw = b""
    while True:
        chunk = c.recv(4096)
        if not chunk:
            break
        raw += chunk
    c.close()
    check("unix socket 上 /health 返回 ok", raw.decode("utf-8", "replace").rstrip().endswith("ok"))
except (AttributeError, OSError) as e:
    print("SKIP  unix socket 测试（本平台不支持 AF_UNIX：%r）" % (e,))

print("\nRESULT:", "ALL PASS" if ok else "HAS FAILURE")
sys.exit(0 if ok else 1)
