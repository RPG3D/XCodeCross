# iOS Native Debug · Unreal

在 Windows 本地 VS Code 中调试 USB 连接的 iPhone 上的 Unreal C++ / Objective-C++ 游戏。使用 VS Code 自带的断点、调用堆栈、变量、监视和调试控制台。第一版支持已安装的 iOS arm64 开发应用。UnrealSharp 的 C++ 宿主可以调试，C# 托管断点、Godot 适配和应用签装暂未包含。

## 从 XCodeCross 构建

在仓库根目录打开 PowerShell 7。构建需要 Node.js、npm、Python 3.11+ 和 `@vscode/vsce`。扩展没有 npm 运行时依赖。以下命令先执行离线测试，再把 VSIX 写入 `out/vscode/`。

```powershell
pwsh -NoProfile -File ./extensions/ios-native-debug/build.ps1
```

如果 vsce 不在 PATH，可传入 `-Vsce <vsce.cmd 的路径>`，或者在扩展目录执行 `npm install --no-save --no-package-lock @vscode/vsce@4.1.1`。传入 `-Install` 可在打包后安装到本机 VS Code。VSIX 不会复制 XCodeCross 的 Python 模块。安装后在用户设置中把 `iosNative.xcrossRoot` 指向要用的仓库根目录，再打开游戏工程。

## 第一次使用

1. 用 VS Code 打开受信任的 Unreal 项目目录或包含项目的工作区。打开左侧 **iOS Native**，检查项目、主程序和 Bundle ID。多个项目时点击「选择 Unreal 项目」，可以从列表选择或浏览其他目录。
2. 在项目的 C++ 文件中选择一行可执行代码，右键「验证光标所在行的 iOS 断点」。也可以在侧栏「离线验证断点」输入 `FEngineLoop::Tick` 或项目自己的函数名。输出面板会显示二进制 UUID 和解析到的源文件。此步不访问手机。
3. 如需独立符号，保留链接时的对象文件和静态库，点击「生成 dSYM」。默认输出到主程序同名的 `.dSYM` 目录，已有文件不会覆盖。更换构建后如果旁边有旧 dSYM，请先移走旧文件或在设置中指定匹配的符号。若未生成 dSYM，LLDB 仍可以通过未剥离主程序找到本机原始对象。
4. 在手机上安装与本地构建一致、带 `get-task-allow` 的开发签名应用。解锁手机，信任此电脑，启用开发者模式，准备与系统匹配的开发者镜像。设备准备和配对需用户自行确认。扩展不会安装、卸载、重签应用或更改手机设置。
5. 点击「选择 USB 设备」和应用行，选择实际安装的 Bundle ID。按 F9 设置断点，点击「启动或接管应用」。如果应用已运行，会接管现有进程。要捕获启动阶段，先在设备上结束旧进程。「仅附加」不会启动未运行的应用。停止调试会请求 LLDB 分离，保留应用。
6. 使用 F10 单步跳过、F11 进入、Shift+F11 跳出、F5 继续。按需添加函数断点或条件断点。在调试控制台输入 C++ 表达式，注意表达式求值可能执行目标进程中的代码。优化构建可能合并源码行或移除变量。

## 项目识别

扩展安装在 VS Code 中，不需要复制到 UE 工程或修改引擎。支持用 Windows、Mac 或 CI 构建的真机主程序，调试时在本地提供与已安装版本匹配的二进制和符号即可。

- 在当前工作区文件夹递归查找 `.uproject`，跳过 build、out、Binaries、Saved、Intermediate、DerivedDataCache、node_modules 和版本库元数据。如果项目位于这些目录中，可直接打开项目文件夹或手动选择文件。多根工作区以当前编辑器所在的文件夹为准。项目清单有变化时可以点击刷新。
- 默认检查项目的 `Binaries/IOS/*.target`，优先使用匹配平台、配置和架构的 Game 构建记录中指定的 `Launch`。没有记录时尝试项目同名的 Development 主程序，其他配置使用 `项目名-IOS-配置名`。也检查 `Binaries/IOS/Payload/项目名.app/`。构建目录不同或目标不唯一时直接指定 `program`。
- 从项目的 `Platforms/IOS/Config/IOSEngine.ini`、`Config/IOS/IOSEngine.ini` 和 `Config/DefaultEngine.ini` 推断 Bundle ID，支持 `[PROJECT_NAME]` 占位符。应用经过重签名或由自定义脚本生成配置时，选择手机上的实际应用。
- 只有预编译产物时，可省略 `project`，显式配置 `program` 和 `bundleId`。如调试机和构建机路径不同，使用 `sourceMap`。重新选择工程时请同步检查显式配置的程序和符号路径。

## Windows 环境

使用 VS Code 1.90+、[XCodeCross](https://github.com/wellingfeng/XCodeCross) 的 Python USB 服务和符号解析器（测试基线 `d64ceff`），以及带 Python 绑定和 remote-ios 的 Windows Android NDK（测试版本 r29）。扩展不包含 Apple SDK、LLDB 或第三方运行时。需要信任本机选用的 XCodeCross 和工具链目录。

在 VS Code 用户设置中搜索 `@ext:rpg3d.ios-native-debug`。

| 设置 | 用途 |
|---|---|
| `iosNative.xcrossRoot` | 依次检查用户设置、`XCROSS_ROOT`、源码所在的 XCodeCross 工作树、`%LOCALAPPDATA%/iOSNativeDebug/xcross-root.txt`、工作区及其上方三层的 XCodeCross 目录。显式设置无效时会报错 |
| `iosNative.ndkRoot` | NDK 版本目录。默认检测本地 Android SDK。使用该 NDK 的 python3/python.exe 和 liblldb.dll |
| `iosNative.python` | 独立的设备桥 Python 3.11+。默认查找下方虚拟环境和 XCodeCross 的 tools/xcross-deploy/.venv |
| `iosNative.program`、`iosNative.dsym` | 覆盖本地主程序和 dSYM，可用 `${workspaceFolder}` |
| `iosNative.sourceMap` | 编译时源目录到本机目录的映射。Windows 本地构建一般不需要 |
| `iosNative.frameworks`、`iosNative.deviceSupport` | 本地 Frameworks 与系统符号目录，可选 |

其他电脑可按需准备独立的设备桥环境。离线符号验证只用 NDK Python 和 XCodeCross。

```powershell
$venv = Join-Path $env:LOCALAPPDATA 'iOSNativeDebug/venv'
python -m venv $venv
& "$venv/Scripts/python.exe" -m pip install pymobiledevice3==11.84.0
```

USB 需要 Apple 移动设备服务与驱动。若显示 `usbmuxd 127.0.0.1:27015` 连接失败，先确认 Windows 能识别 USB 设备。若已识别但调试服务连接失败，在 XCodeCross 中按其 `docs/windows-ios-debug.md` 检查开发者镜像、配对及开发者模式。扩展只在本机回环地址建立临时 TCP 转发。

## F5 配置示例

侧栏可直接启动，无需修改工作区文件。需要固定配置时，将下面的对象加入 `.vscode/launch.json` 的 `configurations` 数组。设置 `request` 为 `attach` 可只连接已运行的进程。多个设备时请用侧栏选择或指定 `udid`。避免把设备标识和本机路径提交到版本库。

```json
{
    "type": "ios-native",
    "request": "launch",
    "name": "Unreal iOS",
    "engine": "unreal",
    "configuration": "Development",
    "stopOnEntry": false,
    "launchArgs": [],
    "sourceMap": {}
}
```

该示例没有写入项目名、目录或 Bundle ID。多项目工作区可为每个配置指定不同的 `project`，例如 `"${workspaceFolder}/Games/MyGame/MyGame.uproject"`。

`stopOnEntry` 表示 LLDB 附加成功后先暂停，不保证停在 main。显式调试配置优先于侧栏选择，侧栏选择优先于设置和项目推断。使用命令「恢复项目默认值」清除本工作区选择。脚本只根据项目选择当前主程序，未在调试时调用 UBT。

## 维护

- `unreal.js` 负责项目、产物、Bundle ID 和源码路径。新增引擎可在 `extension.js` 的 profiles 中注册解析器，再扩展配置与符号加载方式。
- `adapter/bridge.py` 负责设备与进程生命周期，直接调用本仓库 `tools/xcross-deploy/xcross_device`。其中 `lldb_bridge._debug_pid` 和 `native_lldb._quote` 属于上游私有接口。合并上游后先运行 `npm test` 检查调用约定，优先在此目录适配。
- `adapter/engine.py` 和 `adapter/dap.py` 使用 LLDB SB API。离线检查与调试共用 Mach-O 和 dSYM 校验逻辑。
- `npm test` 测试工作树选择、项目解析、上游接口和模拟设备桥。另有 `test/dap_protocol.py`、`test/live_lldb.py` 和 `test/vscode.js`，分别验证协议、Windows 本地原生测试进程及 VS Code 扩展宿主。宿主测试需将 `IOS_TEST_SOURCE` 与 `IOS_TEST_LINE` 指向已编译项目的可执行源码行。上述测试不能代替 iPhone 真机断点验证。
