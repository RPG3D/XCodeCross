# XCodeCross：纯原生 Windows 交叉编译 UE5 到 iOS（MVP v2 修订版）

## 一、架构修订与目标边界

### 1.1 核心目标与架构升级（v1 → v2）
在 **无远程 Mac、无 WSL2、无管理员权限** 的前提下，直接在原生 Windows 上完成 Apple（`arm64-apple-ios` / `arm64-apple-macos`）C/C++/ObjC/ObjC++ 交叉编译、链接、资源组装、`rcodesign` 嵌套签名与 USB 真机部署，并接入 UE 5.5 UBT/UAT。

v2 架构解决了原方案的 3 个 P0 级硬伤：
1. **移除 WSL2 + `xcross-worker`**：实测 `iPhoneOS26.5.sdk` 仅 70 MB（8512 文件、11 个目录软链、74 个文件软链、0 大小写冲突），在纯 Windows NTFS 下用免管理员权限的 **NTFS Hardlink + Directory Junction** 即可 100% 还原，彻底消除 WSL2 跨 `/mnt/d/` 9P 协议 10x~50x I/O 衰减、`.d` 依赖路径反向转译和 Hyper-V 分发门槛。
2. **补全 Apple `compiler-rt` 与 `clang++` 链接驱动**：SDK 提取器同步抽取 `XcodeDefault.xctoolchain/usr/lib/clang/*/lib/darwin/libclang_rt.{ios,iossim,osx}.a` 并挂载进便携版 `LLVM 21.1.8` 的 `<resource-dir>/lib/darwin/`，通过 `clang++ --target=... -fuse-ld=lld` 驱动链接，确保 `@available`（`___isPlatformVersionAtLeast`）与 ARM64 LSE 原子操作零缺符号。
3. **基于真实 UE 5.5.1 源码重建 UBT 工具链**：`WindowsCrossIOSToolChain` **直接继承 `ClangToolChain`**（而非污染满 `/bin/sh -c` 与 `xcode-select` 的 `IOSToolChain` / `AppleToolChain`），并在真实拦截点 `RemoteMac.HandlesTargetPlatform()`、`ApplePlatformSDK.HasRequiredManualSDKInternal()` 与 `IOSPlatform.CreateToolChain()` 精准切入。

### 1.2 研发期双机角色（Windows 执行 + Mac 黄金对照）
- **Windows 主机**：承载便携版 `LLVM 21.1.8`、`rcodesign 0.29.0`、Rust 驱动 `xcross-driver`、物化后的 Apple SDK、UE 5.5.1 源码与打包/部署脚本。
- **本地 Mac（通过 TigerVNC / SSH `macmini` 连通）**：研发期用于导出证书/描述文件、拉取 SDK 与 `compiler-rt`、运行真 Xcode Ground Truth 构建与 `otool`/`vtool`/`nm`/`codesign --verify --deep --strict` 机械对照，以及直接真机运行 macOS ARM64 Metal 算子验证程序。
- **离线交付边界**：编译、链接、签名、`.ipa` 打包与 USB 安装均 100% 纯 Windows 离线运行；仅 iOS 17+ 首次挂载 Personalized Developer Disk Image（`pymobiledevice3 mounter auto-mount`）需一次性联网向 Apple TSS 签名 Manifest（挂载缓存后即可离线）。

### 1.3 MVP 能力边界

| 维度 | 当前已实现 / 支持 | 明确延后（非 MVP） |
| :--- | :--- | :--- |
| **宿主环境** | 纯原生 Windows（零 WSL2、零管理员权限） | Linux/WSL2 交叉宿主机 |
| **目标平台** | `arm64-apple-ios`（真机）与 `arm64-apple-macos`（Apple Silicon） | iOS 模拟器运行时、x86_64 |
| **语言与标准** | C / C++20 / Objective-C / Objective-C++（ARC & MRC）、异常、LSE 原子、`@available` | Swift 源码跨平台编译、CocoaPods / SPM |
| **UE 引擎接入** | UE 5.5.1 源码版 UBT/UAT 补丁（`bUseModernXcode=false` 经典管线） | Modern Xcode `.xcworkspace` 自动托管签名 |
| **着色器与资源** | 复用 UE 原生 Windows Cooker + 官方 Metal Developer Tools for Windows | 自研全功能 `actool` / `ibtool` |
| **打包与签名** | `xcross-pack`（`.xcframework` 切片、通配符 Entitlements 替换、嵌套 `rcodesign`、流式 `.ipa`） | App Store Connect 自动提审 |
| **合规策略** | BYO-SDK（仅提供本地拉取/流式 `.xip` 提取脚本，绝不分发苹果资产或 UE 预编译库） | 自动 Apple ID 下载器 |

---

## 二、总体架构与仓库布局

### 2.1 技术架构图

```mermaid
flowchart TD
    subgraph MacRef["本地 Mac (研发期黄金对照机)"]
        M_SDK["Xcode 26.6 SDK + libclang_rt"]
        M_GT["真 Xcode 基准编译 + otool/vtool/nm/codesign 校验"]
        M_RUN["Apple M4 真机执行 Metal Compute 冒烟验证"]
    end

    subgraph WinNative["纯原生 Windows (无 WSL2 / 无管理员)"]
        EXT["tools/sdk-extractor\n(pull-mac / extract-tar / extract-xip)\nNTFS Hardlink + Junction 零权限物化"]
        SDK["sdks/iPhoneOS.sdk & MacOSX.sdk\n+ darwin-rt (libclang_rt.*.a)"]
        LLVM["toolchain/llvm (便携 LLVM 21.1.8)\nclang++ / ld64.lld / llvm-ar / llvm-strip"]
        DRV["bin/xcross-{cc,cxx,ld,libtool,strip}.exe\n(Rust 原生多入口驱动)"]
        UBT["UE 5.5.1 UBT\nWindowsCrossIOSToolChain : ClangToolChain"]
        UAT["UE 5.5.1 UAT + Metal Developer Tools"]
        PACK["tools/xcross-pack\n.app + .xcframework + rcodesign + 流式 .ipa"]
        DEP["tools/xcross-deploy\npymobiledevice3 USB 部署"]
    end

    M_SDK -.一次性拉取或离线 .xip.-> EXT
    EXT --> SDK
    EXT -.同步 compiler-rt.-> LLVM
    SDK --> DRV
    LLVM --> DRV
    UBT -- 原生 NTFS @rsp & .d --> DRV
    DRV -- ARM64 Mach-O --> UAT
    UAT --> PACK
    PACK --> DEP
    PACK -.研发期自动 Diff.-> M_GT
    DRV -.macOS ARM64 冒烟.-> M_RUN
```

### 2.2 已落地仓库目录结构（`D:\XCodeCross`）

```text
D:\XCodeCross\
├── README.md
├── UE5_Windows_iOS_CrossCompile_MVP.md
├── bin\                            # 编译好的 Rust 驱动多入口硬链 (xcross-cc/cxx/ld/libtool/strip...)
├── toolchain\                      # (.gitignore) 便携版 LLVM 21.1.8 + rcodesign 0.29.0
├── sdks\                           # (.gitignore) 物化后的 iPhoneOS.sdk / MacOSX.sdk / darwin-rt
├── tools\
│   ├── sdk-extractor\              # xcross_sdk_extract.py (tar / SSH pull-mac / Xcode.xip 流式过滤)
│   ├── xcross-driver\              # Rust 原生交叉编译驱动源码 (零外部 crate)
│   ├── xcross-pack\                # xcross_pack.py (.app/.xcframework/Entitlements/rcodesign/流式 .ipa)
│   └── xcross-deploy\              # xcross_deploy.py (pymobiledevice3 封装)
├── templates\
│   └── ios-minimal\                # 预编译 LaunchScreen.storyboardc 模板
├── samples\
│   ├── metal-hello\                # M1 iOS ARM64 压测样本 (C++20+异常+原子+@available+ObjC++ ARC+Metal)
│   ├── macos-metal-smoke\          # macOS ARM64 真机执行样本 (Apple Silicon Metal GPU Compute 核校验)
│   └── ue5-min-program\            # 独立最小 UE 5.5.1 C++ Program 工程 (XCrossUEProgram)
├── ue5-patch\
│   ├── UBT\WindowsCrossIOSToolChain.cs
│   └── apply_ue5_patch.py          # 幂等应用/回滚 UE 5.5.1 UBT & UAT 补丁
└── scripts\
    ├── mac-baseline-diff\mac_diff.py   # 一键 Mac Xcode Ground Truth 对照 + 真机执行
    └── audit-ue5-ios\audit_ue5_ios.py  # UE5 ThirdParty iOS .a Bitcode/LTO/Swift 审计
```

---

## 三、核心组件实现规范

### 3.1 SDK 提取与零管理员 NTFS 物化（`tools/sdk-extractor/xcross_sdk_extract.py`）
- **文件软链 → NTFS Hardlink（`os.link`）**，**目录软链 → NTFS Junction（`mklink /J`）**，多轮迭代解析链式软链（如 `Headers -> Versions/Current/Headers`、`Current -> A`），普通用户零提权即可 100% 还原。
- **Windows 非法字符防护**：自动跳过 `MacOSX.sdk/usr/share/man/` 中含冒号 `:` 的 Tcl man 手册文件名（如 `ttk::progressbar.ntcl`）。
- **Apple `compiler-rt` 自动挂载**：把 `libclang_rt.{ios,iossim,osx}.a` 硬链进 `toolchain\llvm\lib\clang\21\lib\darwin\`，让上游 Clang 21 像原生 Xcode 一样自动链接 runtime。
- **官方 `Xcode.xip` 流式过滤**：纯 Python 标准库实现 `XAR TOC -> PBZX (XZ 分块) -> CPIO (ODC/NEWC)` 流式扫描，仅抽取 `iPhoneOS.sdk` 与 `libclang_rt.*.a`，避免落盘 35~40 GB 全量 Xcode。

### 3.2 原生 Rust 交叉编译驱动（`tools/xcross-driver/`）
- 单一零依赖 Rust 可执行文件（Release 约 300 KB），通过 `argv[0]` 多入口分发 `xcross-cc` / `xcross-cxx` / `xcross-ld` / `xcross-ar` / `xcross-libtool` / `xcross-strip`。
- **完整 `@rsp` 只读窥探**：在不展开重写原生 Windows `@response.rsp` 的前提下，窥探内部 `-c` / `--target=` / `-isysroot` / `-platform_version`，确保 UBT 编译单元绝不会被误注链接参数。
- **Apple 参数转译**：将 `-arch arm64` + `-miphoneos-version-min=15.0` 归并成 `--target=arm64-apple-ios15.0`；自动读取 `SDKSettings.json` 注入 `-Wl,-platform_version,ios,<min>,<sdk>`；过滤 `-fapple-link-rtlib`、`-Wl-no_pie`、`-Wl,-ld_classic`、`-index-store-path` 等 Apple 私有参数。
- **Apple `libtool -static` 仿真**：`xcross-libtool.exe` 映射到 `llvm-ar --format=darwin`，支持 `-filelist` 并在输入包含 `.a` 静态库时通过 MRI 脚本自动扁平化合并。

### 3.3 打包、嵌套签名与流式 `.ipa`（`tools/xcross-pack/xcross_pack.py`）
- **免 OpenSSL 3 坑**：直接从 `.mobileprovision` 原始字节截取 `<?xml ... </plist>` 解析 `Entitlements`，自动把通配符 `TEAMID.*` 替换为真实 `CFBundleIdentifier`（含 `keychain-access-groups`）。
- **`.xcframework` 支持**：解析 `Info.plist` 精准挑选 `ios` 非模拟器 `arm64` 切片并嵌入 `Frameworks/`。
- **由内向外嵌套 `rcodesign` 签名**：先签 `Frameworks/*.dylib`、`.framework` 与 `PlugIns/*.appex`，最后带 `--entitlements-xml-file` 签主 `.app`（支持 `.p12` + WWDR 中间证书链，或无证书 `--adhoc` 对照模式）。
- **流式合规 `.ipa` 打包**：4 MB 分块流式写入防止大 `.pak` OOM；`.pak` / `.ucas` / `.utoc` / `.metallib` / `.car` / `.png` 使用 `ZIP_STORED`；按文件头自动识别 Mach-O 并写入 POSIX `external_attr`（可执行/`dylib` `0o100755`，数据 `0o100644`，目录 `0o040755`）。

---

## 四、UE 5.5.1 精准改造清单（基于真实源码）

经审计 `D:\UE\UnrealEngineSourceCode`（UE 5.5.1），UBT/UAT 仅需 1 个新增文件 + 4 处外科手术式挂钩（已封装在 `ue5-patch/apply_ue5_patch.py`，支持 `--revert` 一键无损还原）：

| UE 5.5.1 真实源码路径 | 改动方式 | 核心职责 |
| :--- | :--- | :--- |
| `Engine/Source/Programs/UnrealBuildTool/Platform/IOS/WindowsCrossIOSToolChain.cs` | 新增 | 直接继承 `ClangToolChain`：以 `-x objective-c++` / `-x objective-c++-header` 匹配 UE Apple 语义，原生 Win32 动作直调 `xcross-cxx.exe` / `xcross-ld.exe` / `xcross-libtool.exe` / `xcross-strip.exe`，原生 Windows `.rsp` 与 `.d` 依赖文件，彻底绕开 `/bin/sh -c`、`xcode-select` 与 `Apple_SDK.json` 版本映射 |
| `Engine/Source/Programs/UnrealBuildTool/ToolChain/RemoteMac.cs` | 3 行挂钩 | 在 `HandlesTargetPlatform()` 检测 `WindowsCrossIOSToolChain.IsEnabledForPlatform(Platform)` 时返回 `false`，直接放行 `BuildMode` 与 `CleanMode` |
| `Engine/Source/Programs/UnrealBuildTool/Platform/Mac/ApplePlatformSDK.cs` | 5 行挂钩 | 在 `HasRequiredManualSDKInternal()` 中当本机启用 `XCodeCross` 时返回 `SDKStatus.Valid`，免除 Windows 安装 iTunes 校验 |
| `Engine/Source/Programs/UnrealBuildTool/Platform/IOS/UEBuildIOS.cs` | 5 行挂钩 | 在 `IOSPlatform.CreateToolChain()` 中路由返回 `WindowsCrossIOSToolChain` |
| `Engine/Source/Programs/AutomationTool/IOS/IOSPlatform.Automation.cs` | 2 处挂钩 | `Package()` 在 Windows + `XCROSS_ROOT` 时跳过 `IPhonePackager` 转调 `xcross_pack.py`；`Deploy()` 转调 `xcross_deploy.py` |

### UE 5.5.1 第三方静态库与 Metal 工具链审计结论
- **ThirdParty iOS `.a` 全量审计（64 个库）**：真机 ARM64 完整 Mach-O 62 个（另 2 个为 Simulator 专用），**纯 LLVM Bitcode/LTO 对象 0 个，Swift 运行时引用 0 个**（52 个含附加 `__LLVM,__bitcode` 段会被 `ld64.lld` 安全忽略）。已实测用原生 `ld64.lld.exe` 联合链接 `libBLAKE3.a`、`libfreetype.a`、`libpng152.a`、`libharfbuzz.a`、`libcrypto.a` 直接通过（`LINK_EXIT=0`）。
- **Windows Metal 着色器编译**：`MetalShaderFormat.cpp` 原生支持在 Windows 调用 `C:\Program Files\Metal Developer Tools\ios\bin\metal.exe` 编译 `.metallib`（需安装官方 Metal Developer Tools for Windows 供 Cook 阶段使用）。

---

## 五、当前实测与 Mac 黄金对照验收记录

1. **SDK 物化验证（零管理员）**：
   - `iPhoneOS26.5.sdk`：8512 文件、74 硬链、11 联接、0 拷贝、0 断链。
   - `MacOSX26.5.sdk`：26776 文件、3924 硬链、3524 联接、0 拷贝、跳过 5569 个非法冒号 man 文件、0 断链。
2. **M1 iOS ARM64 Ground Truth Diff（`samples/metal-hello`）**：
   - 纯 Windows 产出 `MetalHello.app` / `MetalHello.ipa`，上传 `macmini`（Xcode 26.6）对照：
   - `file` 与 `otool -L`（8 项系统框架/库）**100% 一致**；`vtool -show-build` 为 `platform IOS / minos 15.0 / sdk 26.5`；
   - `plutil -lint Info.plist` **OK**；`codesign --verify --deep --strict --verbose=4 MetalHello.app` **通过**（`valid on disk` + `satisfies its Designated Requirement`）。
3. **M1 macOS ARM64 Apple Silicon 真机执行（`samples/macos-metal-smoke`）**：
   - 纯 Windows 编译、静态归档、`rcodesign` 签名后直接传至 `macmini`（Apple M4）运行：
   - 官方 `codesign --verify --strict` **通过**；真机运行 `@available`、LSE 原子操作、跨 `.a` C++ 异常、ObjC++ ARC、C++20 `std::span` 及 Apple M4 Metal GPU Compute 核（`checksum=1309440`），stdout 与真 Xcode 产物**逐字一致**。
4. **UE 5.5.1 UBT/UAT 编译与实测（M2-A 已打通）**：
   - 补丁后 `UnrealBuildTool.dll` 与 `IOS.Automation.dll` 在内置 `.NET 8.0.300` 下均 **0 警告 0 错误**通过。
   - 独立 UE 5.5.1 工程 `samples/ue5-min-program`（`XCrossUEProgram IOS Development`，含真实引擎 `Core` 18 个编译单元 + `ApplicationCore` / `IOSAppDelegate` + `Projects` + `Json` + `TraceLog` + `MiMalloc` + `libBLAKE3.a`）：
     - 纯 Windows 全量编完 28 个编译单元耗时 71.3s，增量编译+链接耗时 **12.75s**，产出 **12.24 MB** ARM64 iOS Mach-O（`XCrossUEProgram`）与 **3.69 MB** `XCrossUEProgram.ipa`。
     - 上传 `macmini` 终审：`file` 为 `Mach-O 64-bit executable arm64`，`vtool` 为 `platform IOS / minos 15.0 / sdk 26.5`，`otool -L` 全部 25 项为纯苹果系统框架/库，`plutil -lint` OK，`codesign --verify --deep --strict` **通过**（`hashes=3134+3`）。
5. **待真机阶段补齐项（需人工介入的外部依赖）**：
   - 安装官方 **Metal Developer Tools for Windows**（供 UE5 Cooker 离线产出 `.metallib`）；
   - 从 Apple Developer 账号在 Mac 导出开发证书 `dev.p12`（含 WWDR G3 证书）与匹配 Bundle ID 的 `.mobileprovision`，并在 Windows 装入 `pymobiledevice3` 连接 iPhone 真机完成最终 M3 装机验收。
