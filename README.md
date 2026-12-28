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

以下精选 **6 款高颜值代表工程**（**原生 Metal × 1 + Unity 2022 × 3 + UE 5.5.1 × 2**，**一游一图零重复**，全部为主关卡 / 战斗实机画面，无菜单帧与模板灰盒）均在 **纯 Windows 环境** 完成交叉编译与打包，部署至 **Apple M4 Mac mini** 的 **iOS 26.5 Simulator** 或 **macOS 原生 arm64** 实跑，并使用本机 **TigerVNC** 实拍抓屏：

![XCodeCross 纯 Windows 跨引擎编译与运行实测画廊](docs/images/verification-showcase-v2.png)

| 代表工程（一游一图） | 引擎 / 渲染管线 | Windows 交叉编译与打包链路 | 运行平台与实机验收 |
| :--- | :--- | :--- | :--- |
| **Apple Deferred Lighting**（官方 3D 圣殿示例） | 原生 Metal（Objective-C，多光源延迟渲染 + 动态阴影） | XCodeCross AST BuildPlan 直编 ObjC + `xcross-lipo` 合成 Universal + 打包签名¹ | **macOS Universal `arm64+x86_64`**（M4 原生 arm64 实跑、TigerVNC 实拍；另产出 iOS Simulator `.ipa`） |
| **3D Game Kit** | Unity 2022.1 Built-in RP | Unity 导出（`--burst-disable-compilation`）+ XCodeCross Route B 交叉编译 IL2CPP/原生库与打包 | iOS Simulator `arm64` · `Level1` 外星遗迹主关卡实机走位 |
| **Boss Room** | Unity 2022.1 URP 13.1.8 | Unity 导出（URP 13.1.8 对齐）+ XCodeCross Route B 交叉编译与打包 | iOS Simulator `arm64` · 地牢实时战斗与技能特效画面 |
| **BoatAttack** | Unity 2022.1 URP 水面竞速 | Unity 导出 + XCodeCross Route B 交叉编译与打包 | iOS Simulator `arm64` · 海湾竞速实机画面 · **3600s 长稳 Soak PASS** |
| **ActionRogueLike** | UE 5.5.1（C++ 第三人称动作工程） | Windows UBT 交叉编译 `arm64` 二进制 + XCodeCross 打包链路² | iOS Simulator `arm64` · Gideon 法术战斗特效实机画面 |
| **Content Examples**（`Reflections` 展厅） | UE 5.5.1（MobileHDR PBR 材质与光照展厅） | Windows UBT 交叉编译 `arm64` + XCodeCross 打包链路 | iOS Simulator `arm64` · 金属度/粗糙度材质展厅实机画面 |

¹ Deferred Lighting 的 Objective-C 编译、双架构链接、Universal Mach-O 合成、`.app` 组装与签名由 XCodeCross 在 Windows 完成；Apple 闭源容器资源（`.metallib`、`Assets.car`、`.storyboardc`）由 Mac 原生 `metal`/`actool`/`ibtool` 预编译后随包打入。为此 XCodeCross 通用前端新增了 `metal_library` target 类型识别、工程头文件目录自动搜索与 `CLANG_ENABLE_MODULES`（`-fmodules`）支持，无示例特判。
² ActionRogueLike 原 `TestLevel` 为灰盒教学关，图中为其原生 Gideon 角色、法术投射物、宝箱与火盆资产在隔离副本中搭建的特效展示场景（部分小兵使用金属替代材质），本地原工程未改动。此外此前亦已完成 UE 4.27.2 工程、Lyra 与 Canary 1–5（macOS Universal Hardened Runtime + UDZO `.dmg` + 公证）交叉编译验收，画廊仅精选画面表现最佳的 6 款代表作。画廊生成脚本见 [`scripts/build_readme_showcase.py`](scripts/build_readme_showcase.py)。

### 本轮新增 TigerVNC 实拍原图

<p align="center">
  <img src="docs/images/apple-deferred-lighting-temple.png" alt="Apple Deferred Lighting macOS Universal 实跑" width="49%" />
  <img src="docs/images/unity-3d-game-kit-ruins.png" alt="Unity 3D Game Kit iOS Simulator 实跑" width="49%" />
</p>
<p align="center">
  <img src="docs/images/unity-boss-room-dungeon.png" alt="Unity Boss Room iOS Simulator 地牢战斗" width="49%" />
  <img src="docs/images/ue5-actionroguelike-combat.png" alt="UE5 ActionRogueLike 法术战斗实机" width="49%" />
</p>
<p align="center">
  <img src="docs/images/ue5-content-examples-showroom.png" alt="UE5 Content Examples 材质展厅" width="49%" />
</p>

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

