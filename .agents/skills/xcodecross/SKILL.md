---
name: xcodecross
version: 1.0.0
description: >-
  Native Windows cross-compilation, packaging, signing, notarization, deployment,
  and Xcode SDK lifecycle toolkit for Apple targets (iOS .ipa, iOS Simulator,
  macOS Universal arm64+x86_64 .app/.dmg). Use when the user asks to build, pack,
  sign, install, test, or update Xcode projects/artifacts on Windows, or to run
  end-to-end Apple delivery, attach LLDB to an iPhone or verify source breakpoints.
---

# XCodeCross 总控指南（Windows 原生 Apple 交叉编译与交付）

> 统一入口是仓库下的 `bin\xcross.cmd`。下文示例根目录可替换，批处理使用 `--json`，交互式 LLDB 使用终端。

## Windows 真机调试优先按已有产物选择入口

先读[操作指南](../../../docs/windows-ios-debug.md)。用 `debug plan --config <配置> --json` 核对本地路径，保持 IPA 来源、项目、引擎、编译命令、符号和源码映射独立。只执行用户信任的取包与构建命令，禁止假设特定盘符或包管理器。

- 已安装调试签名 App 时先 `debug status`、`debug check` 和 `debug offline`。不要求 SDK、rcodesign 或重新安装。
- 新包需要签装时可在 Windows 交互使用 Sideloadly，也可以用已有开发证书。不要索取 Apple 密码或验证码。
- 只有 `debug smoke` 真实命中预期断点，才报告源码调试成功。未验证的构建、自动续签或设备状态必须单列。

## 1. 先检查环境（1 秒快检）

执行任何构建/打包/部署前，如不确定当前激活的 Xcode Profile 或工具链状态，先运行：

```powershell
D:\XCodeCross\bin\xcross.cmd doctor --json
# 若涉及 USB 真机部署，追加 --check-usb
D:\XCodeCross\bin\xcross.cmd doctor --check-usb --json
```

核对返回 JSON 中 `"ok": true`、`active_profile.name`、`sdks`（`iphoneos` / `iphonesimulator` / `macosx`）和 `rcodesign` 均正常。

---

## 2. 按任务精准路由到专项 Skill

请只加载当前任务需要的专项 Skill，避免无关上下文：

| 任务场景 | 加载专项 Skill | 对应统一子命令 |
| :--- | :--- | :--- |
| 编译任意 `.xcodeproj` / `.xcworkspace` / `.xcconfig` / Universal 架构 / `lipo` | [`xcodecross-build`](../xcodecross-build/SKILL.md) | `xcross build` / `xcross lipo` |
| 从二进制或 `.app` 组装 `.ipa`、macOS `.app`、`.icns`、UDZO `.dmg` | [`xcodecross-pack`](../xcodecross-pack/SKILL.md) | `xcross pack app\|dmg\|icns\|ipa` |
| 独立签名、`.ipa` 换证书重签、Hardened Runtime、Entitlements、校验、Apple 公证 | [`xcodecross-sign`](../xcodecross-sign/SKILL.md) | `xcross sign bundle\|resign-ipa\|verify\|notarize\|inspect` |
| 安装与验收：USB iOS 真机、Mac 模拟器、Mac `.dmg`/`.app` 启动、TigerVNC 抓屏 | [`xcodecross-install`](../xcodecross-install/SKILL.md) | `xcross install ios-device\|ios-sim\|mac\|vnc-snap` |
| 升级新版本 Xcode Profile、切版本、跑 5 样本金丝雀门禁、增补 Flag 规则 | [`xcodecross-update`](../xcodecross-update/SKILL.md) | `xcross xcode list\|pull\|extract-xip\|verify\|canary\|use\|rules` |

完整子命令参数速查见 [references/cli-reference.md](./references/cli-reference.md)。

---

## 3. 端到端常用组合流

- **Xcode 工程 → macOS Universal `.dmg` → Mac 实机校验 + VNC 验收**：
  1. `xcross build -p <MyApp.xcodeproj> --sdk macosx --arch arm64 --arch x86_64 --dmg --out-dir <dist> --json`
  2. `xcross install mac --artifact <dist\MyApp.dmg> --host macmini --launch --launch-arch both --keep-mounted --open-finder --json`
  3. `xcross install vnc-snap --json`（再用 `read_file` 查看截屏 PNG）
- **Xcode 工程 → iOS 模拟器 `.ipa` → 远端 Mac Lane 实测**：
  1. `xcross build -p <MyApp.xcodeproj> --sdk iphonesimulator --out-dir <dist> --json`
  2. `xcross install ios-sim --lane lane3 --ipa <dist\MyApp.ipa> --fail-on-black --leave-running --json`
- **Xcode 工程 → iOS 真机 `.ipa` → USB 直连安装抓日志/截屏**：
  1. `xcross build -p <MyApp.xcodeproj> --sdk iphoneos --p12-file <cert.p12> --p12-password-file <pwd.txt> --mobileprovision <dev.mobileprovision> --out-dir <dist> --json`
  2. `xcross install ios-device --action redeploy --ipa <dist\MyApp.ipa> --out-dir <out> --json`

---

## 4. 全局硬性约束（Guardrails）

1. **引擎无关原则**：优先通过 `.xcodeproj` / `.xcworkspace` 走通用 AST 管道；绝不为了某个 App/游戏去硬编码修改 `D:\XCodeCross\tools\` 核心源码。
2. **数据与代码分离**：切 Xcode 版本只切 `profiles/xcode-<ver>/`，遇 Apple 新私有参数只改 `rules/apple-flags.json`；绝不向 `toolchain/llvm/lib/clang/*/lib/darwin/` 写入硬链。
3. **产物放隔离目录**：跨项目构建时，务必显式传 `--build-dir` 与 `--out-dir` 到临时/输出目录，避免污染目标工程源码树。
4. **始终带 `--json`**：AI 调用统一 CLI 时默认加 `--json`，直接从结构化 JSON 读取产物路径与错误原因。
