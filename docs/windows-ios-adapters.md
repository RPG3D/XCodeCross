# Windows 上的 iOS 引擎适配与 VS Code 调试

本分支的源码按下面四个入口组织。所有命令从 XCodeCross 根目录运行，使用 PowerShell 7、Python 3.11+。脚本读取本地依赖，不含引擎、游戏、SDK、证书和签名材料。

| 入口 | 验证范围 | 边界 |
|---|---|---|
| [VS Code iOS Native Debug](../extensions/ios-native-debug/README.md) | Unreal 项目和构建收据识别、LLDB 符号解析、DAP、桌面测试进程断点和单步 | 本次没有 iPhone USB 端到端测试，不含 C# 托管断点 |
| [UE 5.9](../adapters/windows_ios/UE59.md) | Launcher CL 61469031 独立 UBT，Development Game arm64，支持 UnrealSharp Mono 构建布局 | 不改安装版。Cook、Stage 和设备签名单独验证 |
| [Unity 7](../adapters/windows_ios/Unity7.md) | Windows IL2CPP 转换、元数据和 iOS 对象编译抽测 | 尚未用匹配的 7.0 iOS 真机库链接完整 Player |
| [Godot 4.9](../adapters/windows_ios/Godot49.md) | .NET 10 NativeAOT 游戏动态库、预编译模板链接 | Swift 兼容库占位测试不能用于交付。未生成 PCK |

## 共用工具

1. **仅调试已有包**时不需要 Xcode SDK、Apple 编译器或 Rust。先按扩展 README 构建 VSIX，再查看[设备与签名准备](windows-ios-debug.md)。
2. **编译 iOS** 时先按仓库的 SDK 导入流程准备自己的 iPhoneOS profile。测试使用 Xcode 26.5，`profiles/xcode-26.5/profile.json` 指向真机 SDK 和 `darwin-rt/libclang_rt.ios.a`。修改脚本参数可选择其他本地配置。不要将私有素材放进 Git。
3. Windows 上验证的编译器是 NDK r29 clang 21。UE 和 Godot 链接时用到 `bin/xcross-*.exe` 和 Mach-O LLD。默认检查 LLVM 目录及 Rust stable 的 `gcc-ld/ld64.lld.exe`。其他布局可设置环境变量，路径只对这次 PowerShell 生效。

```powershell
$env:XCROSS_LLVM_BIN = Join-Path $env:LOCALAPPDATA 'Android/Sdk/ndk/29.0.14206865/toolchains/llvm/prebuilt/windows-x86_64/bin'
$env:XCROSS_LD64 = Join-Path $HOME '.rustup/toolchains/stable-x86_64-pc-windows-msvc/lib/rustlib/x86_64-pc-windows-msvc/bin/gcc-ld/ld64.lld.exe'
python -B tools/sdk-extractor/xcross_sdk_extract.py verify --sdk profiles/xcode-26.5/iPhoneOS.sdk --rt-dir profiles/xcode-26.5/darwin-rt
# 本机没有驱动时才构建
pwsh -NoProfile -File scripts/build-driver.ps1
```

## 合并上游后如何复验

- 本分支新增文件位于 `extensions/ios-native-debug` 和 `adapters/windows_ios`。使用单独的脚本及 VS Code 命令，不替换上游 `bin/xcross.cmd`、`tools/xcross-deploy`、`adapters/ue5` 和 `ue5-patch` 的入口。
- 先跑 `python -B -m unittest discover -s tests` 和 `python -B adapters/windows_ios/test_adapters.py`。再到 `extensions/ios-native-debug` 跑 `npm test`。如果 Python 接口发生变化，检查 `test/test_xcross.py` 和扩展的 `adapter` 目录。
- 重新生成 UE 工具时，`ue59_patch.py` 会检查插入点，匹配失败就停止。只调整本分支的适配代码，不要将生成的 UBT 文件反向复制到引擎或上游目录。
- 输出保存在忽略的 `out/` 目录。验证时区分 iOS 真机与模拟器，单独记录引擎版本、SDK、Mach-O 平台与 UUID、符号、资源、签名、实际运行结果。编译为 arm64 不能独自证明可在真机启动。
