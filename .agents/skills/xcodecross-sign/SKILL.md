---
name: xcodecross-sign
version: 1.0.0
description: >-
  Sign, re-sign, inspect, verify, and notarize Apple artifacts (.app, .ipa, .dmg,
  .framework, .dylib, Mach-O binaries) natively on Windows using rcodesign.
  Supports inside-out nested bundle signing, .mobileprovision wildcard entitlements
  expansion, macOS Hardened Runtime + RFC3161 timestamps, IPA one-shot resigning,
  and Apple Notary API submission + stapling. Use when the user asks to sign,
  resign an IPA, inspect certificates/provisioning profiles, verify codesign, or
  notarize macOS apps/DMGs on Windows.
---

# XCodeCross 签名、重签与公证指南 (`xcodecross-sign`)

Windows 个人开发调试可用 `debug sideloadly` 交给用户在桌面工具内登录，或使用已有 P12 和开发描述文件。`waiting_for_user` 只表示已交给桌面程序。按[签装与续签指南](../../../docs/windows-ios-debug.md#3-签装和续签)回读 `debug status`，区分安装、信任、主程序权限与描述文件权限。不要收集或记录密码、验证码。

> **统一入口**：`D:\XCodeCross\bin\xcross.cmd sign <bundle|resign-ipa|verify|notarize|inspect>`。
> 底层封装 `rcodesign 0.29.0`（位于 `toolchain/rcodesign/.../rcodesign.exe`），已内置**由内向外嵌套签名顺序**与 **Windows Entitlements 路径避坑**。

---

## 1. 先检查证书/描述文件与目标状态 (`sign inspect`)

签名前务必先核对 `.mobileprovision` 的过期时间、Team ID、Bundle ID 前缀以及是否包含目标真机 UDID：

```powershell
D:\XCodeCross\bin\xcross.cmd sign inspect --target <dev.mobileprovision> --json
D:\XCodeCross\bin\xcross.cmd sign inspect --target <MyApp.app> --json
```

---

## 2. 独立签名 `.app` / `.dmg` / `.dylib` / `.framework` (`sign bundle`)

对 `.app` 自动识别 macOS/iOS 结构，严格按 `*.dylib` → `Frameworks/*.framework` → `PlugIns/*.appex` → 主 `.app` 顺序由内向外嵌套签名。

- **Ad-hoc 签名（本地 Mac / 模拟器 / Diff 测试）**：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd sign bundle `
    --target <dist\MyApp.app> --adhoc --hardened-runtime `
    --entitlements <app.entitlements> --json
  ```
- **正式 Apple 证书签名（iOS 真机 / macOS Developer ID 分发）**：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd sign bundle `
    --target <dist\MyApp.app> `
    --p12-file <developer_id.p12> --p12-password-file <pwd.txt> `
    --wwdr-cert <AppleWWDRCAG3.pem> `
    --mobileprovision <dist.mobileprovision> `
    --entitlements <extra.entitlements> `
    --hardened-runtime --for-notarization `
    --timestamp-url http://timestamp.apple.com/ts01 --json
  ```
- **签外层 `.dmg`**：同样使用 `sign bundle --target <MyApp.dmg>`（`.dmg` 自动跳过 `--hardened-runtime` 与 entitlements）。

---

## 3. 一键重签现有 `.ipa` (`sign resign-ipa`)

自动完成：解压 `.ipa` → （可选）改写 `CFBundleIdentifier` → 嵌入新 `.mobileprovision` → 自动展开通配符 `TEAMID.*` 生成 Entitlements → 由内向外重签所有嵌套库与主 `.app` → 流式重打 POSIX 合规 `.ipa`。

```powershell
D:\XCodeCross\bin\xcross.cmd sign resign-ipa `
  --ipa <orig.ipa> --out <resigned.ipa> `
  --bundle-id com.company.newid `
  --p12-file <dev.p12> --p12-password-file <pwd.txt> `
  --mobileprovision <new.mobileprovision> --json
```

---

## 4. Apple Notary 公证与装订 (`sign notarize`)

纯 Windows 直连 Apple Notary REST API（无需 Mac），提交已签名的 Developer ID `.dmg`/`.zip`/`.app` 并等待公证完成自动装订票据（`--staple`）：

```powershell
D:\XCodeCross\bin\xcross.cmd sign notarize `
  --artifact <dist\MyApp.dmg> `
  --api-key-path <app_store_connect_api_key.json> --json
```

---

## 5. 签名校验 (`sign verify`)

```powershell
# 1) Windows 本地静态预检（检查 .ipa 签名、描述文件、目标设备 UDID 匹配）
D:\XCodeCross\bin\xcross.cmd sign verify --target <MyApp.ipa> --target-udid <UDID> --json

# 2) 联机远端 Mac 跑权威 Apple codesign --verify --deep --strict + hdiutil verify + plutil -lint
D:\XCodeCross\bin\xcross.cmd sign verify --target <MyApp.dmg> --mac-host macmini --json
```

---

## 6. 关键避坑护栏（Guardrails）

1. **Windows `rcodesign` 盘符冒号暗坑**：`rcodesign --entitlements-xml-file` 按首个 `:` 解析 `<scope>:<path>`，直接传 `D:\foo.entitlements` 会把盘符 `D` 误判成子路径导致 Entitlements 静默丢失！**务必使用 `xcross sign` / `xcross pack`**（内部自动切换 `cwd` 并传无冒号相对文件名）；禁止裸调 `rcodesign` 传 Windows 绝对路径。
2. **Hardened Runtime + Ad-hoc 加载第三方 `.dylib`**：开启 `--hardened-runtime` 且使用 `--adhoc` 签名时，macOS Library Validation 会拦截非平台动态库；若需测试 `@rpath/*.dylib`，必须在 Entitlements 中加入 `<key>com.apple.security.cs.disable-library-validation</key><true/>`（正式 Developer ID 同 Team ID 签发时无需开启）。
3. **密码安全**：优先传 `--p12-password-file <文件>`，不要在命令行历史或日志中明文暴露 `--p12-password`。
4. **先签内后签外**：若手动修改了 `.app` 内任何文件或 `Info.plist`，必须重新对整个 `.app` 跑 `sign bundle`（以及外层 `.dmg`），否则 `codesign --verify --strict` 必败。
