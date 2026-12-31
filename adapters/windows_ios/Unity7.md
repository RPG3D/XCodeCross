# Unity 7 · 用 Windows IL2CPP 转换 iOS 程序集

验证目标是从 Windows 使用 Unity 7 自带的 `il2cpp.exe` 生成 C/C++，并用同版本的头文件交叉编译为 iOS 真机对象。当前脚本不启动 Unity Editor，不构建完整的 UnityFramework，也不生成 IPA。先准备[共用环境](../../docs/windows-ios-adapters.md)。

## 输入与验证命令

将 `UNITY_EDITOR_DIR` 指向 Windows Unity 7 的 `Editor` 目录，`IOS_STRIPPED` 指向 iOS UnityLinker 已裁剪的游戏程序集目录。输出目录必须不存在。使用本地 Windows IL2CPP，无需启动 Intel 版 macOS 编辑器。

```powershell
python -B adapters/windows_ios/unity7.py `
  --editor "$env:UNITY_EDITOR_DIR" --stripped "$env:IOS_STRIPPED" `
  --profile xcode-26.5 --output out/unity7-probe
```

默认抽测 `Assembly-CSharp*.cpp` 和两份注册文件。可重复指定 `--source` 选择其他程序集，如 `--source "Assembly-CSharp__*.cpp" --source "MyGame.Core*.cpp"`。通配符相对 `Cpp7` 顶层匹配，零命中会报错。输出中 `Data7/Metadata/global-metadata.dat` 与 `Cpp7` 必须来自同一次转换。检查 `Objects` 下的对象为 ARM64、platform ios。

## 可选的 macOS ARM64 UnityLinker 实验

如果只有未裁剪的 Player DLL 和解出的 macOS 版 `iOSSupport` 目录，下面的入口复现此前的混合版本实验。必须先编译项目 C# 与相应版本的输入、UI、渲染包，准备好 iOS BCL、UnityEngine 模块、插件 DLL 及自己的 link.xml。不能把已裁剪的 Android DLL 当作输入。

```powershell
python -B adapters/windows_ios/unity7.py `
  --editor "$env:UNITY_EDITOR_DIR" --managed "$env:IOS_MANAGED" `
  --ios-support "$env:UNITY_IOS_SUPPORT" --link-xml "$env:UNITY_LINK_XML" `
  --profile xcode-26.5 --output out/unity7-linker-probe
```

`--main` 默认 `Assembly-CSharp.dll`。脚本把 `il2cpp/build/deploy_arm64` 下的工具托管依赖复制到输出目录，并配置 Windows .NET 10 启动 `UnityLinker.dll`。设备 BCL 和引擎 API 仍来自输入 DLL，不能用 Windows 的框架程序集替代它们。此方案只适用于包内确有托管 UnityLinker 入口的版本。

本次实际使用的**裁剪器与输入是 6000.7.0b11 的 iOS 环境**，Windows 转换器和 C++ 头文件来自 **7000.0.0b2**。得到 114 个裁剪程序集、版本 113 的元数据，按原样选取 7 个 Assembly-CSharp 分片、2 个注册文件和 3 个项目分片，12 个对象均通过。Clang 对部分自动生成代码给出 `-Wmissing-declarations` 警告。还没有验证纯 Unity 7 iOS Support 的完整流程。

## 不要混用版本

- 6.7 的 macOS iOS 模块里，`deploy_x86_64` 带托管的 `il2cpp.dll`。`deploy_arm64` 有可复用的 `UnityLinker.dll`，但 IL2CPP 转换器本身是 macOS 原生程序。本分支的 7.0 探针直接使用 Windows 版转换器。
- 6.7 的元数据版本是 111，7.0 示例是 113。把 7.0 生成的 C++ 配到 6.7 头文件，曾遇到 `Il2CppVolatileStore` 和 `il2cpp_codegen_add_offset` 缺失。不要用空实现补齐，也不要修改元数据版本号。
- 之前的 6.7 完整原生链接还需要 Trampoline、UnityRuntime 真机静态库、baselib、libil2cpp、内部调用与模块注册、原生插件及系统 P/Invoke 支持。7.0 应使用与转换器一致的版本重新核对全部输入。还需构建场景、着色器、Player 资源和签名后才能验证启动。
