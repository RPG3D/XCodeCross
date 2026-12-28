---
name: xcodecross-install
version: 1.0.0
description: >-
  Install, launch, and verify Apple artifacts (.ipa, .dmg, .app) from Windows onto
  USB-connected iOS physical devices (xcross-device), remote Mac parallel iOS
  Simulator lanes, remote Mac macOS hosts (with native arm64 & Rosetta 2 x86_64
  execution), and capture live TigerVNC Mac desktop screenshots for visual QA.
  Use when the user asks to install an IPA/DMG/App, run on iPhone/Simulator/Mac,
  pull logs/screenshots/crash reports, debug a physical iPhone with LLDB, or visually verify via TigerVNC.
---

# XCodeCross 安装部署与实机验收指南 (`xcodecross-install`)

> **统一入口**：`D:\XCodeCross\bin\xcross.cmd install <ios-device|ios-sim|mac|vnc-snap>`。

---

## 1. USB 直连 iOS 真机 (`install ios-device`)

`install ios-device` 优先调用 Rust 桥接，未构建时使用 Python。`device` 和 `debug` 走仓库的 Python 设备桥。按[Windows 真机指南](../../../docs/windows-ios-debug.md)准备虚拟环境。

源码调试可先用 `debug check --json` 单独验证连接，再从本地配置运行 `debug status`、`debug offline`、`debug smoke`。保留用户已有 App 数据，普通附加复用现有 PID。仅按项目约定用 `debug resources --dry-run` 清点后同步所需文件。`0xe8008021` 先核对免费名额，`0xe8008026` 先核对开发者信任和联网验证。

### Step 1：探测设备与准备环境
```powershell
D:\XCodeCross\bin\xcross.cmd install ios-device --action devices --json
# 首次连接新机：配对 / 开启开发者模式 / 挂载 Personalized DDI / 检查 RSD 隧道
D:\XCodeCross\bin\xcross.cmd install ios-device --action prepare --auto-setup --json
```

### Step 2：一键安装并闭环验收（AI 推荐首选 `redeploy`）
```powershell
# 静态签名预检 -> 安装 -> 启动 -> 采样 syslog / 性能 / 截屏 / 沙盒 / 崩溃符号化
D:\XCodeCross\bin\xcross.cmd install ios-device --action redeploy `
  --ipa <dist\MyApp.ipa> --out-dir <tests\dev_run_01> --duration 10 --json
```
单项操作可用 `--action install|launch|uninstall|kill|screenshot|syslog|crash|verify-ipa`（搭配 `--ipa`、`--bundle-id`、`--udid`）。

---

## 2. 远端 Mac iOS 模拟器测试 (`install ios-sim`)

底层调用并行安全脚本 `xcross_parallel_sim.py`（支持 4 个隔离 lane，按 IPA SHA256 自动去重上传）。

```powershell
D:\XCodeCross\bin\xcross.cmd install ios-sim `
  --lane lane3 `
  --ipa <dist\MyApp-sim.ipa> `
  --host macmini `
  --out-dir D:\XCodeCross\.ultragamestudio\tests\sim_run_unique `
  --duration-sec 20 --fail-on-black --leave-running --json
```

**模拟器硬性安全护栏（必须遵守）**：
- 可用 lane：`lane0` / `lane1` / `lane2`（`A4C34B16-...`）/ `lane3`（`CC15E30C-...`）。
- **严禁测试保护设备 UDID**：`9F85E5B9-C9B8-47F5-87A3-B6164FD8D5CB`（CLI 已代码层拦截）。
- **严禁调用旧 `xcross_sim_test.py`**。
- **每次必须使用全新 `--out-dir`**（若未指定，CLI 自动追加时间戳生成唯一目录）。
- 默认策略：PASS 保留运行，FAIL 自动 terminate；加 `--leave-running` 令 FAIL 也保留便于排障。同一 lane 换新 bundle id 前，先手动 terminate 旧包或加 `--clean-install`。

---

## 3. 远端 Mac 安装与运行 `.dmg` / `.app` (`install mac`)

自动上传到 `~/Desktop/XCodeCross/tmp/mac_<ts>/`（安全避开 macOS TCC 顶层目录权限限制），依次执行 `hdiutil verify` → `codesign --verify --deep --strict` → `plutil -lint` → 可选安装到 `/Applications` → 可选按指定架构启动。

- **仅验证 + 挂载并同时启动 `arm64` 原生与 `x86_64` Rosetta 2 双切片**：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd install mac `
    --artifact <dist\MyApp.dmg> --host macmini `
    --launch --launch-arch both --keep-mounted --open-finder --json
  ```
- **正式安装到 Mac `/Applications` 并原生启动**：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd install mac `
    --artifact <dist\MyApp.dmg> --host macmini `
    --install-to-apps --install-dir /Applications --launch --launch-arch native --json
  ```

---

## 4. 本机 TigerVNC 桌面实时抓屏验收 (`install vnc-snap`)

当 App 在远端 Mac 或 Simulator 窗口渲染后，直接抓取本机已连通的 TigerVNC 窗口画面（内置 `vnc_desktop.lock` 互斥锁，并发安全）：

```powershell
D:\XCodeCross\bin\xcross.cmd install vnc-snap --json
```
拿到 JSON 返回的 `images` 路径（优先看 `*_pw.png`）后，直接用 `read_file` 查看图片进行视觉验收。
- 若需点击/按键交互 Mac 桌面，调用 `D:\XCodeCross\.ultragamestudio\scripts\vnc_click.py` / `vnc_press_key.py` / `vnc_drag.py`（三者均已内置桌面互斥锁，严禁外层再套锁）。
- 归档已验证产物到 Mac 时，写入 `~/Desktop/XCodeCross/verified-builds/<子目录>/`，绝不直接 `ls ~/Desktop/XCodeCross` 顶层。
