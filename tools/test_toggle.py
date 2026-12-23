import os
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app")
sys.path.insert(0, os.path.abspath(ROOT))
import qnapbtn as q  # noqa: E402

tmp = tempfile.mkdtemp()
logfile = os.path.join(tmp, "t.log")
ok = True


def check(name, cond):
    global ok
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond:
        ok = False


# ---- 假 systemctl ----
state = {"active": True, "calls": []}


def fake_call(args, **kw):
    state["calls"].append(list(args))
    verb = args[1]
    if verb == "is-active":
        return 0 if state["active"] else 3
    if verb == "stop":
        state["active"] = False
        return 0
    if verb == "start":
        state["active"] = True
        return 0
    return 1


q.subprocess.call = fake_call

# ---- 假 LED ----
writes = {}
led = q.Led("fake", "solid", 200, True, logfile)
led.available = True
led._write = lambda rel, val: (writes.__setitem__(rel, val), True)[1]

print("--- LED 锁定行为 ---")
led.set_state(True)
check("set_state(True) 写 brightness=1", writes.get("brightness") == 1)
writes.clear()
led.start()
led.stop()
check("锁定后 start/stop 不改灯", writes == {})
led.set_state(False)
check("set_state(False) 复位 trigger=none", writes.get("trigger") == "none")
check("set_state(False) 亮度 0", writes.get("brightness") == 0)
led.force_off()
check("force_off 解锁", led.locked is False)

print("--- 点亮值跟随 max_brightness ---")
led._read = lambda rel: "2" if rel == "max_brightness" else "0"
writes.clear()
led.set_state(True)
check("max=2 的节点点亮写 2", writes.get("brightness") == 2)
led._read = lambda rel: "1" if rel == "max_brightness" else "0"
writes.clear()
led.set_state(True)
check("max=1 的节点点亮写 1", writes.get("brightness") == 1)
led._read = lambda rel: "?" if rel == "max_brightness" else "0"
writes.clear()
led.set_state(True)
check("读不到 max 时回落 1", writes.get("brightness") == 1)
led._read = lambda rel: "0"
writes.clear()
led.set_state(True)
check("max=0 时回落 1（避免写 0 变成不亮）", writes.get("brightness") == 1)

print("--- toggle：运行中 -> 停 ---")
state["active"] = True
writes.clear()
q.toggle_unit("getty@tty1.service", logfile, led)
time.sleep(0.6)
check("调用了 systemctl stop", ["systemctl", "stop", "getty@tty1.service"] in state["calls"])
check("灯跟着灭", writes.get("brightness") == 0)

print("--- toggle：已停 -> 起 ---")
writes.clear()
q.toggle_unit("getty@tty1.service", logfile, led)
time.sleep(0.6)
check("调用了 systemctl start", ["systemctl", "start", "getty@tty1.service"] in state["calls"])
check("灯跟着亮", writes.get("brightness") == 1)

print("--- 连按并发保护 ---")
before = len([c for c in state["calls"] if c[1] in ("start", "stop")])
q.toggle_unit("getty@tty1.service", logfile, led)
q.toggle_unit("getty@tty1.service", logfile, led)
time.sleep(0.8)
after = len([c for c in state["calls"] if c[1] in ("start", "stop")])
check("两次快速调用只执行了一次切换（新增 1 次）", after - before == 1)

print("--- 状态页渲染 ---")
cfg = {
    "action": "toggle_unit",
    "unit": "getty@tty1.service",
    "button": "BTN_2",
    "cooldown": "3",
    "led": "qnap8528::usb",
    "led_mode": "solid",
    "command": "",
}
page = q.render_page(cfg, logfile, "qnap8528", "/vol1/@appconf/qnapbtn/config.conf")
check("页面出现服务名", "getty@tty1.service" in page)
check("页面出现运行中/已停止字样", ("运行中" in page) or ("已停止" in page))
check("页面没有残留占位符", "__ACTION__" not in page and "__LOG__" not in page)
check("页面无残留新占位符", all(k not in page for k in ("__BOOTSTOP__", "__PORT__", "__DEBUG__", "__CONF__")))
check("页面显示配置文件路径", "/vol1/@appconf/qnapbtn/config.conf" in page)
check("页面显示调试状态", ("关闭" in page) or ("开启" in page))

cfg3 = dict(cfg, boot_stop="1", http_port="8899", debug="1")
page3 = q.render_page(cfg3, logfile, "qnap8528", "/x/config.conf")
check("boot_stop=1 显示为是", "先 stop 一次" in page3)
check("debug=1 显示开启", "记录每个输入事件" in page3)
check("端口显示 8899", "8899" in page3)

cfg2 = dict(cfg, action="command", command="echo hi")
page2 = q.render_page(cfg2, logfile, "qnap8528")
check("命令模式仍显示命令", "echo hi" in page2)

print("--- 日志内容 ---")
with open(logfile, "r", encoding="utf-8") as f:
    text = f.read()
print(text)
check("日志有切换记录", "切换 getty@tty1.service" in text)
check("日志有忽略记录", "上一次切换还没结束" in text)

print("\nRESULT:", "ALL PASS" if ok else "HAS FAILURE")
sys.exit(0 if ok else 1)
