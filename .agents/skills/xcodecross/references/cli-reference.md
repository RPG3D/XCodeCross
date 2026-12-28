# XCodeCross Unified CLI Reference (`D:\XCodeCross\bin\xcross.cmd`)

批处理使用 `--json`，检查进程退出码和 `ok`。设备与调试命令返回 `exit_code` 和 `data` 或 `error`，交互式 `debug attach` 直接接管终端。

## Windows iPhone 调试

```powershell
xcross.cmd device [--udid <id>] [--json] <doctor|devices|prepare|verify-ipa|ps|...>
xcross.cmd debug <plan|fetch|build|symbols|extract|stage|sideloadly|install|status|resources|offline|check|smoke> [--config <file>] [--json]
xcross.cmd debug attach --config <file> [--break <file:line|symbol>]
```

`debug --help` 列出可覆盖字段。[配置、签装和断点验证](../../../../docs/windows-ios-debug.md)包括独立的项目与引擎路径、已有包体和可选的资源同步。

## 1. 环境诊断
```powershell
xcross.cmd doctor [--profile <name>] [--check-usb] [--json]
```

## 2. 编译与 Universal 合并
```powershell
xcross.cmd build
  (-p <proj.xcodeproj> | -w <ws.xcworkspace>)
  [-s <Scheme>] [-t <Target>] [-c Debug|Release]
  [--sdk iphoneos|iphonesimulator|macosx]
  [--arch arm64] [--arch x86_64]
  [--profile <name>]
  [--build-dir <dir>] [--out-dir <dir>]
  [--ipa-out <file.ipa>] [--dmg-out <file.dmg>] [--dmg]
  [--bundle-id <com.example.app>] [--resource <path>]
  [--p12-file <cert.p12> --p12-password-file <pwd.txt> --mobileprovision <prof>]
  [--adhoc | --no-sign] [--hardened-runtime]
  [--notarize --api-key-path <key.json>]
  [--jobs 8] [--no-pack] [--plan-only] [--plan-out <plan.json>]
  [--override KEY=VALUE] [-v] [--json]

xcross.cmd lipo [-create <in1> <in2> -output <fat> | -info <bin> | -archs <bin> | -thin <arch> <fat> -output <thin>] [--json]
```

## 3. 打包封装
```powershell
xcross.cmd pack app --binary <macho> --app-name <Name> --bundle-id <id> --out-dir <dir>
  [--platform auto|iphoneos|iphonesimulator|macosx] [--profile <name>]
  [--version 1.0.0] [--build-number 1] [--min-ios 15.0] [--min-macos 13.0]
  [--ipa-out <file.ipa>] [--dmg | --dmg-out <file.dmg>] [--dmg-volname <Name>]
  [--icon <icon.png|.icns>] [--base-plist <Info.plist>] [--resource <path>]
  [--xcframework <path.xcframework>] [--framework <path.framework|.dylib>]
  [--p12-file ... --p12-password-file ... --mobileprovision ... --entitlements ...]
  [--adhoc | --no-sign] [--hardened-runtime] [--notarize --api-key-path <key.json>] [--json]

xcross.cmd pack dmg --src-dir <dir-or-.app> --out <out.dmg> [--volname <Name>] [--no-applications-link] [--compression 6] [--sign [--p12-file ... | --adhoc]] [--json]
xcross.cmd pack icns --out <AppIcon.icns> [--png <src.png>] [--label XC] [--json]
xcross.cmd pack ipa --app <MyApp.app> --out <MyApp.ipa> [--json]
```

## 4. 独立签名、重签、校验与公证
```powershell
xcross.cmd sign bundle --target <App.app|App.dmg|lib.dylib|bin> [--bundle-id <id>]
  [--p12-file <cert.p12> --p12-password-file <pwd.txt> --wwdr-cert <wwdr.pem>]
  [--mobileprovision <prof>] [--entitlements <ent.plist>]
  [--adhoc] [--hardened-runtime] [--for-notarization] [--timestamp-url <url>] [--json]

xcross.cmd sign resign-ipa --ipa <in.ipa> [--out <out.ipa>] [--bundle-id <new.id>]
  [--p12-file ... --p12-password-file ... --mobileprovision <prof> --entitlements <ent.plist> | --adhoc] [--json]

xcross.cmd sign verify --target <file.ipa|.app|.dmg> [--target-udid <udid>] [--mac-host macmini] [--allow-adhoc] [--json]
xcross.cmd sign notarize --artifact <App.dmg|App.zip> --api-key-path <api_key.json> [--json]
xcross.cmd sign inspect --target <file.mobileprovision|MachO|App.app|App.dmg> [--json]
```

## 5. 安装部署与验收
```powershell
xcross.cmd install ios-device --action <devices|doctor|prepare|install|redeploy|launch|uninstall|kill|screenshot|syslog|crash|verify-ipa>
  [--ipa <file.ipa>] [--bundle-id <id>] [--udid <udid>] [--out-dir <dir>] [--duration 8] [--clean] [--auto-setup] [--json]

xcross.cmd install ios-sim (--lane lane0|lane1|lane2|lane3 | --udid <udid>)
  [--ipa <file.ipa> | --remote-ipa <mac_path>] [--bundle-id <id>]
  [--host macmini] [--out-dir <unique_dir>] [--duration-sec 20] [--fail-on-black] [--leave-running] [--clean-install] [--no-gui] [--json]

xcross.cmd install mac --artifact <App.dmg|App.app> [--host macmini]
  [--install-to-apps] [--install-dir /Applications]
  [--launch --launch-arch native|arm64|x86_64|both --wait-sec 3]
  [--keep-mounted] [--open-finder] [--json]

xcross.cmd install vnc-snap [--out-prefix <path_prefix>] [--no-bring-to-front] [--json]
```

## 6. Xcode Profile 与规则管理
```powershell
xcross.cmd xcode list [--json]
xcross.cmd xcode pull [--host macmini] [--xcode-path /Applications/Xcode.app] [--profile-name <xcode-ver>] [--platforms ios,macos,iossim] [--activate] [--json]
xcross.cmd xcode extract-xip --xip <Xcode.xip> --profile-name <xcode-ver> [--platforms ios,macos,iossim] [--activate] [--json]
xcross.cmd xcode verify [--profile <name>] [--json]
xcross.cmd xcode canary [--profile <name>] [--host macmini] [--out-root <dir>] [--skip-mac] [--json]
xcross.cmd xcode use --name <xcode-ver> [--json]
xcross.cmd xcode rules [--show] [--add-strip <flag>] [--add-strip-with-arg <flag>] [--add-strip-prefix <prefix>] [--json]
```
