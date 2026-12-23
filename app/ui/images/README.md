# 图标文件说明

桌面入口 `app/ui/config` 引用 `images/icon_64.png` 与 `images/icon_256.png`。

这两张是二进制 PNG，没有跟着源码放进仓库，但完整包含在发布包的 `app.tgz` 里（路径 `ui/images/`）。从仓库重新打包前，先把它们放回本目录：

- `icon_64.png` — 64×64，8756 字节
- `icon_256.png` — 256×256，112389 字节

从已安装该应用的 NAS 上取图：

```bash
cd /tmp && tar -xzf /usr/local/apps/@appcenter/qnapbtn/app.tgz ui/images
cp /tmp/ui/images/icon_*.png <repo>/app/ui/images/
```

或直接从发布包解出：

```bash
mkdir -p /tmp/fpk && tar -xzf qnapbtn_0.6.0_x86.fpk -C /tmp/fpk
tar -xzf /tmp/fpk/app.tgz -C /tmp/fpk
cp /tmp/fpk/ui/images/icon_*.png <repo>/app/ui/images/
```

字节数对了就说明拷全了（WSL/mmd 传输时容易被转成 CRLF 的只有文本文件，PNG 不受影响）。
