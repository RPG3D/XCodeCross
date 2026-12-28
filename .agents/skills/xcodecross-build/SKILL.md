---
name: xcodecross-build
version: 1.0.0
description: >-
  Compile any Xcode project (.xcodeproj / .xcworkspace / .xcconfig) or standalone
  C/C++/Objective-C/Objective-C++ sources on Windows for iOS, iOS Simulator, and
  macOS (thin or Universal arm64+x86_64) using XCodeCross AST BuildPlan IR, Ninja,
  and native xcross-lipo. Use when the user asks to compile or build an Xcode
  project, inspect a BuildPlan, create a Universal Mach-O/static archive, or fix
  Apple cross-compilation errors on Windows.
---

# XCodeCross 编译构建指南 (`xcodecross-build`)

若目标是 Windows 本机调试 iPhone，先核对项目、引擎、包体、二进制与 dSYM 的独立来源。已有匹配产物可跳过编译。首次编译使用 `scripts/build-driver.ps1`，再按[原生或 UE 示例](../../../docs/windows-ios-debug.md)运行 `debug build` 和 `debug symbols`。确认 UBT 已支持本机 iOS 工具链，不要自动修改用户引擎。

> **统一入口**：`D:\XCodeCross\bin\xcross.cmd build` 与 `D:\XCodeCross\bin\xcross.cmd lipo`。
> 支持 OpenStep AST 解析标准 `PBXNativeTarget`、多目标拓扑依赖、Xcode 16+ `PBXFileSystemSynchronizedRootGroup`、多级 `.xcconfig` 继承与条件设置、`.xcframework` 自动切片、增量并行的 `build.ninja`。

---

## 1. 推荐标准流程：先 Plan 预检，再 Build

### Step 1：零编译导出 `BuildPlan IR`（快速检查目标/架构/SDK/源文件是否解析完整）
```powershell
D:\XCodeCross\bin\xcross.cmd build `
  -p <path\to\MyApp.xcodeproj> `
  -c Release --plan-only --plan-out <tmp\plan.json> --json
```
检查返回 JSON 中的 `targets`、`archs`、`platform`、`compile_units`、`xcframeworks`、`bundle_id` 是否符合预期；若工程有多个 Target 或 Scheme，补充 `-s <Scheme>` 或 `-t <Target>`。

### Step 2：按目标平台执行编译

- **macOS Universal (`arm64 + x86_64`) `.app` + UDZO `.dmg`**：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd build `
    -p <MyApp.xcodeproj> -c Release --sdk macosx `
    --arch arm64 --arch x86_64 --dmg `
    --build-dir <tmp\build> --out-dir <tmp\dist> --json
  ```
- **iOS 真机 `.ipa`**（无证书调试验证可用 `--adhoc`；真机安装传入 `--p12-file` + `--p12-password-file` + `--mobileprovision`）：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd build `
    -p <MyApp.xcodeproj> -c Release --sdk iphoneos `
    --build-dir <tmp\build> --out-dir <tmp\dist> --json
  ```
- **iOS 模拟器 `.ipa`**（Apple Silicon Mac 模拟器默认为 `arm64`）：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd build `
    -p <MyApp.xcodeproj> -c Release --sdk iphonesimulator `
    --build-dir <tmp\build> --out-dir <tmp\dist> --json
  ```
- **仅编译链接二进制（不打包）**：加 `--no-pack`，产物路径在返回的 `targets.<Target>.binary`。
- **覆盖 Xcode Build Settings**：可重复传 `--override KEY=VALUE`（如 `--override PRODUCT_BUNDLE_IDENTIFIER=com.demo.app --override IPHONEOS_DEPLOYMENT_TARGET=16.0`）。

---

## 2. 直接编译独立 C/C++/ObjC++ 源码与 `xcross-lipo`

无需 `.xcodeproj` 时，直接调用原生驱动（自动绑定当前激活 Profile 的 SDK 与 `darwin-rt`）：

```powershell
# 编译并链接 macOS Universal 二进制（驱动自动分片编译后调内置 lipo 合并）
D:\XCodeCross\bin\xcross-cxx.exe -target-os macos -arch arm64 -arch x86_64 `
  -ObjC++ -fobjc-arc -O2 main.mm -framework Foundation -framework Metal -o out_universal

# 编译 iOS 真机 / 模拟器（通过环境变量或 -isysroot 指定平台）
# 平台选择：-miphoneos-version-min=15.0 | -miphonesimulator-version-min=15.0 | -mmacosx-version-min=13.0
```

**合并/检查/拆分 Fat Mach-O 与 Fat 静态库 `.a`**：
```powershell
D:\XCodeCross\bin\xcross.cmd lipo -create lib_arm64.a lib_x86_64.a -output lib_universal.a --json
D:\XCodeCross\bin\xcross.cmd lipo -info out_universal --json
D:\XCodeCross\bin\xcross.cmd lipo -archs out_universal --json
D:\XCodeCross\bin\xcross.cmd lipo -thin arm64 out_universal -output out_arm64 --json
```

---

## 3. 验收与常见编译排错

1. **产物验收**：确认 JSON `"ok": true`，并用 `xcross.cmd lipo -info <binary> --json` 核实切片架构与预期一致。
2. **Apple Clang 新私有 Flag 报错**（如 `unknown argument: '-f...'`）：
   - 不要改 Rust 源码！运行 `xcross.cmd xcode rules --add-strip <flag>`（或 `--add-strip-with-arg` / `--add-strip-prefix`）写入 `D:\XCodeCross\rules\apple-flags.json` 后立即重试。
3. **直接调 LLVM clang 链接注意事项**：若绕过 `xcross-cxx.exe` 直接调 `toolchain\llvm\bin\clang++`，须将 `D:\XCodeCross\toolchain\llvm\bin` 置于 `PATH` 最前、加 `-fuse-ld=lld`、且 `.o` 排在 `.a` 前；优先直接使用 `bin\xcross-cc.exe` / `bin\xcross-cxx.exe`。
4. **不支持的私有黑盒边界**：不自研 `actool`/`ibtool`/Metal 编译器；复杂 `.car`/`.storyboardc`/`.metallib` 需预先提供或通过 `--resource` 打包，第三方 Swift/OC 依赖以 `.xcframework` 形态接入。
