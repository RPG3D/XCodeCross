# XCodeCross

纯原生 Windows 通用 Xcode 交叉编译与 Apple 产物交付架构（支持 **iOS `.app`/`.ipa`**、**iOS Simulator `.ipa`**、**macOS Universal `arm64+x86_64` `.app`/`.dmg` + Hardened Runtime + 公证**）。

- **面向 Xcode 本身，与具体引擎/App 解耦**：OpenStep AST 解析任意 `.xcworkspace`/`.xcodeproj`（含 `PBXNativeTarget`、多目标依赖、Xcode 16 `PBXFileSystemSynchronizedRootGroup`、多级 `.xcconfig` 继承与条件设置、`.xcframework` 切片），编译前统一收敛为版本化 `BuildPlan IR` + `build.ninja`。
- **Xcode 升级零改源码**：通过 `profiles/xcode-<ver>/profile.json` 数据包隔离 SDK / `darwin-rt` / `DTXcode*` 元数据，通过 `rules/apple-flags.json` 外置 Apple 私有编译链接参数策略，配合 5 样本 Canary 自动门禁一键验收新版本 Xcode。
- **纯原生 Windows 交付闭环**：零 WSL2 / 零管理员权限 NTFS Hardlink+Junction SDK 物化；内置零依赖 Rust `xcross-lipo` 合成 Fat/Universal Mach-O 与 Fat `.a`；内置纯 Python HFS+ / Apple UDIF UDZO `.dmg` 与 `.icns` 生成；`rcodesign` 嵌套签名 + Hardened Runtime + Apple Notary API 公证装订。

---

## Windows 本机调试 iPhone

从 [Windows 真机调试指南](docs/windows-ios-debug.md) 选择入口。已有 App 和匹配符号可以直接附加，无需登录 Mac 的 Xcode。仅在本机编译时准备 SDK、LLVM 和构建工具。配置中的包体、编译命令、项目、引擎、符号、源码映射与资源路径可独立替换。

| 起点 | 示例配置 | 常用命令 |
| --- | --- | --- |
| 拿到 IPA 和匹配 dSYM | [ios-prebuilt.json](examples/ios-prebuilt.json) | `debug extract`、`debug offline` |
| 从源码构建原生 App | [ios-native.json](examples/ios-native.json) | `debug build`、`debug symbols` |
| 游戏包体和引擎分开，使用支持 Windows 本地 iOS 构建的 UBT 或项目命令 | [ios-ue.json](examples/ios-ue.json) | `debug build`、`debug stage` |

```powershell
# 预览配置，不取包、不构建、不访问设备
.\bin\xcross.cmd debug plan --config .\examples\ios-prebuilt.json --json
.\bin\xcross.cmd debug --help
```

签装可选 Sideloadly 交互授权或自备 P12 和开发描述文件。`debug check` 验证 USB 调试服务，`debug smoke` 验证真实断点并分离，`debug attach` 进入交互式 LLDB。详见[签装、续签、资源同步和报错处理](docs/windows-ios-debug.md#3-签装和续签)。

## 实测验证效果

以下 **12 款独立官方工程**（含 4 款 Unity 2022、4 款 UE 5.5.1、4 款 UE 4.27.2，**一游一图零重复**）均由 XCodeCross 在 **纯 Windows 环境** 完成原生交叉编译、资源打包与 `rcodesign` 签名后，直接部署至 **Apple M4 + iOS 26.5 Simulator** 实测采集（另已完成 **macOS Universal `arm64 + x86_64`** 双架构验收）：

![XCodeCross 纯 Windows 跨引擎编译与运行实测画廊](docs/images/verification-showcase.png)

| 验证维度 | 代表工程 / 产物（一游一图） | 目标平台与架构 | 验收结果 |
| :--- | :--- | :--- | :--- |
| **Unity 2022 (URP / 2D)** | `BoatAttack`（URP 3D 水面竞速） / `Trash Dash`（3D 跑酷） / `Chop Chop`（冒险手游） / `2D Lights`（法线与动态阴影） | iOS `arm64` | 2700s–3600s 长稳 Soak PASS |
| **Unreal Engine 5.5.1** | **Lyra Starter Game**（官方旗舰） / `StarterContent`（MobileHDR PBR） / `Vehicle`（Chaos 跑车） / `ThirdPerson` | iOS `arm64` | 1800s–3600s 长稳 Soak PASS |
| **Unreal Engine 4.27.2** | `MobileStarterContent`（PBR 云海） / `Paper2D` 横版卷轴 / C++ `ThirdPerson` / `TopDown` 光影 | iOS `arm64` | 1800s–3600s 长稳 Soak PASS |
| **原生 macOS & iOS Xcode** | `Canary 1–5`（`.xcodeproj` → `.app` / `.ipa` / UDZO `.dmg`） | macOS `arm64` Native + `x86_64` Rosetta 2 / iOS `arm64` | Hardened Runtime + 双架构 Metal Compute & Live Frames PASS |

---

## 目录结构

| 路径 | 分层 | 职责 |
| :--- | :--- | :--- |
| `profiles/` | 版本化资产层 (Data-Only) | `active.json` 与 `xcode-<ver>/{profile.json, iPhoneOS.sdk, iPhoneSimulator.sdk, MacOSX.sdk, darwin-rt/}`，多版本并存秒切 |
| `rules/apple-flags.json` | 外置策略层 | Apple Clang/ld64 私有 Flag 剥离/改写/平台附加规则（改配置不重编 Rust） |
| `toolchain/` | 纯净上游工具层 | 原生 Windows `LLVM 21.1.8`（零写入污染）与 `rcodesign 0.29.0` |
| `bin/` | 稳定核心驱动 | 多入口 Rust 驱动：`xcross-{driver,cc,cxx,ld,ar,libtool,lipo,strip,nm,objdump,readobj}.exe` |
| `tools/xcross_core/` | 共享核心库 | 统一版本化 `XcodeProfile` 解析器 |
| `tools/sdk-extractor/` | 资产提取器 | `pull-mac` / `extract-xip` / `extract-tar` / `create-profile` / `list-profiles` / `use-profile` / `verify` |
| `tools/xcross-cli/` | 统一 AI-First 门面 | `xcross.py` + `bin/xcross.cmd`，统一编排编译、打包、签名、安装、调试和更新 |
| `.agents/skills/` | AI Skill 套件 | 6 个模块化 Skill（`xcodecross`、`xcodecross-build`、`xcodecross-pack`、`xcodecross-sign`、`xcodecross-install`、`xcodecross-update`），通过 `scripts/install_skills.py` 跨 Agent 零复制挂载 |
| `tools/xcross-proj/` | 通用 Xcode 前端 | `openstep_plist.py` + `xcconfig.py` + `pbxproj_loader.py` → `BuildPlan IR` → `build_executor.py` (`build.ninja` + 并行增量 DAG) |
| `tools/xcross-xcodebuild/` | 统一编译入口 | 通用 `xcodebuild` 兼容驱动（`-project`/`-workspace`/`-scheme`/`-target`/`-sdk`/`-arch`/`KEY=VALUE`） |
| `tools/xcross-pack/` | 统一打包签名 | iOS `.app`/`.ipa` + macOS `.app`/Hardened Runtime/`.icns`/UDZO `.dmg`/Notary 公证 |
| `tools/xcross-deploy/` | 部署与模拟器 | `xcross_parallel_sim.py` 多 lane 模拟器测试与 `xcross_deploy.py` 真机部署 |
| `adapters/ue5/` | 引擎薄适配层 | UE5 `PBXLegacyTarget` 独立适配（与核心链路隔离） |
| `samples/canaries/` | 金丝雀工程 | 4 个通用原生 `.xcodeproj`（iOS Metal / macOS Universal / XCFramework+@rpath / Xcode 16 Sync Folder） |
| `scripts/canary-suite/` | 升级回归门禁 | `run_canary.py`（5 样本自动化编译 + Mac 真机/真 Xcode 对照验收） |
| `scripts/mac-baseline-diff/` | 黄金对照 | 与真 Mac Xcode 做 `file`/`vtool`/`otool`/`nm`/`codesign`/`plutil` 结构比对 |

---

## 快速开始

### 1. 检查当前激活的 Xcode Profile 与工具链
首次从源码构建时，先运行 `.\scripts\build-driver.ps1` 生成仓库未分发的驱动入口，再[准备本地 SDK](docs/windows-ios-debug.md#从原生工程在-windows-生成调试包)。

```powershell
.\bin\xcross-driver.exe doctor
python .\tools\sdk-extractor\xcross_sdk_extract.py list-profiles
```

### 2. 编译任意标准 Xcode 工程（自动出 `.app` / `.ipa` / `.dmg`）
- **macOS Universal (`arm64 + x86_64`) `.app` + Hardened Runtime + UDZO `.dmg`**：
  ```powershell
  python .\tools\xcross-xcodebuild\xcross_xcodebuild.py `
    -project .\samples\canaries\Canary2_MacUniversalApp\Canary2_MacUniversalApp.xcodeproj `
    -configuration Release -arch arm64 -arch x86_64 --dmg
  ```
- **iOS 真机 / 模拟器 `.ipa`**：
  ```powershell
  python .\tools\xcross-xcodebuild\xcross_xcodebuild.py `
    -project .\samples\canaries\Canary1_iOSMetalApp\Canary1_iOSMetalApp.xcodeproj `
    -sdk iphoneos -configuration Release
  ```
- **仅导出 `BuildPlan IR` JSON 排查配置**：
  ```powershell
  python .\tools\xcross-xcodebuild\xcross_xcodebuild.py -project MyApp.xcodeproj --plan-only
  ```

### 3. 跟进新版本 Xcode 的 4 步 SOP（零代码修改）
1. 提取新版本 Xcode 到独立 Profile 目录（从 Mac 拉取或离线 `extract-xip`）：
   ```powershell
   python .\tools\sdk-extractor\xcross_sdk_extract.py pull-mac --host macmini --xcode-path /Applications/Xcode.app
   ```
2. 校验新 Profile：
   ```powershell
   .\bin\xcross-driver.exe doctor --profile xcode-<新版本>
   ```
3. 运行 5 样本金丝雀自动回归门禁：
   ```powershell
   python .\scripts\canary-suite\run_canary.py --profile xcode-<新版本> --host macmini
   ```
4. 全绿后一键切换默认版本：
   ```powershell
   python .\tools\sdk-extractor\xcross_sdk_extract.py use-profile --name xcode-<新版本>
   ```

### 4. AI Skill 封装与统一 CLI (`bin\xcross.cmd`)
面向 AI Agent 提供统一结构化入口（批处理使用 `--json`，交互式 LLDB 直接使用终端）及 6 个按职责拆分的渐进披露 Skill。
- `xcodecross`（总控路由 & `doctor`）
- `xcodecross-build`（编译任意 `.xcodeproj`/`.xcworkspace` + Universal `xcross-lipo`）
- `xcodecross-pack`（打包 `.app`/`.ipa`/`.icns`/UDZO `.dmg`）
- `xcodecross-sign`（独立嵌套签名、`.ipa` 一键重签、校验与 Apple 公证）
- `xcodecross-install`（USB 真机 / Mac 模拟器 / Mac `.dmg`/`.app` 启动 / TigerVNC 抓屏）
- `xcodecross-update`（新版 Xcode 4 步零改码升级 SOP & 规则表管理）

将仓库内的 Skill 零复制（NTFS Junction）同步挂载到本机全部 AI Agent 全局目录（Antigravity / Claude Code / Codex / Gemini CLI）：
```powershell
python .\scripts\install_skills.py install
python .\scripts\install_skills.py status --json
```

