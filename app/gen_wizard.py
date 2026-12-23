#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 config.conf 里当前生效的值回填到应用设置页的 initValue。

飞牛向导文件是静态 JSON，helpText/label 不支持变量。唯一能让设置页
显示当前值的办法：在保存完成后，把本应用的 wizard/config 原地改写成
带 initValue 的版本。操作是幂等的——每次都从当前文件读结构，只覆盖
type=text 的字段的 initValue，其余内容（步骤、标签、校验规则）原样保留。

用法:
  gen_wizard.py --conf <config.conf> --out <wizard/config> [--quiet]
"""

import argparse
import json
import os
import sys
import tempfile

# 与 qnapbtn.py / write_conf.sh 保持一致的默认值
DEFAULTS = {
    "button": "BTN_2",
    "command": "logger -t qnapbtn 前面板按键已触发",
    "cooldown": "3",
    "led_mode": "solid",
    "led": "qnap8528::usb",
    "led_blink_ms": "200",
    "action": "command",
    "unit": "",
    "boot_stop": "0",
    "http_port": "8899",
    "debug": "0",
    "device_name": "qnap8528",
    "cmd_user": "root",
    "ctl_socket": "/run/qnapbtn/ctl.sock",
}

PREFIX = "wizard_"


def read_conf(path):
    vals = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return vals


def scan_leds(root):
    """扫描 /sys/class/leds，返回 [(节点名, max_brightness)]，读不到 max 的记 0。"""
    out = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for name in names:
        d = os.path.join(root, name)
        if not os.path.isdir(d):
            continue
        try:
            with open(os.path.join(d, "max_brightness"), "r") as f:
                maxb = int(f.read().strip())
        except (OSError, ValueError):
            maxb = 0
        out.append((name, maxb))
    return out


def build_led_item(current, leds):
    """把 LED 节点名做成单选框。

    排序：当前生效值排第一（哪怕它已经不在 /sys/class/leds 里），其余按
    max_brightness 从小到大、再按名字。max_brightness > 2 的节点在标签里
    标注亮度范围——那是亮度调节口，不是开关量。
    """
    def label(name, maxb):
        if maxb > 2:
            return "%s（亮度 0-%d，非开关量）" % (name, maxb)
        if maxb == 2:
            return "%s（亮度 0-2）" % name
        return name

    opts = []
    if current and current not in [n for n, _ in leds]:
        opts.append(
            {"label": "%s（当前配置，但 /sys/class/leds 里现在没有这个节点）" % current,
             "value": current}
        )
    for name, maxb in sorted(leds, key=lambda x: (x[1], x[0])):
        if name == current:
            opts.insert(0, {"label": label(name, maxb) + "（当前）", "value": name})
        else:
            opts.append({"label": label(name, maxb), "value": name})
    return {
        "type": "radio",
        "field": PREFIX + "led",
        "label": "LED 节点（按本机 /sys/class/leds 实际存在的列出）",
        "initValue": current,
        "options": opts,
    }


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--conf", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--leds-dir", default="/sys/class/leds")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    def say(msg):
        if not args.quiet:
            print(msg)

    if not os.path.isfile(args.out):
        print("gen_wizard: 找不到向导文件 %s" % args.out, file=sys.stderr)
        return 1

    with open(args.out, "r", encoding="utf-8") as f:
        raw = f.read()

    try:
        steps = json.loads(raw)
    except ValueError as exc:
        print("gen_wizard: 向导文件不是合法 JSON（%s），放弃改写" % exc, file=sys.stderr)
        return 1

    conf = dict(DEFAULTS)
    conf.update({k: v for k, v in read_conf(args.conf).items() if k in DEFAULTS})

    leds = scan_leds(args.leds_dir)

    filled = []
    skipped = []
    for step in steps if isinstance(steps, list) else []:
        for idx, item in enumerate(step.get("items", []) if isinstance(step, dict) else []):
            if not isinstance(item, dict):
                continue
            ftype = item.get("type")
            if ftype not in ("text", "radio"):
                continue
            field = item.get("field", "")
            key = field[len(PREFIX):] if field.startswith(PREFIX) else field
            if key not in DEFAULTS:
                continue
            if key == "led" and leds:
                # LED 节点：按 /sys/class/leds 里实际存在的节点生成单选框
                step["items"][idx] = build_led_item(conf.get(key, ""), leds)
                filled.append(key)
                continue
            val = conf.get(key, "")
            if ftype == "radio":
                # 单选框只能填列表里存在的值，否则会显得像"选项丢了"
                opts = [o.get("value") for o in item.get("options", []) if isinstance(o, dict)]
                if val not in opts:
                    skipped.append("%s=%r 不在选项中" % (key, val))
                    continue
            item["initValue"] = val
            filled.append(key)

    out_text = json.dumps(steps, ensure_ascii=False, indent=2) + "\n"

    d = os.path.dirname(os.path.abspath(args.out)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".wizard.", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(out_text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, args.out)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

    say("gen_wizard: 已回填 %d 项 -> %s" % (len(filled), args.out))
    for msg in skipped:
        say("gen_wizard: 跳过 %s" % msg)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
