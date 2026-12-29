# 面板按键

在飞牛 fnOS 上把 QNAP 的前面板按键变成一个通用触发器：按一下，执行一条命令 / 脚本，或者切换一个 systemd 服务的启停。

> **非官方项目**：本项目与威联通科技（QNAP Systems, Inc.）没有任何关系，名称中的 QNAP 仅用于说明它所读取的硬件。使用的 `qnap8528` 内核模块是第三方项目，不随本仓库分发。
>
> 商店显示名「面板按键」，包名 `com.BI9BZW.panelbtn`，当前版本 `0.6.2`。

## 它做什么

- 监听 `qnap8528` 内核模块注册的输入设备（`/dev/input/eventN`），不依赖 `python3-evdev`，只用标准库 `os.read` 解析 `input_event`。
- 按键按下 → 执行配置里的命令（以 root 或降权到应用用户），或内建地 `systemctl start/stop` 一个单元。
- 可选地驱动面板 LED：命令执行期间常亮 / 闪烁，结束后熄灭；「切换服务」模式下令灯跟随服务状态。
- 桌面图标 → 只读状态页：显示当前生效配置、驱动/设备状态、最近日志，手机竖屏下也正常排版。
- 能在本机手动触发一次：通过 unix socket（不监听任何 TCP 动作接口）。

设计原则：**程序保持通用**。它只负责「按键 → 一件事」，具体业务逻辑全部交给你自己写的脚本。开机自动执行的准备动作也建议放在脚本或 systemd 里，而不是塞进本应用。

## 前置条件

| 项 | 要求 |
|---|---|
| 系统 | 飞牛 fnOS `1.2.0` 或更高（x86） |
| 硬件 | QNAP 机型 + 已安装 `qnap8528` 内核模块（社区项目，需与内核版本匹配自行编译） |
| 权限 | 应用以 root 运行（写 `/sys/class/leds/*`、`systemctl` 需要） |
| 依赖 | `python3`（fnOS 自带）；有 `setpriv` 时降权更干净，没有则退回 `setuid` |

驱动没装也能安装和运行，只是按键不会响应——状态页会显示「未加载」。

## 安装

**推荐：从飞牛应用商店安装。** 应用中心搜索「面板按键」，或「我的应用 → 面板按键 → 更新」；商店安装能被应用中心追踪版本，后续直接收到更新提示。

离线安装（同一份签名包，仅供无法访问商店时使用）：

```bash
# 应用中心 → 手动安装，或命令行：
trim-cli install-app /path/to/com.BI9BZW.panelbtn_0.6.2_x86.fpk
```

安装向导会问两屏：第一屏是按键 + 命令 + 防抖，第二屏（高级）是其余全部选项。

> **0.6.0 起 `install_type=root`**：应用装进系统分区（`/usr/local/apps/@appcenter/com.BI9BZW.panelbtn`），配置与数据目录随之变成 `/usr/local/apps/@appconf|@appdata/com.BI9BZW.panelbtn`（`/var/apps/...` 是指向它们的符号链接）。从 0.5.x（装在 `/vol1/@appcenter`）升级上来时，旧配置不会自动迁移，建议先备份 `/vol1/@appconf/qnapbtn/config.conf`，装好后重新填一遍，或干脆卸载再装。

## 设置项

所有项都能在「应用中心 → 面板按键 → 应用设置」里改。设置页每次打开都会显示**当前生效值**（由 `gen_wizard.py` 在保存后回填 `initValue`）；把某项清空后保存，该项保持原值不变。

| 键 | 界面位置 | 说明 | 默认 |
|---|---|---|---|
| `command` | 基本设置 | 按下时执行的命令或脚本，整串交给 `/bin/sh -c` | `logger -t qnapbtn ...` |
| `cooldown` | 基本设置 | 防抖间隔（秒），期间重复按下会被忽略 | `3` |
| `button` | 高级（单选） | 监听哪个键：`BTN_2` USB Copy（前面板）/ `BTN_1` Reset（背后小孔）/ `BTN_0` 机箱开启 | `BTN_2` |
| `action` | 高级（单选） | `command` 执行命令 / `toggle_unit` 切换 systemd 服务 | `command` |
| `cmd_user` | 高级（单选） | 命令以谁执行：`root` / `package`（降权到本应用用户，脚本里不能再 `systemctl`、写 LED） | `root` |
| `unit` | 高级 | 要切换的 systemd 单元，仅 `toggle_unit` 有效 | 空 |
| `boot_stop` | 高级（单选） | `toggle_unit` 模式下，应用启动时先 `stop` 一次（每次开机只做一次，靠 `/run/qnapbtn.booted` 标记） | `0` |
| `led` | 高级（单选，运行时按本机节点生成） | LED 节点名，来自 `/sys/class/leds/` | `qnap8528::usb` |
| `led_mode` | 高级（单选） | `solid` 常亮 / `blink` 闪烁 / `off` 完全不碰 LED（交给脚本自己管） | `solid` |
| `led_blink_ms` | 高级 | 闪烁半周期（毫秒），`0` 会被纠正为 200 | `200` |
| `http_port` | 高级 | 只读状态页端口，`0` = 关闭；端口只提供 `GET /`、`/health` | `8899` |
| `ctl_socket` | 高级 | 控制接口（能触发动作）的 unix socket 路径 | `/run/qnapbtn/ctl.sock` |
| `debug` | 高级（单选） | 记录每个输入事件（日志涨得很快） | `0` |
| `device_name` | 高级 | 输入设备名，一般不用改 | `qnap8528` |
| `enabled` | — | 是否响应按键；界面保存时固定写 1 | `1` |

`cmd_user=package` 时用的就是 `config/privilege` 里声明的应用用户（`username=qnapbtn`，与包名不同名；改名会让 `useradd` 的合法性检查过不了）。

LED 分类（QNAP 机型上 `qnap8528` 注册的节点）：

| 节点 | `max_brightness` | 说明 |
|---|---|---|
| `qnap8528::usb` | 1 | 前面板 USB Copy 键旁边那颗，最适合拿来做「按键指示」 |
| `qnap8528::status` | 2 | 系统状态灯（0/1/2 三档，本程序按开关量用） |
| `qnap8528::hdd1..4` | 2 | 硬盘活动灯，会被磁盘读写占用，不建议抢 |
| `qnap8528::panel_brightness` | 100 | 面板亮度，不是开关量 |

点亮时写的是节点的 `max_brightness`，不是固定的 1 —— 否则在 `max=2` 的节点上只有半亮。

## 三种常见用法

**1）按键 → 跑脚本（最通用）**

```ini
action=command
command=/usr/local/apps/@appdata/com.BI9BZW.panelbtn/scripts/toggle.sh
cmd_user=root
led_mode=solid
```

**2）按键 → 开关一个 systemd 服务，灯跟着状态走**

```ini
action=toggle_unit
unit=getty@tty1.service
led_mode=solid
boot_stop=0
```

按一下 `stop`，再按一下 `start`；灯亮 = 服务在跑，灯灭 = 服务停着。连按有 `TOGGLE_LOCK` 保护，不会并发打架。

> `getty@tty1.service` 在本项目作者的机器上被飞牛改过 `ExecStart`（指向 `/usr/trim/bin/trim-tty`）且 `Restart=always`，`systemctl stop` 不会触发自动重启，所以能安全地来回切换；**不要**用 `systemctl mask` 代替（会破坏开机自愈）。

**3）灯完全交给脚本**

```ini
cmd_user=root
led_mode=off
command=/usr/local/apps/@appdata/com.BI9BZW.panelbtn/scripts/my-led.sh
```

`led_mode=off` 时程序一个字节都不写 LED；脚本里自己按业务点灯、灭灯：

```bash
#!/bin/sh
LED=/sys/class/leds/qnap8528::usb
echo none   > $LED/trigger
echo 1      > $LED/brightness
systemctl start getty@tty1
# ... 做事 ...
echo 0      > $LED/brightness
```

## 手动触发一次

状态页是只读的，动作接口只开在 unix socket 上（`0660`，root 可访问），所以局域网里的其他人没法远程按你的按钮：

```bash
sudo curl --unix-socket /run/qnapbtn/ctl.sock -X POST http://localhost/trigger
```

对 TCP 端口发 `POST /trigger` 会返回 `403`。

## 文件布局（安装后）

```
/usr/local/apps/@appcenter/com.BI9BZW.panelbtn/     # 程序（TRIM_APPDEST）
    qnapbtn.py  gen_wizard.py  write_conf.sh
/usr/local/apps/@appconf/com.BI9BZW.panelbtn/       # 配置（TRIM_PKGETC）
    config.conf  config/privilege
/usr/local/apps/@appdata/com.BI9BZW.panelbtn/       # 数据（TRIM_PKGVAR）
    trigger.log  daemon.log  wizard.log  qnapbtn.pid
/var/apps/com.BI9BZW.panelbtn/                      # 上面 etc / var 的符号链接入口
/var/apps/com.BI9BZW.panelbtn/wizard/               # 设置页定义，保存后回填 initValue
/run/qnapbtn/ctl.sock                               # 控制接口
```

`daemon.log` 收的是进程 stdout/stderr，超过 5MB 启动时轮转一份 `.1`；`trigger.log` 由程序自己在 1MB 时轮转。

## 从源码打包

```powershell
# 需要官方 fnpack（Windows / Linux / macOS 版本均可）
.\tools\build.ps1              # 未签名，本地自用
.\tools\build.ps1 -Sign        # 用已导入的开发者证书签名（上架用）
```

产物名由 `manifest` 的 `appname` + `version` 决定，即 `com.BI9BZW.panelbtn_<version>_x86.fpk`。签名模式下 `build.ps1` 会给 `fix-fpk-mode.ps1` 传 `-SkipAppTgz`：只改外层 `cmd/*` 的权限位，绝不重压 `app.tgz`（重压会改变它的内容哈希，`META-INF/checksums.json` 立刻失效）。

签名流程（上架必须）：

```bash
# 生成私钥 + CSR（只上传 .csr，私钥留在本地）
openssl req -new -newkey rsa:2048 -nodes -keyout developer.key -out developer.csr \
  -subj "/CN=YOUR NAME/O=YOUR NAME/OU=P1"

# 开发者中心上传 CSR、下载证书后
fnpack cert import -key ./developer.key -crt ./developer.crt
fnpack cert status
fnpack build
```

> **Windows 打包的坑**：Windows 版 `fnpack` 打出的 `cmd/*` 权限位是 `0666`，装进 fnOS 后脚本不可执行。`tools/fix-fpk-mode.ps1` 会重写 tar 头修掉这个问题，`build.ps1` 已经自动调用。包内 `.py` / `.sh` 一律用 `python3` / `bash` 显式调用，不依赖可执行位。

## 调试

```bash
sudo trim-cli restart-app com.BI9BZW.panelbtn   # 或应用中心的「停止 / 启动」

tail -f /var/apps/com.BI9BZW.panelbtn/var/trigger.log
tail -f /var/apps/com.BI9BZW.panelbtn/var/daemon.log
sudo evtest /dev/input/event6       # 确认按键真的产生 BTN_2 事件
cat /sys/class/leds/qnap8528::usb/brightness
```

把 `debug` 打开会记录每一个输入事件，用来确认「按键有没有到内核这一层」很方便。

自测：

```powershell
python tools\test_toggle.py     # LED 锁定 / 切换语义 / 状态页渲染
python tools\test_control.py    # 执行身份 / 只读状态页 / unix socket 控制通道
```

`input_event` 结构体长度是 24 字节（`<qqHHi`），写成 `<llHHi`（16 字节）会读出乱码长度、事件永远解析不到——这是本项目踩过的最费时的坑。

## 已知限制

- 只对装了 `qnap8528` 模块的 QNAP 机型有意义；模块是 out-of-tree 的，内核升级后需重新编译，本应用不管这件事。非 QNAP 机型可以正常安装、启动、改设置、看状态页，只是按键不会响应。
- 按键只有三种（`BTN_0/1/2`），没有长按 / 双击识别；需要复杂语义请在脚本里做。
- 面板蜂鸣器在 fnOS 上通常被 `modprobe.blacklist=pcspkr` 屏蔽，无法用「响几声」做提示，只能靠 LED。
- 状态页端口固定写在 `ui/config` 的 iframe 里（`8899`）。把 `http_port` 改成别的值后，桌面图标会打不开，改回 8899 或直接访问新端口即可。
- 命令以 `root` 执行意味着「按键」等价于一次 root 操作；把 `cmd_user` 设成 `package` 可以降权，但那样脚本就不能改服务或写 LED 了。
- 请勿把按键绑到关机 / 重启：防抖只有几秒，误触代价太高。

## 许可

MIT，见 [LICENSE](LICENSE)。

问题反馈：<https://github.com/MZYDJ/qnapbtn/issues>
