---
name: xcodecross-update
version: 1.0.0
description: >-
  Update, switch, rollback, and validate versioned Xcode SDK profiles in
  XCodeCross without modifying core source code. Runs the 4-step Xcode upgrade
  SOP (pull-mac or extract-xip -> doctor/verify -> 5-sample Canary + real Xcode
  Ground-Truth diff -> use-profile switch) and manages externalized Apple flag
  rules (rules/apple-flags.json). Use when Apple releases a new Xcode version or
  when the user asks to update Xcode SDKs, switch/rollback Xcode profiles, run
  canary regression tests, or update Apple compiler flag rules.
---

# XCodeCross 更新 Xcode 与回归门禁 SOP (`xcodecross-update`)

> **架构铁律**：Xcode 升级 = **新增独立版本化数据包 `profiles/xcode-<新版本>/` + 跑 5 样本金丝雀自动门禁 + 零改码秒切**。新旧 Profile 永远并存，随时可一秒回滚。

---

## 1. 查看现有 Profile 状态

```powershell
D:\XCodeCross\bin\xcross.cmd xcode list --json
```

---

## 2. 新版 Xcode 4 步零改码升级 SOP

### Step 1：提取新版本 Xcode 到独立 Profile（二选一）
- **方式 A（有 SSH Mac 主机，推荐）**：自动拉取 `iPhoneOS.sdk`、`iPhoneSimulator.sdk`、`MacOSX.sdk`、`darwin-rt/libclang_rt.*.a` 与权威 `Xcode.app` 元数据（`DTXcode`/`DTXcodeBuild`/`DTSDKBuild`）：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd xcode pull `
    --host macmini --xcode-path /Applications/Xcode.app `
    --platforms ios,macos,iossim --json
  ```
- **方式 B（纯离线 Windows，直接吃 Apple 官方 `Xcode.xip`）**：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd xcode extract-xip `
    --xip <E:\Downloads\Xcode_27.0.xip> `
    --profile-name xcode-27.0 --platforms ios,macos,iossim --json
  ```
> 注意：先不要传 `--activate`，等 Step 2~3 全绿后再切换默认版本！

### Step 2：验证新 Profile 的 SDK / TBD / `darwin-rt` 完整性
```powershell
D:\XCodeCross\bin\xcross.cmd xcode verify --profile xcode-<新版本> --json
```
核对 `"ok": true`、三端 `sdk_checks` 均绿，且驱动日志中 `rt_profile=true rt_llvm_legacy=false`。

### Step 3：运行 5 样本金丝雀自动门禁（含真 Xcode Ground-Truth Diff）
覆盖：1) iOS 真机+模拟器 `.ipa`；2) macOS Universal `.app`+Hardened Runtime+`.dmg`；3) `.xcframework`+`@rpath .dylib`+Entitlements；4) Xcode 16 Sync Folder+`.xcconfig`；5) 与 Mac 真 Xcode 比对 `file`/`vtool`/`otool -L`/`codesign`/`plutil`。

```powershell
D:\XCodeCross\bin\xcross.cmd xcode canary --profile xcode-<新版本> --host macmini --json
```
（若当前无 Mac 连通，可加 `--skip-mac` 先跑本地编译打包检查，但正式切默认前必须补跑真 Mac 门禁。）

### Step 4：分级处置与切换 / 回滚
- **情况 A（5 样本全绿）**：直接切换默认 Profile（**0 行代码修改**）：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd xcode use --name xcode-<新版本> --json
  ```
- **情况 B（出现 Apple Clang/ld64 新私有 Flag 报错）**：只更新外置规则表，不改 Rust 源码：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd xcode rules --add-strip <新Flag> --json
  # 支持 --add-strip / --add-strip-with-arg / --add-strip-prefix，以及 --show 查看全表
  ```
  改完立刻重跑 Step 3 门禁。
- **情况 C（出现新 TBD 版本 / Mach-O Load Command / C++26 语法 / 新 CodeDirectory 格式）**：
  - 整体替换便携版上游 `D:\XCodeCross\toolchain\llvm\`（LLVM Release）或 `D:\XCodeCross\toolchain\rcodesign\`，绝不自研替代，也绝不向 LLVM 目录拷入 `darwin-rt`。
- **一键回滚到旧版 Xcode Profile**：
  ```powershell
  D:\XCodeCross\bin\xcross.cmd xcode use --name xcode-26.6 --json
  ```

---

## 3. 禁止事项（Guardrails）

1. **禁止覆盖旧 `profiles/xcode-<旧版本>/`**：每次升级必须落独立目录，保留秒级回滚能力。
2. **禁止在代码里硬编码 `DTXcode`/`SDK` 版本号**：元数据只存在于 `profiles/xcode-<ver>/profile.json`。
3. **禁止给 `pull-mac`/`extract-xip` 加 `--sync-llvm-rt`**（仅历史遗留兼容参数，会破坏纯净上游 LLVM）。
