---
name: xcodecross-pack
version: 1.0.0
description: >-
  Package compiled Apple Mach-O binaries or .app bundles natively on Windows into
  iOS .app/.ipa, macOS Universal .app, native .icns app icons, and compressed HFS+
  UDIF UDZO .dmg disk images with .xcframework/.dylib embedding and dynamic Xcode
  Profile DT* plist metadata. Use when the user asks to package an .ipa, build a
  .dmg, generate an .icns icon, embed frameworks/resources, or assemble an .app
  bundle on Windows.
---

# XCodeCross 打包封装指南 (`xcodecross-pack`)

已有 IPA 需要替换调试主程序时优先使用 `debug stage`，保留原包。只想取得 LLDB 输入时使用 `debug extract`。参见[已有包工作流](../../../docs/windows-ios-debug.md#已有-ipa-或-ci-产物)，不要把 `stage` 产物当作已签安装包。

> **统一入口**：`D:\XCodeCross\bin\xcross.cmd pack <app|dmg|icns|ipa>`。
> 所有 `DTXcode` / `DTXcodeBuild` / `DTSDKName` / `DTSDKBuild` / `DTPlatformVersion` 均自动从当前激活的 `profiles/xcode-<ver>/profile.json` 注入，零硬编码。

---

## 1. 打包已编译 Mach-O 为 `.app` + `.ipa` / `.dmg` (`pack app`)

`pack app` 会自动解析薄/Universal Mach-O 的 `LC_BUILD_VERSION` 识别平台（`iphoneos` / `iphonesimulator` / `macosx`），也可显式 `--platform`。

### 场景 A：打包 macOS `.app` + 自动生成 `.icns` + 压缩 UDZO `.dmg`
```powershell
D:\XCodeCross\bin\xcross.cmd pack app `
  --binary <path\MyApp_universal> `
  --app-name MyApp `
  --bundle-id com.example.myapp `
  --out-dir <dist> `
  --platform macosx --min-macos 13.0 `
  --icon <icon.png> `
  --hardened-runtime --dmg --adhoc --json
```
- 传 `--p12-file` + `--p12-password-file` 时自动切正式证书签名；加 `--notarize --api-key-path <key.json>` 可一并公证并装订票据。
- 若省略 `--icon`，会自动合成默认矢量风格 `AppIcon.icns`（传 `--no-default-icon` 关闭）。

### 场景 B：打包 iOS 真机 / 模拟器 `.app` + 流式 `.ipa`
```powershell
D:\XCodeCross\bin\xcross.cmd pack app `
  --binary <path\MyGame> `
  --app-name MyGame `
  --bundle-id com.example.mygame `
  --out-dir <dist> `
  --ipa-out <dist\MyGame.ipa> `
  --platform iphoneos --min-ios 15.0 `
  --template-dir D:\XCodeCross\templates\ios-minimal `
  --xcframework <ThirdParty.xcframework> `
  --framework <libPlugin.dylib> `
  --resource <AssetsDir> `
  --p12-file <dev.p12> --p12-password-file <pwd.txt> --mobileprovision <dev.mobileprovision> --json
```
- **流式 `.ipa` 特性**：针对大体积游戏（多 GB `.pak`/`.ucas`/`.metallib`）自动采用 `ZIP_STORED` 零重压缩写入，且精确写入 Unix `0755`/`0644` 权限位与 `/` 路径分隔符。
- **动态库切片**：`.xcframework` 中的静态 `.a` 仅用于链接，不会被错误塞进 `Frameworks/`；动态 `.framework`/`.dylib` 自动按目标平台（`iphoneos`/`iphonesimulator`/`macosx`）提取对应切片并嵌入。

---

## 2. 独立工具：纯原生 Windows `.dmg` / `.icns` / `.ipa`

### 从已有 `.app` 或 Staging 目录生成压缩 UDZO `.dmg`（可选顺便签名）
```powershell
D:\XCodeCross\bin\xcross.cmd pack dmg `
  --src-dir <dist\MyApp.app> `
  --out <dist\MyApp.dmg> `
  --volname MyApp `
  --sign --adhoc --json
```
- `--src-dir` 可直接传单个 `.app` 目录（自动创建临时 staging 目录并附加 `Applications -> /Applications` 拖拽软链），也可传准备好的 staging 目录。
- 生成符合 Apple `hdiutil verify` CRC32 规范的 APM + HFS+ + UDZO 镜像，无需 macOS。

### 纯 Windows 生成 macOS `.icns` 图标
```powershell
# 从 PNG 转换（支持标准多分辨率 icns 块）
D:\XCodeCross\bin\xcross.cmd pack icns --png <logo.png> --out <AppIcon.icns> --json
# 或无 PNG 时生成简洁字母占位图标
D:\XCodeCross\bin\xcross.cmd pack icns --label MA --out <AppIcon.icns> --json
```

### 将修改/重签后的 iOS `.app` 重新流式打包为 `.ipa`
```powershell
D:\XCodeCross\bin\xcross.cmd pack ipa --app <Payload\MyApp.app> --out <MyApp.ipa> --json
```

---

## 3. 打包验收与注意事项

1. **命名规则**：`pack app` 产出目录中，主 Mach-O 可执行文件名与 `Info.plist` 中的 `CFBundleExecutable` 恒等于 `--app-name`；无 `--out` 参数，使用 `--out-dir` + `--ipa-out`/`--dmg-out`。
2. **根路径动态库（如 Unity iOS `libiPhone-lib.dylib`）**：直接拷贝到 `.app` 根目录即可，嵌套签名器会自动在签主 `.app` 前先签 `.app/*.dylib`。
3. **验证产物完整性**：打包完成后建议紧接执行 `xcross.cmd sign verify --target <out.ipa|out.dmg> [--mac-host macmini] --json`。
