# 在 Windows 调试 USB 连接的 iPhone

目标是用本机 LLDB 在 iPhone 上命中应用自己的断点，看到正确的源码和调用栈，再让应用继续运行。可以从安装好的 App、已有 IPA 或源码开始。下面的命令在仓库根目录的 PowerShell 中运行。把 `*.json` 示例复制成同目录的 `*.local.json` 再修改，Git 会忽略本地配置。

| 已有条件 | 起点 | 可以跳过 |
| --- | --- | --- |
| 手机已有可调试的 App，本地有同一构建的 Mach-O 和 dSYM | `offline → status → check → smoke` | 下载、编译、打包和重签 |
| 有开发 IPA 和匹配 dSYM | [已有包示例](../examples/ios-prebuilt.json)　`extract → offline` | 编译。签名已符合条件时直接 `install` |
| 有原生 Xcode 工程 | [可运行样例](../examples/ios-native.json)　`build → symbols → offline` | 取包和替换主程序 |
| 有项目包体，想替换 UE 主程序 | [独立引擎示例](../examples/ios-ue.json)　`build → symbols → stage` | 已有匹配的新主程序和 dSYM 时跳过前两步 |

`stage` 的输出需要签装。可用 Windows 上的 Sideloadly 交互完成，也可用已有的开发证书、描述文件和 `rcodesign`。`resources` 只适用于确实需要外部资源的项目。每步独立执行，自动化调用先检查 `$LASTEXITCODE`，失败时停止后续步骤。

## 1. 最小环境和连接

- 取包、检查和处理 IPA 使用 Python 标准库。建议 Windows x64 Python 3.12，仓库的 `bin\xcross.cmd` 通过 `python` 启动。设备桥优先使用下面的虚拟环境。使用 Python 3.11 或更高版本运行调试命令。
- USB 需要 Apple 移动设备驱动及服务、数据线、解锁的手机。配对时在手机上确认信任此电脑。按手机提示启用开发者模式，重启后继续确认。应用开发者的信任是另一项设置。
- 使用带 Python 支持的 Windows `lldb.exe`。可从仓库的 `toolchain/llvm/bin`、系统 LLVM 或 PATH 找到，也可单独传 `--lldb`。仅调试现有构建无需 Rust、iOS SDK、Xcode 登录或签名工具。

```powershell
python -m venv .\tools\xcross-deploy\.venv
$py = '.\tools\xcross-deploy\.venv\Scripts\python.exe'
& $py -m pip install 'pymobiledevice3==11.84.0'
$xc = '.\bin\xcross.cmd'
& $xc device --json doctor
& $xc device --json devices
& $xc device --json prepare
& $xc debug check --json
```

`prepare` 请求显示开发者模式选项、准备开发者镜像并测试连接，按设备提示手动确认。已有可用环境可直接 `check`。`check` 只连调试服务，不启动或附加 App。多台设备连接时，设备命令写 `device --udid $id --json prepare`，调试命令写 `debug check --udid $id --json`。`debug` 要求选中唯一 USB 设备。

Windows 上 LLDB 内嵌的 Python 版本可能和设备桥不同。查看 LLVM 的 `bin/python3*.dll` 和 `lib/site-packages/lldb`，缺失时安装匹配版本的 Python 和带绑定的 LLVM。按需在本地配置填写 `python_home`（含 `Lib/encodings` 的解释器根目录）和 `python_path`（含 `lldb` 的目录）。只传给 LLDB 子进程，避免全局设置 `PYTHONHOME`。

## 2. 选择包体和本地符号

### 已有 IPA 或 CI 产物

```powershell
Copy-Item .\examples\ios-prebuilt.json .\examples\app.local.json
$cfg = '.\examples\app.local.json'
# 编辑本地配置后检查路径。此步不执行取包工具，也不访问设备。
& $xc debug plan --config $cfg --json
& $xc debug extract --config $cfg --json
& $xc debug offline --config $cfg --json
```

`ipa` 指向原包，`binary` 是本机主程序文件，`frameworks` 是本机框架缓存目录。`extract` 只写指定的输出，既有目标会被拒绝。已有主程序时只取框架可加 `--frameworks-only`。若本来就有全部调试文件，跳过提取。`dsym` 接受 `.dSYM` 目录或其中的 DWARF 文件。没有独立 dSYM 时可去掉此项，实际能否按行下断点由 `offline` 验证。

`source_map` 的键是 DWARF 记录的编译路径前缀，值是本机已有的对应目录。源码应与二进制同版本。无需映射时删除该项。`breakpoint` 可填 `Game.cpp:42`、`Game::Tick` 或地址。`expect_function` 是命中函数必须包含的字符串，按需设置。

取包工具由项目选择。已有文件直接填写 `ipa` 即可。下面的 `fetch_command` 是可选接入示意，需替换为项目自己的程序和参数。

```json
{
  "ipa": "E:/Artifacts/Development.ipa",
  "cwd": "F:/My Project",
  "fetch_command": ["D:/Tools/artifact-client.exe", "get", "BUILD_ID", "--out", "{ipa}"]
}
```

显式执行 `& $xc debug fetch --config $cfg --json` 才会调用它。`fetch_command` 和 `build_command` 都是参数数组，直接启动进程。不要拼接 shell 命令，不要把令牌或密码放入参数、日志或示例。只执行可信的本地配置。占位符可用 `{root}`（仓库根目录）、`{python}`（当前解释器）及已配置的路径，如 `{engine_root}`、`{project}`、`{binary}`。单个参数中的空格无需嵌套引号。

`fetch_command`、`build_command`、`build_args` 和 `launch_args` 都支持 `{{name}}` 转义。比如 `["--source={ipa}", "--template={{ipa}}", "{{word}}"]` 会展开第一个参数中的包路径，后两个参数分别保留 `--template={ipa}` 和 `{word}`。普通 JSON 对象的花括号无需改写。未配置的单层路径占位符仍会报错。

### 从原生工程在 Windows 生成调试包

另备 Rust/Cargo 与 Windows MSVC 链接环境、LLVM 的 `clang`、`ld64.lld`、`llvm-ar` 等主机工具，以及自行取得的 Apple SDK 和对应的 Darwin compiler-rt。SDK 和签名材料不随仓库分发。使用已有 SDK profile，或从自己的 Xcode XIP 中提取。

```powershell
.\scripts\build-driver.ps1
$env:XCROSS_LLVM_BIN = 'D:\Tools\LLVM\bin'
python .\tools\sdk-extractor\xcross_sdk_extract.py extract-xip --xip 'E:\SDK\Xcode.xip' --dest '.\profiles\xcode-local' --platforms ios
$env:XCROSS_PROFILE = (Resolve-Path -LiteralPath '.\profiles\xcode-local\profile.json').Path
```

已有 `sdks/iPhoneOS.sdk` 和 `sdks/darwin-rt` 可直接使用 `--profile legacy-sdks`。也可给 `profile` 指定任意盘符上的 profile.json。SDK profile 选择编译环境，手机的 `.mobileprovision` 决定签名授权，二者用途不同。

以下命令生成仓库自带的 iOS Metal 样例。`samples` 和 `out` 是本地生成目录。首次运行从空输出目录开始，已有样例若有手改请先保留。

```powershell
python -c "import sys; sys.path.insert(0,'scripts/canary-suite'); import init_canaries as c; print(c.create_canary1_ios())"
$cfg = '.\examples\ios-native.json'
& $xc debug build --config $cfg --json
& $xc debug symbols --config $cfg --json
& $xc debug offline --config $cfg --json
```

如果已经提供外部 `ipa` 且没填 `build_ipa`，原生入口只编译和链接，保留外部包体。原生构建默认选 `Debug / iphoneos / arm64`，启用调试信息并生成待签 IPA。`build_ipa` 单独指定构建输出，`ipa` 留给外部包体。`binary` 指向实际的链接产物。示例以 `main.mm:141` 验证 `main`，样例源码变化后按实际行号调整。入口断点只在启动时执行，已运行的进程应选择会再次执行的位置。

- `ld64.lld` 报 `unknown architecture arm64e.x1-ios` 时优先检查 SDK 和 LLVM 的组合。实测 iPhoneOS 27.2 的 .tbd 在 LLVM 22.1.5 失败，换用 [LLVM 23.1.7 Windows x64 完整工具包](https://github.com/llvm/llvm-project/releases/tag/llvmorg-23.1.7) 通过。[LLVM 对应修复](https://github.com/llvm/llvm-project/pull/224185)
- `symbols` 需要未 strip 的程序、链接所用的对象文件和可用的 `dsymutil.exe`。可指定 `--dsymutil`，也会查找 LLVM 和已有 Android NDK 的 Windows 主机工具。`llvm_bin`、`dsymutil`、`lldb` 可以来自各自的目录。
- 已有 dSYM 直接使用。生成命令拒绝覆盖。UUID 相同但 `__debug_info` 或 `__debug_line` 为空同样会报错。重签无法还原被裁掉的调试信息。

在 `.xcconfig` 里，搜索路径可以引用数组或多路径变量。引用数组后用 `$(inherited)` 或 `${inherited}` 追加的目录仍是独立项。`$(MY_INCS)` 可展开成多个目录，`"$(VENDOR)"` 保留为一个目录。自定义根变量里的 `D:/SDK Relative` 默认按一个带空格的绝对路径处理。如果要表示两个路径，请写成 `"D:/SDK" Relative` 或在工程里使用数组。含空格的路径建议逐项加引号。

### UE 项目和引擎在不同位置

```powershell
Copy-Item .\examples\ios-ue.json .\examples\game.local.json
$cfg = '.\examples\game.local.json'
# 先改为项目的实际目录、Target、程序名与签装 ID。
& $xc debug plan --config $cfg --json
& $xc debug build --config $cfg --json
& $xc debug symbols --config $cfg --json
& $xc debug extract --config $cfg --frameworks-only --json
& $xc debug stage --config $cfg --json
```

`project` 指向实际 `.uproject`，`engine_root` 可以是包含 `Engine` 的根目录或 `Engine` 自身。两者可在不同仓库、worktree 或磁盘。`target` 取自项目的构建目标，`executable` 取自 App 的 `CFBundleExecutable`，两者不必相同。`configuration` 默认 `Development`，可加 `build_args` 数组。`binary` 和 `dsym` 独立指向本次构建实际产物，不能根据版本号推断 UUID。

内置 UE 入口选择 UBT 的 `.exe` 或 `dotnet + .dll`，传入 iOS arm64、`-ForceDebugInfo` 和子进程 SDK 环境。可用 `ubt`、`dotnet` 覆盖自动发现。**要求引擎已有 Windows 本地 iOS 工具链支持**，普通 UBT 可能仍请求远程构建。XCodeCross 不会自动修改引擎、同步项目、烘焙资源或推断项目私有参数。未适配时使用构建系统提供的产物，或显式接入项目已有的 Windows 构建程序。

```json
{
  "project": "F:/Work/Project/Game.uproject",
  "engine_root": "D:/Engines/Custom UE",
  "binary": "E:/Build/Game",
  "build_command": [
    "pwsh.exe", "-NoProfile", "-File", "F:/Tools/BuildDevice.ps1",
    "-Project", "{project}", "-Engine", "{engine_root}", "-Output", "{binary}"
  ]
}
```

自定义 `build_command` 接管完整构建参数，不再附加 `build_args`。`build` 和 `fetch` 检查声明的输出文件存在。`unchanged_outputs` 列出文件标识、大小和修改时间均未变的产物，可能来自增量构建或取包缓存。核对日志、UUID 和源码版本后再使用。已有同一构建的游戏二进制及符号时，可以直接使用原包资源和框架，跳过 UBT。

`stage` 从原 IPA 流式生成新文件，保留资源和嵌套框架，按配置替换主程序和 Bundle ID，移除主 App 原签名目录及旧描述文件。它检查 iPhoneOS arm64、加密标记、主程序的必需内嵌库、dSYM UUID 及资源 CRC，不能验证全部运行时依赖或游戏资源版本。出现扩展时，改 ID 需要另行处理扩展 ID 与描述文件。只用获授权的未加密开发产物。没有原包时从项目自己的打包流程取得，不能只拿一个游戏可执行文件推断完整包体。

## 3. 签装和续签

**命令行指定的包优先于 JSON 配置。** 下表的顺序只用于同一来源内有多个候选项的情况。指定文件不存在时直接报错，不会打开另一个旧包。

| 命令 | 先查命令行 | 没有显式指定时再查 JSON |
| --- | --- | --- |
| `debug extract`、`debug stage` | `--ipa` → `--build-ipa` | `ipa` → `build_ipa` |
| `debug sideloadly` | `--output` → `--ipa` → `--build-ipa` | `output` → `ipa` → `build_ipa` |
| `debug install` | `--signed-ipa` → `--ipa` | `signed_ipa` → `ipa` |

### Windows 个人账号

```powershell
# 若要替换主程序或改 ID，先运行一次 stage。已有待签包可直接传 --ipa。
& $xc debug sideloadly --config $cfg --sideloadly 'C:\Tools\Sideloadly\Sideloadly.exe' --json
# 手动完成后回读设备
& $xc debug status --config $cfg --json
```

1. `sideloadly` 返回 `waiting_for_user` 只表示已调用桌面程序。对照返回的 `ipa` 路径检查窗口里的 IPA 和设备，必要时手动选同一个文件。在 Sideloadly 内登录和验证，开启自动刷新，再执行签装。命令不接收 Apple 密码、验证码，不代点重试。
2. `bundle_id` 是目标基础 ID。部分签装工具会追加团队后缀，可用 `allow_team_suffix: true` 允许受限匹配，或填 `installed_bundle_id` 精确指定手机上的 ID。可选 `build_number`（字符串）和 `executable` 能防止连错版本。存在歧义时直接指定完整 ID。
3. `status` 成功表示查询完成，核对 `installed=true`、`is_placeholder=false`、`get_task_allow=true` 以及可取得的 `profile.expired` 和 `profile.target_udid_matched`。`profile_validated=true` 仍不能证明首次启动已获信任。首次安装后保持 iPhone 联网，按系统提示在「设置 → 通用 → VPN 与设备管理」核对并信任自己的开发者身份。
4. [Apple Personal Team 限制](https://developer.apple.com/help/account/basics/about-your-developer-account/)包括单台设备最多 3 个免费开发 App、描述文件有效期 7 天。[Sideloadly 自动刷新](https://sideloadly.io/faq.html)需要电脑上的守护进程能通过 USB 或已配置的 Wi-Fi 检测到手机。保留缓存，更新时使用同一账号和 Bundle ID。再次读取 `profile.expiration_date` 验证到期时间是否延后。自动刷新仍需重新签发。

### 已有开发证书和匹配描述文件

使用自己有权使用的 P12 和覆盖目标 UDID、App ID、开发证书并允许 `get-task-allow` 的描述文件。`XCROSS_RCODESIGN` 可指向已安装的 `rcodesign.exe`。以下示例沿用已有包示例的 `output`。

```powershell
& $xc sign resign-ipa --ipa '.\out\debug\ForSigning.ipa' --out '.\out\debug\Signed.ipa' --p12-file 'E:\Signing\developer.p12' --p12-password-file 'E:\Signing\developer.pass' --mobileprovision 'E:\Signing\development.mobileprovision' --json
& $xc sign verify --target '.\out\debug\Signed.ipa' --json
& $xc debug install --config $cfg --signed-ipa '.\out\debug\Signed.ipa' --json
```

原包已具备调试签名时直接 `debug install`。命令会按所选设备检查签名权限和描述文件，配置了 `binary` 时会比对 iPhoneOS arm64 主程序的 UUID。权限数据损坏或截断时无法确认调试授权，安装会停止。若包中缺少构建号，只有显式要求 `build_number` 时才因缺少该字段而拒绝安装。

`debug install` 不主动卸载。安装相同 ID 仍可能更新现有 App，请先备份重要数据。

> **注意，`--clean` 会删除目标应用及沙盒。** 如果旧脚本同时传了 `--no-verify --clean`，升级后会真正执行卸载。要保留数据，请移除 `--clean`。Rust 设备桥在上传前卸载，Python 设备桥在 IPA 上传校验后卸载。后续安装失败无法自动恢复原数据。

低层命令 `device install` 和 `device redeploy` 仅在显式清装时卸载。`--no-verify` 跳过签名预检，仍需直接提供一个 `.ipa` 文件或 `.app` 目录来确定唯一目标。`redeploy` 在停止进程前核对显式 Bundle ID，安装前再次确认包内 ID 一致。设备查询或卸载失败时停止。首次安装返回 `clean_reinstall=false`，成功卸载再安装才为 `true`。

静态预检无法代替系统最终验签。`--allow-adhoc` 只适用于本地结构检查。若 `rcodesign` 报 PFX 密码错误，先在本机核对密码文件和 P12 导出工具的兼容性。不要把密码或证书发到聊天或仓库。

仅保留描述文件允许且项目需要的能力。改 ID 或移除推送、App Groups、钥匙串共享等能力会影响对应功能。内嵌 framework 和 dylib 需要与主 App 一起重签。Ad hoc 本地签名不能为普通 iPhone 提供开发授权。

## 4. 可选的资源同步

先核对包体自身是否已能进入目标场景。只有项目确实依赖外部资源时才填 `resources`，目标路径以该 App 的沙盒根目录为起点，使用正斜杠和项目自己的目录约定。

```json
{
  "resources": [
    {"source": "E:/Content/*.pak", "destination": "Documents/Content/Paks/"},
    {"source": "F:/Data/Extra", "destination": "Documents/Extra"},
    {"source": "E:/Content/version.json", "destination": "Documents/version.json"}
  ]
}
```

```powershell
& $xc debug resources --config $cfg --dry-run --json
& $xc debug resources --config $cfg --json
```

预览只清点本地文件。单文件需包含目标文件名，目录递归复制内容，通配符只支持最后一层文件名。实际写入走 House Arrest，需设备允许访问此 App 容器。按数组顺序传输，先写 `.xcross.part`，校验后改名。相同内容跳过，已验证前缀可续传，已有不同文件拒绝覆盖。不会删除沙盒里的其他文件。涉及启动开关或版本清单时放在资源后面。

## 5. 验证源码断点

```powershell
& $xc debug offline --config $cfg --json
& $xc debug status --config $cfg --json
& $xc debug check --json
& $xc debug smoke --config $cfg --log ".\out\smoke-$(Get-Date -Format yyyyMMdd-HHmmss).log" --json
& $xc debug attach --config $cfg
```

- `offline` 不连手机。核对断点位置、主模块 UUID、函数名和行号。优化或内联可能让 LLDB 把断点移动到相邻行。精确行校验失败时，检查源码版本或选择可执行行。
- `smoke` 优先附加正在运行的进程。未运行时用 DVT 挂起启动，再按 PID 附加。`launch_args` 只用于新启动。测试自动继续，命中后输出调用栈并分离。要求实际断点停止、断点编号、PID、主程序 UUID 以及指定的行号和函数都匹配。仅第一次附加产生的 `SIGSTOP` 不算命中。把 App 放到前台，执行能到达断点的操作。
- `attach` 把终端交给交互式 LLDB。有 `breakpoint` 时继续到断点，不填时停在附加位置。可用 `thread backtrace`、`frame variable`、`register read`、`continue`，结束用 `process detach` 后 `quit`。交互模式不支持 `--json`。
- 已有适配的设备符号可将 `device_support` 指向包含 `Symbols/usr/lib` 与 `Symbols/System/Library` 的目录，按设备和系统构建号区分。没有时省略该项。本次 Windows LLDB 22.1.5 与 iOS 26.0.1 实测，两种方式都能命中同一 C++ 源码断点。一次有缓存约 27 秒，一次无缓存约 92 秒，均为 LLDB 日志记录的时间范围。设备和应用不同，耗时会变化。没有缓存时系统库符号、Objective-C 单步可能受限。系统符号不能替代 App 的 dSYM。

### 路径和覆盖规则

相对路径以 JSON 所在目录为准，命令行覆盖路径以当前工作目录为准。JSON 推荐用 `/`，可使用环境变量。`--source-map 编译前缀 本机目录` 可重复，同一编译前缀以最后一个为准。`--break` 改了函数时同步改 `--expect-function`。批处理默认超时 300 秒，可用 `--timeout 600` 调整。`--log` 只写新文件。不要把包含本机路径、设备和账号信息的日志或 `verify-ipa` 原始 JSON 直接公开。

```powershell
& $xc debug smoke --config $cfg --break 'Renderer.cpp:120' --expect-function 'Renderer::Draw' --source-map '/ci/engine' 'D:\UE' --source-map '/ci/game' 'F:\Game' --timeout 600 --json
& $xc debug --help
```

## 故障定位

例如，`FBSOpenApplicationServiceErrorDomain(1) RequestDenied` 和 `FBSOpenApplicationErrorDomain(3) Security` 只说明系统拒绝了启动。若 SpringBoard 同时显示 `Profile Needs Network Validation`，先验证设备信任，再重试原 App。该组合曾在已具备调试签名的应用上出现，完成信任后无需重新编译或重签。

| 现象 | 下一项检查 |
| --- | --- |
| 设备未配对或已锁屏 | 解锁并确认「信任此电脑」，重新运行 `device --json devices` 和 `device --json prepare` |
| 开发者模式或镜像未准备好 | 检查 `prepare` 返回的各步骤，按系统提示重启和确认，再跑 `debug check` |
| `0xe8008021`，`maximum number of installed apps` | 免费 App 名额已满。先确认可删除的旧 App 和沙盒备份，释放一个名额后再 Retry。切勿自动删除 |
| `0xe8008026`、`Profile Needs Network Validation` 或启动被 `Security` 拒绝 | 先检查开发者信任、联网及 [Apple 首次启动验证](https://developer.apple.com/help/account/provisioning-profiles/provisioning-profile-updates/)。若仍失败，保留底层错误，核对签名和授权 |
| `No Accounts`、`No profiles` | 检查正在走哪条签装路径。Windows 个人账号可在 Sideloadly 内授权，无需在 Mac 的 Xcode 登录 |
| 描述文件有权限，仍无法附加 | 对照主程序签名中的 `binary_get_task_allow` 与描述文件权限，再确认设备实际安装的 ID、构建号和可执行名 |
| `process attach` 慢或无行号 | 分别运行 `check` 和 `offline`。确认 `frameworks`、`source_map`、设备符号目录以及 dSYM 属于正确构建。最后一条命令若是 `process continue`，检查断点是否会再次执行 |

## 复现边界

本仓库的原生 Metal 样例已在 Windows 上验证编译、链接、生成 IPA、生成 dSYM 与离线断点。另一份已授权的大型 UE 开发包验证了 Windows 替换主程序、18 个框架处理、个人签装后的状态读取、USB 连接、游戏线程和渲染线程断点及分离。该 UE 二进制和 dSYM 来自已有构建，未据此推断所有 UE 分支都能直接在 Windows 编译。Metal 样例没有安装到已满额的手机。

离线回归使用 `python -m unittest discover -s tests`。测试用合成 Mach-O、临时目录和模拟设备，不需要签名证书或手机。
