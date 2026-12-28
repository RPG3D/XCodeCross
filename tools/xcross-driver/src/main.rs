use std::collections::{BTreeMap, HashMap};
use std::env;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

// ============================================================================
// Minimal zero-dependency JSON parser (for profile.json & rules/apple-flags.json)
// ============================================================================

#[allow(dead_code)]
#[derive(Debug, Clone)]
enum JsonVal {
    Null,
    Bool(bool),
    Num(f64),
    Str(String),
    Arr(Vec<JsonVal>),
    Obj(BTreeMap<String, JsonVal>),
}

impl JsonVal {
    fn as_str(&self) -> Option<&str> {
        match self {
            JsonVal::Str(s) => Some(s.as_str()),
            _ => None,
        }
    }

    fn as_arr(&self) -> Option<&[JsonVal]> {
        match self {
            JsonVal::Arr(v) => Some(v.as_slice()),
            _ => None,
        }
    }

    fn as_obj(&self) -> Option<&BTreeMap<String, JsonVal>> {
        match self {
            JsonVal::Obj(m) => Some(m),
            _ => None,
        }
    }

    fn get(&self, key: &str) -> Option<&JsonVal> {
        self.as_obj()?.get(key)
    }

    fn get_str(&self, key: &str) -> Option<&str> {
        self.get(key)?.as_str()
    }

    fn get_str_vec(&self, key: &str) -> Vec<String> {
        self.get(key)
            .and_then(|v| v.as_arr())
            .map(|arr| {
                arr.iter()
                    .filter_map(|x| x.as_str().map(|s| s.to_string()))
                    .collect()
            })
            .unwrap_or_default()
    }
}

struct JsonParser<'a> {
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> JsonParser<'a> {
    fn parse(input: &'a str) -> Option<JsonVal> {
        let mut p = Self {
            bytes: input.as_bytes(),
            pos: 0,
        };
        let v = p.parse_value()?;
        p.skip_ws();
        Some(v)
    }

    fn skip_ws(&mut self) {
        while self.pos < self.bytes.len() && self.bytes[self.pos].is_ascii_whitespace() {
            self.pos += 1;
        }
    }

    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.pos).copied()
    }

    fn parse_value(&mut self) -> Option<JsonVal> {
        self.skip_ws();
        let b = self.peek()?;
        match b {
            b'"' => self.parse_string().map(JsonVal::Str),
            b'{' => self.parse_object(),
            b'[' => self.parse_array(),
            b't' => {
                if self.bytes[self.pos..].starts_with(b"true") {
                    self.pos += 4;
                    Some(JsonVal::Bool(true))
                } else {
                    None
                }
            }
            b'f' => {
                if self.bytes[self.pos..].starts_with(b"false") {
                    self.pos += 5;
                    Some(JsonVal::Bool(false))
                } else {
                    None
                }
            }
            b'n' => {
                if self.bytes[self.pos..].starts_with(b"null") {
                    self.pos += 4;
                    Some(JsonVal::Null)
                } else {
                    None
                }
            }
            b'-' | b'0'..=b'9' => self.parse_number(),
            _ => None,
        }
    }

    fn parse_string(&mut self) -> Option<String> {
        if self.peek()? != b'"' {
            return None;
        }
        self.pos += 1;
        let mut out = String::new();
        while self.pos < self.bytes.len() {
            let b = self.bytes[self.pos];
            self.pos += 1;
            match b {
                b'"' => return Some(out),
                b'\\' => {
                    if self.pos >= self.bytes.len() {
                        return None;
                    }
                    let esc = self.bytes[self.pos];
                    self.pos += 1;
                    match esc {
                        b'"' => out.push('"'),
                        b'\\' => out.push('\\'),
                        b'/' => out.push('/'),
                        b'b' => out.push('\u{0008}'),
                        b'f' => out.push('\u{000C}'),
                        b'n' => out.push('\n'),
                        b'r' => out.push('\r'),
                        b't' => out.push('\t'),
                        b'u' => {
                            if self.pos + 4 > self.bytes.len() {
                                return None;
                            }
                            let hex = std::str::from_utf8(&self.bytes[self.pos..self.pos + 4]).ok()?;
                            self.pos += 4;
                            let code = u32::from_str_radix(hex, 16).ok()?;
                            if let Some(ch) = char::from_u32(code) {
                                out.push(ch);
                            }
                        }
                        other => out.push(other as char),
                    }
                }
                _ => {
                    // Handle UTF-8 multi-byte sequences cleanly
                    let start = self.pos - 1;
                    let width = if b < 0x80 {
                        1
                    } else if b & 0xE0 == 0xC0 {
                        2
                    } else if b & 0xF0 == 0xE0 {
                        3
                    } else {
                        4
                    };
                    let end = (start + width).min(self.bytes.len());
                    if let Ok(s) = std::str::from_utf8(&self.bytes[start..end]) {
                        out.push_str(s);
                    }
                    self.pos = end;
                }
            }
        }
        None
    }

    fn parse_number(&mut self) -> Option<JsonVal> {
        let start = self.pos;
        while self.pos < self.bytes.len() {
            let b = self.bytes[self.pos];
            if matches!(b, b'-' | b'+' | b'.' | b'e' | b'E' | b'0'..=b'9') {
                self.pos += 1;
            } else {
                break;
            }
        }
        let s = std::str::from_utf8(&self.bytes[start..self.pos]).ok()?;
        let n = s.parse::<f64>().ok()?;
        Some(JsonVal::Num(n))
    }

    fn parse_array(&mut self) -> Option<JsonVal> {
        self.pos += 1; // '['
        let mut out = Vec::new();
        self.skip_ws();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Some(JsonVal::Arr(out));
        }
        loop {
            let v = self.parse_value()?;
            out.push(v);
            self.skip_ws();
            match self.peek()? {
                b',' => self.pos += 1,
                b']' => {
                    self.pos += 1;
                    return Some(JsonVal::Arr(out));
                }
                _ => return None,
            }
        }
    }

    fn parse_object(&mut self) -> Option<JsonVal> {
        self.pos += 1; // '{'
        let mut map = BTreeMap::new();
        self.skip_ws();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Some(JsonVal::Obj(map));
        }
        loop {
            self.skip_ws();
            let k = self.parse_string()?;
            self.skip_ws();
            if self.peek()? != b':' {
                return None;
            }
            self.pos += 1;
            let v = self.parse_value()?;
            map.insert(k, v);
            self.skip_ws();
            match self.peek()? {
                b',' => self.pos += 1,
                b'}' => {
                    self.pos += 1;
                    return Some(JsonVal::Obj(map));
                }
                _ => return None,
            }
        }
    }
}

// ============================================================================
// Driver modes, platforms, externalized flag rules, and profile metadata
// ============================================================================

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum DriverMode {
    Cc,
    Cxx,
    Ld,
    Ar,
    Libtool,
    Lipo,
    Strip,
    Nm,
    Objdump,
    Readobj,
    Doctor,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum TargetPlatform {
    Ios,
    IosSim,
    MacOs,
}

impl TargetPlatform {
    fn from_str(s: &str) -> Option<Self> {
        match s.to_ascii_lowercase().as_str() {
            "ios" | "iphoneos" => Some(Self::Ios),
            "iossim" | "ios-sim" | "ios-simulator" | "iphonesimulator" => Some(Self::IosSim),
            "macos" | "macosx" | "osx" | "darwin" => Some(Self::MacOs),
            _ => None,
        }
    }

    fn profile_key(self) -> &'static str {
        match self {
            Self::Ios => "iphoneos",
            Self::IosSim => "iphonesimulator",
            Self::MacOs => "macosx",
        }
    }

    fn rules_key(self) -> &'static str {
        match self {
            Self::Ios => "ios",
            Self::IosSim => "iossim",
            Self::MacOs => "macos",
        }
    }

    fn ld_platform_name(self) -> &'static str {
        match self {
            Self::Ios => "ios",
            Self::IosSim => "ios-simulator",
            Self::MacOs => "macos",
        }
    }

    fn rt_lib_filename(self) -> &'static str {
        match self {
            Self::Ios => "libclang_rt.ios.a",
            Self::IosSim => "libclang_rt.iossim.a",
            Self::MacOs => "libclang_rt.osx.a",
        }
    }

    fn default_min_version(self) -> &'static str {
        match self {
            Self::Ios | Self::IosSim => "15.0",
            Self::MacOs => "13.0",
        }
    }

    fn sdk_dir_name(self) -> &'static str {
        match self {
            Self::Ios => "iPhoneOS.sdk",
            Self::IosSim => "iPhoneSimulator.sdk",
            Self::MacOs => "MacOSX.sdk",
        }
    }

    fn triple(self, arch: &str, min_ver: &str) -> String {
        match self {
            Self::Ios => format!("{arch}-apple-ios{min_ver}"),
            Self::IosSim => format!("{arch}-apple-ios{min_ver}-simulator"),
            Self::MacOs => format!("{arch}-apple-macos{min_ver}"),
        }
    }
}

struct FlagRules {
    source_path: Option<PathBuf>,
    strip_exact: Vec<String>,
    strip_with_arg: Vec<String>,
    strip_prefixes: Vec<String>,
    rewrite_exact: HashMap<String, String>,
    rsp_trigger_substrings: Vec<String>,
    platform_extra_compile_flags: HashMap<String, Vec<String>>,
    platform_extra_link_flags: HashMap<String, Vec<String>>,
}

impl FlagRules {
    fn builtin_default() -> Self {
        Self {
            source_path: None,
            strip_exact: vec![
                "-fapple-link-rtlib",
                "-fmodules-validate-once-per-build-session",
                "-fbuild-session-timestamp",
                "-Wl-no_pie",
                "-Wl,-ld_classic",
                "-Wl,-ld_new",
                "-Wl,-no_deduplicate",
            ]
            .into_iter()
            .map(String::from)
            .collect(),
            strip_with_arg: vec![
                "-index-store-path",
                "-index-unit-output-path",
                "-ivfsstatcache",
                "-serialize-diagnostics",
            ]
            .into_iter()
            .map(String::from)
            .collect(),
            strip_prefixes: vec![
                "-Wl,-ios_version_min,",
                "-Wl,-macosx_version_min,",
                "-Wl,-sdk_version,",
            ]
            .into_iter()
            .map(String::from)
            .collect(),
            rewrite_exact: HashMap::new(),
            rsp_trigger_substrings: vec![
                "/Applications/Xcode",
                "-fapple-link-rtlib",
                "-index-store-path",
                "-ivfsstatcache",
                "-miphoneos-version-min",
                "-mios-version-min",
                "-miphonesimulator-version-min",
                "-mios-simulator-version-min",
                "-mmacosx-version-min",
                "-arch ",
            ]
            .into_iter()
            .map(String::from)
            .collect(),
            platform_extra_compile_flags: HashMap::new(),
            platform_extra_link_flags: HashMap::new(),
        }
    }

    fn load(root: &Path) -> Self {
        let path = env::var_os("XCROSS_RULES_FILE")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| root.join("rules").join("apple-flags.json"));

        let Ok(text) = fs::read_to_string(&path) else {
            return Self::builtin_default();
        };
        let Some(val) = JsonParser::parse(&text) else {
            eprintln!("[xcross] WARNING: failed to parse rules file {}; using builtin defaults", path.display());
            return Self::builtin_default();
        };

        let mut rules = Self::builtin_default();
        rules.source_path = Some(path);
        if val.get("strip_exact").is_some() {
            rules.strip_exact = val.get_str_vec("strip_exact");
        }
        if val.get("strip_with_arg").is_some() {
            rules.strip_with_arg = val.get_str_vec("strip_with_arg");
        }
        if val.get("strip_prefixes").is_some() {
            rules.strip_prefixes = val.get_str_vec("strip_prefixes");
        }
        if val.get("rsp_trigger_substrings").is_some() {
            rules.rsp_trigger_substrings = val.get_str_vec("rsp_trigger_substrings");
        }
        if let Some(rw) = val.get("rewrite_exact").and_then(|v| v.as_obj()) {
            rules.rewrite_exact.clear();
            for (k, v) in rw {
                if let Some(s) = v.as_str() {
                    rules.rewrite_exact.insert(k.clone(), s.to_string());
                }
            }
        }
        for (dst, key) in [
            (&mut rules.platform_extra_compile_flags, "platform_extra_compile_flags"),
            (&mut rules.platform_extra_link_flags, "platform_extra_link_flags"),
        ] {
            if let Some(obj) = val.get(key).and_then(|v| v.as_obj()) {
                for (pk, pv) in obj {
                    if let Some(arr) = pv.as_arr() {
                        let list = arr
                            .iter()
                            .filter_map(|x| x.as_str().map(String::from))
                            .collect();
                        dst.insert(pk.clone(), list);
                    }
                }
            }
        }
        rules
    }
}

struct LoadedProfile {
    name: String,
    profile_dir: PathBuf,
    profile_json: Option<PathBuf>,
    xcode_version: String,
    xcode_build: String,
    darwin_rt_dir: PathBuf,
    sdk_paths: HashMap<String, PathBuf>,
    sdk_rt_libs: HashMap<String, String>,
}

impl LoadedProfile {
    fn resolve(root: &Path, explicit_profile: Option<&str>) -> Self {
        let profiles_dir = root.join("profiles");
        let requested = explicit_profile
            .map(|s| s.to_string())
            .or_else(|| env::var("XCROSS_PROFILE").ok().filter(|s| !s.trim().is_empty()));

        let mut candidate_json: Option<PathBuf> = None;
        // Python can pass the synthesized SDK profile back by name.
        let legacy = requested.as_deref() == Some("legacy-sdks");

        if let Some(ref req) = requested {
            let p = PathBuf::from(req);
            if p.is_file() {
                candidate_json = Some(p);
            } else if p.is_dir() && p.join("profile.json").exists() {
                candidate_json = Some(p.join("profile.json"));
            } else if profiles_dir.join(req).join("profile.json").exists() {
                candidate_json = Some(profiles_dir.join(req).join("profile.json"));
            } else if !legacy {
                eprintln!("[xcross] WARNING: requested profile '{}' not found under {}", req, profiles_dir.display());
            }
        }

        if candidate_json.is_none() && !legacy {
            let active_file = profiles_dir.join("active.json");
            if let Ok(txt) = fs::read_to_string(&active_file) {
                if let Some(val) = JsonParser::parse(&txt) {
                    if let Some(act) = val.get_str("active") {
                        let pj = profiles_dir.join(act).join("profile.json");
                        if pj.exists() {
                            candidate_json = Some(pj);
                        }
                    }
                }
            }
        }

        if candidate_json.is_none() && !legacy && profiles_dir.exists() {
            if let Ok(entries) = fs::read_dir(&profiles_dir) {
                let mut found: Vec<PathBuf> = entries
                    .flatten()
                    .map(|e| e.path().join("profile.json"))
                    .filter(|p| p.exists())
                    .collect();
                found.sort();
                candidate_json = found.pop();
            }
        }

        if let Some(pj) = candidate_json {
            let pdir = pj.parent().unwrap_or(&profiles_dir).to_path_buf();
            if let Ok(txt) = fs::read_to_string(&pj) {
                if let Some(val) = JsonParser::parse(&txt) {
                    let name = val
                        .get_str("name")
                        .map(String::from)
                        .unwrap_or_else(|| pdir.file_name().unwrap_or_default().to_string_lossy().into_owned());
                    let xcode_version = val.get_str("xcode_version").unwrap_or("").to_string();
                    let xcode_build = val.get_str("xcode_build").unwrap_or("").to_string();
                    let rt_rel = val.get_str("darwin_rt_dir").unwrap_or("darwin-rt");
                    let rt_path = resolve_rel(&pdir, rt_rel);
                    let mut sdk_paths = HashMap::new();
                    let mut sdk_rt_libs = HashMap::new();
                    if let Some(sdks) = val.get("sdks").and_then(|v| v.as_obj()) {
                        for (k, sv) in sdks {
                            if let Some(rel) = sv.get_str("path") {
                                sdk_paths.insert(k.clone(), resolve_rel(&pdir, rel));
                            }
                            if let Some(rt) = sv.get_str("rt_lib") {
                                sdk_rt_libs.insert(k.clone(), rt.to_string());
                            }
                        }
                    }
                    return Self {
                        name,
                        profile_dir: pdir,
                        profile_json: Some(pj),
                        xcode_version,
                        xcode_build,
                        darwin_rt_dir: rt_path,
                        sdk_paths,
                        sdk_rt_libs,
                    };
                }
            }
        }

        // Legacy fallback to <root>/sdks
        let sdks_dir = env::var_os("XCROSS_SDKS_DIR")
            .map(PathBuf::from)
            .unwrap_or_else(|| root.join("sdks"));
        Self {
            name: "legacy-sdks".to_string(),
            profile_dir: sdks_dir.clone(),
            profile_json: None,
            xcode_version: String::new(),
            xcode_build: String::new(),
            darwin_rt_dir: sdks_dir.join("darwin-rt"),
            sdk_paths: HashMap::new(),
            sdk_rt_libs: HashMap::new(),
        }
    }
}

fn resolve_rel(base: &Path, val: &str) -> PathBuf {
    let p = PathBuf::from(val);
    if p.is_absolute() {
        p
    } else {
        base.join(p)
    }
}

struct XCrossEnv {
    root: PathBuf,
    llvm_bin: PathBuf,
    llvm_root: PathBuf,
    profile: LoadedProfile,
    rules: FlagRules,
    verbose: bool,
    dry_run: bool,
    log_file: Option<PathBuf>,
}

impl XCrossEnv {
    fn discover(explicit_profile: Option<&str>) -> Self {
        let root = env::var_os("XCROSS_ROOT")
            .map(PathBuf::from)
            .unwrap_or_else(Self::detect_root);

        let llvm_bin = env::var_os("XCROSS_LLVM_BIN")
            .map(PathBuf::from)
            .unwrap_or_else(|| root.join("toolchain").join("llvm").join("bin"));

        let llvm_root = llvm_bin
            .parent()
            .map(Path::to_path_buf)
            .unwrap_or_else(|| root.join("toolchain").join("llvm"));

        let profile = LoadedProfile::resolve(&root, explicit_profile);
        let rules = FlagRules::load(&root);

        let verbose = env::var("XCROSS_VERBOSE")
            .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
            .unwrap_or(false);

        let dry_run = env::var("XCROSS_DRY_RUN")
            .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
            .unwrap_or(false);

        let log_file = env::var_os("XCROSS_LOG_FILE")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from);

        Self {
            root,
            llvm_bin,
            llvm_root,
            profile,
            rules,
            verbose,
            dry_run,
            log_file,
        }
    }

    fn detect_root() -> PathBuf {
        if let Ok(exe) = env::current_exe() {
            let mut cur = exe.parent();
            while let Some(dir) = cur {
                if dir.join("toolchain").join("llvm").join("bin").exists()
                    || dir.join("profiles").exists()
                    || dir.join("sdks").exists()
                {
                    return dir.to_path_buf();
                }
                cur = dir.parent();
            }
        }
        env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
    }

    fn sdk_path_for(&self, platform: TargetPlatform) -> PathBuf {
        let env_key = match platform {
            TargetPlatform::Ios => "XCROSS_IOS_SDK",
            TargetPlatform::IosSim => "XCROSS_IOSSIM_SDK",
            TargetPlatform::MacOs => "XCROSS_MACOS_SDK",
        };
        if let Some(p) = env::var_os(env_key).filter(|v| !v.is_empty()) {
            return PathBuf::from(p);
        }
        if let Some(p) = env::var_os("XCROSS_SDK").filter(|v| !v.is_empty()) {
            return PathBuf::from(p);
        }
        if let Some(p) = self.profile.sdk_paths.get(platform.profile_key()) {
            if p.exists() {
                return p.clone();
            }
        }
        let prof_cand = self.profile.profile_dir.join(platform.sdk_dir_name());
        if prof_cand.exists() {
            return prof_cand;
        }
        self.root.join("sdks").join(platform.sdk_dir_name())
    }

    fn darwin_rt_dir(&self) -> PathBuf {
        if let Some(p) = env::var_os("XCROSS_DARWIN_RT").filter(|v| !v.is_empty()) {
            return PathBuf::from(p);
        }
        if self.profile.darwin_rt_dir.exists() {
            return self.profile.darwin_rt_dir.clone();
        }
        self.root.join("sdks").join("darwin-rt")
    }

    fn darwin_rt_file(&self, platform: TargetPlatform) -> PathBuf {
        let fname = self
            .profile
            .sdk_rt_libs
            .get(platform.profile_key())
            .map(|s| s.as_str())
            .unwrap_or_else(|| platform.rt_lib_filename());
        self.darwin_rt_dir().join(fname)
    }

    fn tool_exe(&self, name: &str) -> PathBuf {
        let fname = if cfg!(windows) && !name.ends_with(".exe") {
            format!("{name}.exe")
        } else {
            name.to_string()
        };
        self.llvm_bin.join(fname)
    }

    fn llvm_has_darwin_rt(&self, platform: TargetPlatform) -> bool {
        let clang_dir = self.llvm_root.join("lib").join("clang");
        if let Ok(entries) = fs::read_dir(&clang_dir) {
            for e in entries.flatten() {
                let candidate = e
                    .path()
                    .join("lib")
                    .join("darwin")
                    .join(platform.rt_lib_filename());
                if candidate.exists() {
                    return true;
                }
            }
        }
        false
    }

    fn log_line(&self, msg: &str) {
        if self.verbose {
            eprintln!("[xcross] {msg}");
        }
        if let Some(ref lf) = self.log_file {
            if let Some(parent) = lf.parent() {
                let _ = fs::create_dir_all(parent);
            }
            if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(lf) {
                let _ = writeln!(f, "{msg}");
            }
        }
    }
}

fn read_sdk_version(sdk_root: &Path) -> Option<String> {
    let settings = sdk_root.join("SDKSettings.json");
    let text = fs::read_to_string(settings).ok()?;
    JsonParser::parse(&text)
        .and_then(|v| v.get_str("Version").map(String::from))
}

fn extract_global_profile_flag(args: &mut Vec<String>) -> Option<String> {
    let mut i = 0;
    while i < args.len() {
        if args[i] == "--xcross-profile" || (i <= 2 && args[i] == "--profile") {
            if i + 1 < args.len() {
                let val = args[i + 1].clone();
                args.drain(i..=i + 1);
                return Some(val);
            }
        } else if let Some(v) = args[i].strip_prefix("--xcross-profile=") {
            let val = v.to_string();
            args.remove(i);
            return Some(val);
        }
        i += 1;
    }
    None
}

fn detect_mode(argv0: &str, args: &mut Vec<String>) -> DriverMode {
    if args.len() >= 2 && args[0] == "--mode" {
        let m = args[1].to_ascii_lowercase();
        args.drain(0..2);
        return parse_mode(&m).unwrap_or(DriverMode::Cxx);
    }
    if let Some(first) = args.first() {
        if first == "doctor" || first == "--doctor" {
            args.remove(0);
            return DriverMode::Doctor;
        }
        if first == "lipo" {
            args.remove(0);
            return DriverMode::Lipo;
        }
    }
    let stem = Path::new(argv0)
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();

    if stem.contains("clang++") || stem.ends_with("-cxx") || stem.ends_with("++") {
        DriverMode::Cxx
    } else if stem.ends_with("-cc") || stem.ends_with("clang") {
        DriverMode::Cc
    } else if stem.ends_with("-ld") || stem.contains("ld64") {
        DriverMode::Ld
    } else if stem.ends_with("-libtool") {
        DriverMode::Libtool
    } else if stem.ends_with("-lipo") || stem == "lipo" {
        DriverMode::Lipo
    } else if stem.ends_with("-ar") {
        DriverMode::Ar
    } else if stem.ends_with("-strip") {
        DriverMode::Strip
    } else if stem.ends_with("-nm") {
        DriverMode::Nm
    } else if stem.ends_with("-objdump") {
        DriverMode::Objdump
    } else if stem.ends_with("-readobj") {
        DriverMode::Readobj
    } else {
        DriverMode::Cxx
    }
}

fn parse_mode(s: &str) -> Option<DriverMode> {
    match s {
        "cc" | "clang" => Some(DriverMode::Cc),
        "cxx" | "clang++" => Some(DriverMode::Cxx),
        "ld" | "ld64" => Some(DriverMode::Ld),
        "ar" => Some(DriverMode::Ar),
        "libtool" => Some(DriverMode::Libtool),
        "lipo" => Some(DriverMode::Lipo),
        "strip" => Some(DriverMode::Strip),
        "nm" => Some(DriverMode::Nm),
        "objdump" => Some(DriverMode::Objdump),
        "readobj" => Some(DriverMode::Readobj),
        "doctor" => Some(DriverMode::Doctor),
        _ => None,
    }
}

// ============================================================================
// Pure-Rust Native Fat Mach-O Lipo (create / info / archs / thin / verify_arch)
// ============================================================================

const MH_MAGIC: u32 = 0xFEEDFACE;
const MH_CIGAM: u32 = 0xCEFAEDFE;
const MH_MAGIC_64: u32 = 0xFEEDFACF;
const MH_CIGAM_64: u32 = 0xCFFAEDFE;
const FAT_MAGIC: u32 = 0xCAFEBABE;
const FAT_MAGIC_64: u32 = 0xCAFEBABF;

const CPU_ARCH_ABI64: u32 = 0x01000000;
const CPU_TYPE_X86: u32 = 7;
const CPU_TYPE_X86_64: u32 = CPU_TYPE_X86 | CPU_ARCH_ABI64;
const CPU_TYPE_ARM: u32 = 12;
const CPU_TYPE_ARM64: u32 = CPU_TYPE_ARM | CPU_ARCH_ABI64;
const CPU_SUBTYPE_ARM64E: u32 = 2;

struct MachoSlice {
    cputype: u32,
    cpusubtype: u32,
    align_pow2: u32,
    data: Vec<u8>,
}

fn arch_name_for_cpu(cputype: u32, cpusubtype: u32) -> &'static str {
    let sub = cpusubtype & 0x00FF_FFFF;
    match cputype {
        CPU_TYPE_ARM64 => {
            if sub == CPU_SUBTYPE_ARM64E {
                "arm64e"
            } else {
                "arm64"
            }
        }
        CPU_TYPE_X86_64 => {
            if sub == 8 {
                "x86_64h"
            } else {
                "x86_64"
            }
        }
        CPU_TYPE_X86 => "i386",
        CPU_TYPE_ARM => "armv7",
        _ => "unknown",
    }
}

fn default_align_pow2(cputype: u32) -> u32 {
    match cputype {
        CPU_TYPE_ARM64 => 14, // 16384-byte page alignment (Apple Silicon / iOS)
        _ => 12,              // 4096-byte page alignment (x86_64)
    }
}

fn read_u32_be(b: &[u8], off: usize) -> u32 {
    u32::from_be_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

fn read_u64_be(b: &[u8], off: usize) -> u64 {
    u64::from_be_bytes([
        b[off], b[off + 1], b[off + 2], b[off + 3], b[off + 4], b[off + 5], b[off + 6], b[off + 7],
    ])
}

fn read_u32_le(b: &[u8], off: usize) -> u32 {
    u32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

fn detect_ar_archive_cpu(bytes: &[u8]) -> Option<(u32, u32)> {
    if !bytes.starts_with(b"!<arch>\n") {
        return None;
    }
    let mut off = 8usize;
    while off + 60 <= bytes.len() {
        let name_field = std::str::from_utf8(&bytes[off..off + 16]).ok()?.trim();
        let size_str = std::str::from_utf8(&bytes[off + 48..off + 58]).ok()?.trim();
        let member_size = size_str.parse::<usize>().ok()?;
        let mut data_off = off + 60;
        let mut member_name = name_field.to_string();
        if let Some(ext_len_str) = name_field.strip_prefix("#1/") {
            if let Ok(ext_len) = ext_len_str.parse::<usize>() {
                if data_off + ext_len <= bytes.len() {
                    member_name = std::str::from_utf8(&bytes[data_off..data_off + ext_len])
                        .unwrap_or("")
                        .trim_end_matches('\0')
                        .to_string();
                    data_off += ext_len;
                }
            }
        }
        let next_off = off + 60 + member_size + (member_size & 1);
        if !member_name.starts_with("__.SYMDEF")
            && member_name != "/"
            && member_name != "//"
            && data_off + 12 <= bytes.len()
        {
            let m_le = read_u32_le(bytes, data_off);
            let m_be = read_u32_be(bytes, data_off);
            if m_le == MH_MAGIC_64 || m_le == MH_MAGIC {
                return Some((read_u32_le(bytes, data_off + 4), read_u32_le(bytes, data_off + 8)));
            }
            if m_be == MH_MAGIC_64 || m_be == MH_MAGIC {
                return Some((read_u32_be(bytes, data_off + 4), read_u32_be(bytes, data_off + 8)));
            }
        }
        if next_off <= off {
            break;
        }
        off = next_off;
    }
    None
}

fn parse_macho_slices(bytes: &[u8], label: &str) -> Result<Vec<MachoSlice>, String> {
    if bytes.len() < 12 {
        return Err(format!("File too small to be Mach-O: {label}"));
    }
    if bytes.starts_with(b"!<arch>\n") {
        let (cputype, cpusubtype) = detect_ar_archive_cpu(bytes)
            .ok_or_else(|| format!("Could not detect Mach-O architecture inside static archive: {label}"))?;
        return Ok(vec![MachoSlice {
            cputype,
            cpusubtype,
            align_pow2: 3, // 8-byte alignment for BSD/Darwin static archive slices
            data: bytes.to_vec(),
        }]);
    }
    let magic_be = read_u32_be(bytes, 0);
    let magic_le = read_u32_le(bytes, 0);

    if magic_be == FAT_MAGIC {
        let nfat = read_u32_be(bytes, 4) as usize;
        let mut out = Vec::with_capacity(nfat);
        for i in 0..nfat {
            let off = 8 + i * 20;
            if off + 20 > bytes.len() {
                return Err(format!("Truncated FAT_MAGIC header in {label}"));
            }
            let cputype = read_u32_be(bytes, off);
            let cpusubtype = read_u32_be(bytes, off + 4);
            let slice_off = read_u32_be(bytes, off + 8) as usize;
            let slice_sz = read_u32_be(bytes, off + 12) as usize;
            let align = read_u32_be(bytes, off + 16);
            if slice_off + slice_sz > bytes.len() {
                return Err(format!("Fat slice out of bounds in {label}"));
            }
            out.push(MachoSlice {
                cputype,
                cpusubtype,
                align_pow2: align.max(default_align_pow2(cputype)),
                data: bytes[slice_off..slice_off + slice_sz].to_vec(),
            });
        }
        return Ok(out);
    }

    if magic_be == FAT_MAGIC_64 {
        let nfat = read_u32_be(bytes, 4) as usize;
        let mut out = Vec::with_capacity(nfat);
        for i in 0..nfat {
            let off = 8 + i * 32;
            if off + 32 > bytes.len() {
                return Err(format!("Truncated FAT_MAGIC_64 header in {label}"));
            }
            let cputype = read_u32_be(bytes, off);
            let cpusubtype = read_u32_be(bytes, off + 4);
            let slice_off = read_u64_be(bytes, off + 8) as usize;
            let slice_sz = read_u64_be(bytes, off + 16) as usize;
            let align = read_u32_be(bytes, off + 24);
            if slice_off + slice_sz > bytes.len() {
                return Err(format!("Fat64 slice out of bounds in {label}"));
            }
            out.push(MachoSlice {
                cputype,
                cpusubtype,
                align_pow2: align.max(default_align_pow2(cputype)),
                data: bytes[slice_off..slice_off + slice_sz].to_vec(),
            });
        }
        return Ok(out);
    }

    let (cputype, cpusubtype) = if magic_le == MH_MAGIC_64 || magic_le == MH_MAGIC {
        (read_u32_le(bytes, 4), read_u32_le(bytes, 8))
    } else if magic_be == MH_MAGIC_64 || magic_be == MH_MAGIC || magic_le == MH_CIGAM_64 || magic_le == MH_CIGAM {
        (read_u32_be(bytes, 4), read_u32_be(bytes, 8))
    } else {
        return Err(format!(
            "Unsupported Mach-O magic 0x{magic_be:08x} in {label}"
        ));
    };

    Ok(vec![MachoSlice {
        cputype,
        cpusubtype,
        align_pow2: default_align_pow2(cputype),
        data: bytes.to_vec(),
    }])
}

fn write_fat_macho(inputs: &[PathBuf], output: &Path) -> Result<(), String> {
    let mut slices: Vec<MachoSlice> = Vec::new();
    for p in inputs {
        let bytes = fs::read(p).map_err(|e| format!("Failed to read {}: {e}", p.display()))?;
        let mut parsed = parse_macho_slices(&bytes, &p.display().to_string())?;
        slices.append(&mut parsed);
    }
    if slices.is_empty() {
        return Err("lipo -create requires at least one input Mach-O file".to_string());
    }

    // Check duplicate (cputype, masked subtype)
    for i in 0..slices.len() {
        for j in (i + 1)..slices.len() {
            if slices[i].cputype == slices[j].cputype
                && (slices[i].cpusubtype & 0x00FF_FFFF) == (slices[j].cpusubtype & 0x00FF_FFFF)
            {
                return Err(format!(
                    "Duplicate architecture '{}' in lipo inputs",
                    arch_name_for_cpu(slices[i].cputype, slices[i].cpusubtype)
                ));
            }
        }
    }

    // Sort slices deterministically (x86_64 first, arm64 second — matches Apple lipo convention)
    slices.sort_by_key(|s| (s.cputype, s.cpusubtype & 0x00FF_FFFF));

    let nfat = slices.len() as u32;
    let header_size = 8 + (slices.len() * 20);
    let mut cursor: usize = header_size;
    let mut offsets: Vec<usize> = Vec::with_capacity(slices.len());

    for s in &slices {
        let align = 1usize << s.align_pow2;
        cursor = (cursor + align - 1) & !(align - 1);
        offsets.push(cursor);
        cursor += s.data.len();
    }

    let mut out_buf = vec![0u8; cursor];
    out_buf[0..4].copy_from_slice(&FAT_MAGIC.to_be_bytes());
    out_buf[4..8].copy_from_slice(&nfat.to_be_bytes());

    for (idx, s) in slices.iter().enumerate() {
        let hoff = 8 + idx * 20;
        let off = offsets[idx];
        let sz = s.data.len();
        out_buf[hoff..hoff + 4].copy_from_slice(&s.cputype.to_be_bytes());
        out_buf[hoff + 4..hoff + 8].copy_from_slice(&s.cpusubtype.to_be_bytes());
        out_buf[hoff + 8..hoff + 12].copy_from_slice(&(off as u32).to_be_bytes());
        out_buf[hoff + 12..hoff + 16].copy_from_slice(&(sz as u32).to_be_bytes());
        out_buf[hoff + 16..hoff + 20].copy_from_slice(&s.align_pow2.to_be_bytes());
        out_buf[off..off + sz].copy_from_slice(&s.data);
    }

    if let Some(parent) = output.parent() {
        if !parent.as_os_str().is_empty() {
            let _ = fs::create_dir_all(parent);
        }
    }
    fs::write(output, &out_buf).map_err(|e| format!("Failed to write {}: {e}", output.display()))
}

fn run_lipo(args: Vec<String>) -> ExitCode {
    let mut create = false;
    let mut info = false;
    let mut archs_only = false;
    let mut thin_arch: Option<String> = None;
    let mut verify_archs: Vec<String> = Vec::new();
    let mut output: Option<PathBuf> = None;
    let mut inputs: Vec<PathBuf> = Vec::new();

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "-create" => {
                create = true;
                i += 1;
            }
            "-info" => {
                info = true;
                i += 1;
            }
            "-archs" => {
                archs_only = true;
                i += 1;
            }
            "-thin" if i + 1 < args.len() => {
                thin_arch = Some(args[i + 1].clone());
                i += 2;
            }
            "-output" | "-o" if i + 1 < args.len() => {
                output = Some(PathBuf::from(&args[i + 1]));
                i += 2;
            }
            "-verify_arch" => {
                i += 1;
                while i < args.len() && !args[i].starts_with('-') {
                    // Last positional is file path
                    verify_archs.push(args[i].clone());
                    i += 1;
                }
            }
            other if other.starts_with('-') => {
                i += 1;
            }
            path => {
                inputs.push(PathBuf::from(path));
                i += 1;
            }
        }
    }

    if create {
        let Some(out) = output else {
            eprintln!("[xcross-lipo] Missing -output <path>");
            return ExitCode::FAILURE;
        };
        return match write_fat_macho(&inputs, &out) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("[xcross-lipo] {e}");
                ExitCode::FAILURE
            }
        };
    }

    if !verify_archs.is_empty() {
        let file_path = if !inputs.is_empty() {
            inputs[0].clone()
        } else {
            PathBuf::from(verify_archs.pop().unwrap_or_default())
        };
        let Ok(bytes) = fs::read(&file_path) else {
            eprintln!("[xcross-lipo] Cannot read {}", file_path.display());
            return ExitCode::FAILURE;
        };
        let Ok(slices) = parse_macho_slices(&bytes, &file_path.display().to_string()) else {
            return ExitCode::FAILURE;
        };
        let present: Vec<&str> = slices
            .iter()
            .map(|s| arch_name_for_cpu(s.cputype, s.cpusubtype))
            .collect();
        for want in &verify_archs {
            if !present.contains(&want.as_str()) {
                return ExitCode::FAILURE;
            }
        }
        return ExitCode::SUCCESS;
    }

    if let Some(want_arch) = thin_arch {
        let (Some(inp), Some(out)) = (inputs.first(), output) else {
            eprintln!("[xcross-lipo] Usage: xcross-lipo -thin <arch> <input> -output <out>");
            return ExitCode::FAILURE;
        };
        let Ok(bytes) = fs::read(inp) else {
            eprintln!("[xcross-lipo] Cannot read {}", inp.display());
            return ExitCode::FAILURE;
        };
        let Ok(slices) = parse_macho_slices(&bytes, &inp.display().to_string()) else {
            return ExitCode::FAILURE;
        };
        for s in slices {
            if arch_name_for_cpu(s.cputype, s.cpusubtype) == want_arch {
                if let Err(e) = fs::write(&out, &s.data) {
                    eprintln!("[xcross-lipo] Write error: {e}");
                    return ExitCode::FAILURE;
                }
                return ExitCode::SUCCESS;
            }
        }
        eprintln!("[xcross-lipo] Arch '{want_arch}' not found in {}", inp.display());
        return ExitCode::FAILURE;
    }

    if info || archs_only {
        let Some(inp) = inputs.first() else {
            eprintln!("[xcross-lipo] Missing input file");
            return ExitCode::FAILURE;
        };
        let Ok(bytes) = fs::read(inp) else {
            eprintln!("[xcross-lipo] Cannot read {}", inp.display());
            return ExitCode::FAILURE;
        };
        let is_fat = bytes.len() >= 4
            && matches!(read_u32_be(&bytes, 0), FAT_MAGIC | FAT_MAGIC_64);
        match parse_macho_slices(&bytes, &inp.display().to_string()) {
            Ok(slices) => {
                let names: Vec<&str> = slices
                    .iter()
                    .map(|s| arch_name_for_cpu(s.cputype, s.cpusubtype))
                    .collect();
                if archs_only {
                    println!("{}", names.join(" "));
                } else if is_fat {
                    println!("Architectures in the fat file: {} are: {}", inp.display(), names.join(" "));
                } else {
                    println!("Non-fat file: {} is architecture: {}", inp.display(), names.join(" "));
                }
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("[xcross-lipo] {e}");
                ExitCode::FAILURE
            }
        }
    } else {
        eprintln!("Usage: xcross-lipo -create <in...> -output <out> | -info <in> | -archs <in> | -thin <arch> <in> -output <out>");
        ExitCode::FAILURE
    }
}

// ============================================================================
// Response-file & Clang/LLD flag translation (rules-driven + multi-arch)
// ============================================================================

fn parse_rsp_tokens(content: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut in_single = false;
    let mut in_double = false;
    let mut chars = content.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\\' if in_double => {
                if let Some(&next) = chars.peek() {
                    if next == '"' || next == '\\' {
                        cur.push(chars.next().unwrap());
                    } else {
                        cur.push(c);
                    }
                } else {
                    cur.push(c);
                }
            }
            '"' if !in_single => in_double = !in_double,
            '\'' if !in_double => in_single = !in_single,
            c if c.is_whitespace() && !in_single && !in_double => {
                if !cur.is_empty() {
                    out.push(std::mem::take(&mut cur));
                }
            }
            _ => cur.push(c),
        }
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

fn needs_rsp_rewrite(rules: &FlagRules, content: &str) -> bool {
    rules
        .rsp_trigger_substrings
        .iter()
        .any(|s| content.contains(s.as_str()))
}

fn infer_target_from_triple(triple: &str) -> (Option<TargetPlatform>, Option<String>, Option<String>) {
    let parts: Vec<&str> = triple.split('-').collect();
    let arch = parts.first().map(|s| s.to_string());
    let mut platform = None;
    let mut min_ver = None;
    let is_sim = parts.iter().any(|p| p.eq_ignore_ascii_case("simulator"));
    for p in &parts {
        let lower = p.to_ascii_lowercase();
        if let Some(v) = lower.strip_prefix("ios") {
            platform = Some(if is_sim {
                TargetPlatform::IosSim
            } else {
                TargetPlatform::Ios
            });
            if !v.is_empty() {
                min_ver = Some(v.to_string());
            }
        } else if let Some(v) = lower.strip_prefix("macos") {
            platform = Some(TargetPlatform::MacOs);
            if !v.is_empty() {
                min_ver = Some(v.to_string());
            }
        } else if let Some(v) = lower.strip_prefix("macosx") {
            platform = Some(TargetPlatform::MacOs);
            if !v.is_empty() {
                min_ver = Some(v.to_string());
            }
        }
    }
    (platform, arch, min_ver)
}

fn run_compile_or_link(xc: &XCrossEnv, mode: DriverMode, raw_args: Vec<String>) -> ExitCode {
    if mode == DriverMode::Ld && raw_args.first().map(|s| s.as_str()) == Some("--raw-ld64") {
        let tool = xc.tool_exe("ld64.lld");
        return exec_tool(xc, &tool, &raw_args[1..]);
    }

    let mut expanded_args: Vec<String> = Vec::with_capacity(raw_args.len());
    let mut rsp_peek_tokens: Vec<String> = Vec::new();
    for arg in raw_args {
        if let Some(rsp_path) = arg.strip_prefix('@') {
            if let Ok(content) = fs::read_to_string(rsp_path) {
                let toks = parse_rsp_tokens(&content);
                if needs_rsp_rewrite(&xc.rules, &content) {
                    xc.log_line(&format!("expanding @rsp for translation: {rsp_path}"));
                    expanded_args.extend(toks);
                    continue;
                } else {
                    rsp_peek_tokens.extend(toks);
                }
            }
        }
        expanded_args.push(arg);
    }

    let mut platform = env::var("XCROSS_TARGET_PLATFORM")
        .ok()
        .and_then(|s| TargetPlatform::from_str(&s));
    let default_arch = env::var("XCROSS_ARCH").unwrap_or_else(|_| "arm64".to_string());
    let mut archs: Vec<String> = Vec::new();
    let mut min_ver = env::var("XCROSS_MIN_VERSION").ok().filter(|s| !s.is_empty());
    let mut explicit_sysroot: Option<String> = None;

    let mut is_compile_only = false;
    let mut has_fuse_ld = false;
    let mut has_platform_version = false;
    let mut has_nodefaultlibs = false;
    let mut has_explicit_target = false;
    let mut has_stdlib = false;
    let mut has_rsp_sysroot = false;
    let mut is_version_or_info_query = false;
    let mut output_path: Option<String> = None;

    // Inspect unexpanded @rsp tokens
    let mut pi = 0;
    while pi < rsp_peek_tokens.len() {
        let tok = &rsp_peek_tokens[pi];
        if matches!(
            tok.as_str(),
            "-c" | "-S" | "-E" | "-fsyntax-only" | "-M" | "-MM" | "-precompile" | "-emit-pch"
        ) {
            is_compile_only = true;
        } else if tok.starts_with("-fuse-ld=") {
            has_fuse_ld = true;
        } else if tok.contains("-platform_version") {
            has_platform_version = true;
        } else if tok == "-nodefaultlibs" || tok == "-nostdlib" {
            has_nodefaultlibs = true;
        } else if tok.starts_with("-stdlib=") {
            has_stdlib = true;
        } else if let Some(t) = tok.strip_prefix("--target=") {
            has_explicit_target = true;
            let (p, a, v) = infer_target_from_triple(t);
            if p.is_some() {
                platform = p;
            }
            if let Some(a) = a {
                if !archs.contains(&a) {
                    archs.push(a);
                }
            }
            if v.is_some() {
                min_ver = v;
            }
        } else if tok == "-target" && pi + 1 < rsp_peek_tokens.len() {
            has_explicit_target = true;
            let (p, a, v) = infer_target_from_triple(&rsp_peek_tokens[pi + 1]);
            if p.is_some() {
                platform = p;
            }
            if let Some(a) = a {
                if !archs.contains(&a) {
                    archs.push(a);
                }
            }
            if v.is_some() {
                min_ver = v;
            }
            pi += 1;
        } else if tok == "-isysroot" && pi + 1 < rsp_peek_tokens.len() {
            if Path::new(&rsp_peek_tokens[pi + 1]).exists() {
                has_rsp_sysroot = true;
                explicit_sysroot = Some(rsp_peek_tokens[pi + 1].clone());
            }
            pi += 1;
        }
        pi += 1;
    }

    let mut translated: Vec<String> = Vec::with_capacity(expanded_args.len() + 12);
    let mut stripped_notes: Vec<String> = Vec::new();

    let mut i = 0;
    while i < expanded_args.len() {
        let arg = &expanded_args[i];

        if matches!(
            arg.as_str(),
            "--version"
                | "-v"
                | "-dumpmachine"
                | "-dumpversion"
                | "-print-resource-dir"
                | "-print-search-dirs"
        ) && expanded_args.len() <= 2
        {
            is_version_or_info_query = true;
        }

        if matches!(
            arg.as_str(),
            "-c" | "-S" | "-E" | "-fsyntax-only" | "-M" | "-MM" | "-precompile" | "-emit-pch"
        ) {
            is_compile_only = true;
        }
        if arg.starts_with("-fuse-ld=") {
            has_fuse_ld = true;
        }
        if arg.contains("-platform_version") {
            has_platform_version = true;
        }
        if arg == "-nodefaultlibs" || arg == "-nostdlib" {
            has_nodefaultlibs = true;
        }
        if arg.starts_with("-stdlib=") {
            has_stdlib = true;
        }

        if arg == "-o" && i + 1 < expanded_args.len() {
            output_path = Some(expanded_args[i + 1].clone());
            translated.push(arg.clone());
            translated.push(expanded_args[i + 1].clone());
            i += 2;
            continue;
        }

        if let Some(t) = arg.strip_prefix("--target=") {
            has_explicit_target = true;
            let (p, a, v) = infer_target_from_triple(t);
            if p.is_some() {
                platform = p;
            }
            if let Some(a) = a {
                if !archs.contains(&a) {
                    archs.push(a);
                }
            }
            if v.is_some() {
                min_ver = v;
            }
            translated.push(arg.clone());
            i += 1;
            continue;
        }
        if arg == "-target" && i + 1 < expanded_args.len() {
            has_explicit_target = true;
            let t = &expanded_args[i + 1];
            let (p, a, v) = infer_target_from_triple(t);
            if p.is_some() {
                platform = p;
            }
            if let Some(a) = a {
                if !archs.contains(&a) {
                    archs.push(a);
                }
            }
            if v.is_some() {
                min_ver = v;
            }
            translated.push(arg.clone());
            translated.push(t.clone());
            i += 2;
            continue;
        }

        // Collect all -arch flags (supports both single-arch and Universal multi-arch!)
        if arg == "-arch" && i + 1 < expanded_args.len() {
            let a = expanded_args[i + 1].clone();
            if !archs.contains(&a) {
                archs.push(a.clone());
            }
            stripped_notes.push(format!("-arch {a}"));
            i += 2;
            continue;
        }

        // Apple deployment target flags
        if let Some(v) = arg
            .strip_prefix("-miphoneos-version-min=")
            .or_else(|| arg.strip_prefix("-mios-version-min="))
        {
            platform = Some(TargetPlatform::Ios);
            min_ver = Some(v.to_string());
            stripped_notes.push(format!("{arg} -> --target"));
            i += 1;
            continue;
        }
        if let Some(v) = arg
            .strip_prefix("-mios-simulator-version-min=")
            .or_else(|| arg.strip_prefix("-miphonesimulator-version-min="))
        {
            platform = Some(TargetPlatform::IosSim);
            min_ver = Some(v.to_string());
            stripped_notes.push(format!("{arg} -> --target"));
            i += 1;
            continue;
        }
        if let Some(v) = arg
            .strip_prefix("-mmacosx-version-min=")
            .or_else(|| arg.strip_prefix("-mmacos-version-min="))
        {
            platform = Some(TargetPlatform::MacOs);
            min_ver = Some(v.to_string());
            stripped_notes.push(format!("{arg} -> --target"));
            i += 1;
            continue;
        }

        // -isysroot rewriting
        if arg == "-isysroot" && i + 1 < expanded_args.len() {
            let p = &expanded_args[i + 1];
            if platform.is_none() {
                let lower = p.to_ascii_lowercase();
                if lower.contains("iphonesimulator") {
                    platform = Some(TargetPlatform::IosSim);
                } else if lower.contains("macosx") {
                    platform = Some(TargetPlatform::MacOs);
                } else if lower.contains("iphoneos") {
                    platform = Some(TargetPlatform::Ios);
                }
            }
            if Path::new(p).exists() {
                explicit_sysroot = Some(p.clone());
            } else {
                stripped_notes.push(format!("-isysroot {p} -> profile SDK"));
            }
            i += 2;
            continue;
        }
        if let Some(p) = arg.strip_prefix("--sysroot=") {
            if Path::new(p).exists() {
                explicit_sysroot = Some(p.to_string());
            } else {
                stripped_notes.push(format!("{arg} -> profile SDK"));
            }
            i += 1;
            continue;
        }

        // Externalized flag policy: rewrite_exact
        if let Some(replacement) = xc.rules.rewrite_exact.get(arg) {
            if !replacement.is_empty() {
                for part in replacement.split_whitespace() {
                    translated.push(part.to_string());
                }
            }
            stripped_notes.push(format!("rewrote {arg} -> {replacement}"));
            i += 1;
            continue;
        }

        // Externalized flag policy: strip_exact
        if xc.rules.strip_exact.iter().any(|f| f == arg) {
            stripped_notes.push(format!("stripped {arg}"));
            i += 1;
            continue;
        }

        // Externalized flag policy: strip_with_arg
        if xc.rules.strip_with_arg.iter().any(|f| f == arg) && i + 1 < expanded_args.len() {
            stripped_notes.push(format!("stripped {arg} {}", expanded_args[i + 1]));
            i += 2;
            continue;
        }

        // Externalized flag policy: strip_prefixes
        if xc
            .rules
            .strip_prefixes
            .iter()
            .any(|pref| arg.starts_with(pref.as_str()))
        {
            stripped_notes.push(format!("stripped {arg}"));
            i += 1;
            continue;
        }

        translated.push(arg.clone());
        i += 1;
    }

    let tool_name = match mode {
        DriverMode::Cc => "clang",
        DriverMode::Cxx | DriverMode::Ld => "clang++",
        _ => "clang++",
    };
    let tool = xc.tool_exe(tool_name);

    if is_version_or_info_query {
        return exec_tool(xc, &tool, &translated);
    }

    if archs.is_empty() {
        archs.push(default_arch);
    }

    let target_platform = platform.unwrap_or(TargetPlatform::Ios);
    let min_version = min_ver.unwrap_or_else(|| target_platform.default_min_version().to_string());
    let sdk_path = explicit_sysroot
        .map(PathBuf::from)
        .unwrap_or_else(|| xc.sdk_path_for(target_platform));
    let sdk_version = read_sdk_version(&sdk_path).unwrap_or_else(|| min_version.clone());
    let is_linking = !is_compile_only;

    if !stripped_notes.is_empty() {
        xc.log_line(&format!("translations: {}", stripped_notes.join("; ")));
    }

    // Build arguments for one target architecture
    let build_slice_args = |arch: &str, body: &[String]| -> Vec<String> {
        let mut final_args: Vec<String> = Vec::with_capacity(body.len() + 18);
        if !has_explicit_target || archs.len() > 1 {
            final_args.push(format!(
                "--target={}",
                target_platform.triple(arch, &min_version)
            ));
        }
        if !has_rsp_sysroot {
            final_args.push("-isysroot".to_string());
            final_args.push(sdk_path.to_string_lossy().into_owned());
        }
        if !has_stdlib && matches!(mode, DriverMode::Cxx | DriverMode::Ld) {
            final_args.push("-stdlib=libc++".to_string());
        }
        if let Some(extras) = xc
            .rules
            .platform_extra_compile_flags
            .get(target_platform.rules_key())
        {
            final_args.extend(extras.iter().cloned());
        }
        if is_linking {
            if !has_fuse_ld {
                final_args.push("-fuse-ld=lld".to_string());
            }
            if !has_platform_version {
                final_args.push(format!(
                    "-Wl,-platform_version,{},{},{}",
                    target_platform.ld_platform_name(),
                    min_version,
                    sdk_version
                ));
            }
            if let Some(extras) = xc
                .rules
                .platform_extra_link_flags
                .get(target_platform.rules_key())
            {
                final_args.extend(extras.iter().cloned());
            }
        }
        final_args.extend(body.iter().cloned());

        // Always prefer active profile's decoupled darwin-rt archive at link time
        if is_linking && !has_nodefaultlibs {
            let rt_file = xc.darwin_rt_file(target_platform);
            if rt_file.exists() {
                final_args.push(rt_file.to_string_lossy().into_owned());
            } else if !xc.llvm_has_darwin_rt(target_platform) {
                eprintln!(
                    "[xcross] WARNING: {} not found in profile ({}) or LLVM resource-dir",
                    target_platform.rt_lib_filename(),
                    xc.darwin_rt_dir().display()
                );
            }
        }
        final_args
    };

    // Single-architecture fast path
    if archs.len() == 1 {
        let final_args = build_slice_args(&archs[0], &translated);
        return exec_tool(xc, &tool, &final_args);
    }

    // Multi-architecture Universal path: compile/link each arch slice then lipo merge!
    let Some(final_out_str) = output_path else {
        eprintln!("[xcross] Multi-arch build ({}) requires -o <output>", archs.join(", "));
        return ExitCode::FAILURE;
    };
    let final_out = PathBuf::from(&final_out_str);
    let mut slice_files: Vec<PathBuf> = Vec::with_capacity(archs.len());

    for arch in &archs {
        let slice_path = PathBuf::from(format!("{final_out_str}.xcross.{arch}"));
        let mut body = translated.clone();
        // Rewrite -o <final_out> -> -o <slice_path>, and remove any conflicting --target=
        let mut bi = 0;
        while bi < body.len() {
            if body[bi] == "-o" && bi + 1 < body.len() {
                body[bi + 1] = slice_path.to_string_lossy().into_owned();
                bi += 2;
            } else if body[bi].starts_with("--target=") {
                body.remove(bi);
            } else if body[bi] == "-target" && bi + 1 < body.len() {
                body.drain(bi..=bi + 1);
            } else {
                bi += 1;
            }
        }
        let slice_args = build_slice_args(arch, &body);
        let rc = exec_tool(xc, &tool, &slice_args);
        if rc != ExitCode::SUCCESS {
            for sf in &slice_files {
                let _ = fs::remove_file(sf);
            }
            return rc;
        }
        slice_files.push(slice_path);
    }

    if xc.dry_run {
        println!(
            "[DRY RUN] xcross-lipo -create {} -output {}",
            slice_files
                .iter()
                .map(|p| p.display().to_string())
                .collect::<Vec<_>>()
                .join(" "),
            final_out.display()
        );
        return ExitCode::SUCCESS;
    }

    let lipo_res = write_fat_macho(&slice_files, &final_out);
    for sf in &slice_files {
        let _ = fs::remove_file(sf);
    }
    match lipo_res {
        Ok(()) => {
            xc.log_line(&format!(
                "merged universal binary ({}) -> {}",
                archs.join("+"),
                final_out.display()
            ));
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("[xcross] Multi-arch lipo merge failed: {e}");
            ExitCode::FAILURE
        }
    }
}

fn run_libtool(xc: &XCrossEnv, raw_args: Vec<String>) -> ExitCode {
    let mut output: Option<String> = None;
    let mut inputs: Vec<String> = Vec::new();
    let mut i = 0;
    while i < raw_args.len() {
        match raw_args[i].as_str() {
            "-static" | "-no_warning_for_no_symbols" | "-s" | "-c" | "-L" => {
                i += 1;
            }
            "-arch_only" | "-syslibroot" | "-dependency_info" => {
                i += 2;
            }
            "-o" if i + 1 < raw_args.len() => {
                output = Some(raw_args[i + 1].clone());
                i += 2;
            }
            "-filelist" if i + 1 < raw_args.len() => {
                let list_path = &raw_args[i + 1];
                match fs::read_to_string(list_path) {
                    Ok(text) => {
                        for line in text.lines() {
                            let t = line.trim();
                            if !t.is_empty() {
                                inputs.push(t.to_string());
                            }
                        }
                    }
                    Err(e) => {
                        eprintln!("[xcross-libtool] Failed to read -filelist {list_path}: {e}");
                        return ExitCode::FAILURE;
                    }
                }
                i += 2;
            }
            other if other.starts_with('-') => {
                xc.log_line(&format!("libtool ignored flag: {other}"));
                i += 1;
            }
            file => {
                inputs.push(file.to_string());
                i += 1;
            }
        }
    }

    let Some(out_file) = output else {
        eprintln!("[xcross-libtool] Missing -o <output.a>");
        return ExitCode::FAILURE;
    };

    if let Some(parent) = Path::new(&out_file).parent() {
        if !parent.as_os_str().is_empty() {
            let _ = fs::create_dir_all(parent);
        }
    }
    let _ = fs::remove_file(&out_file);

    let ar = xc.tool_exe("llvm-ar");
    let has_input_archives = inputs.iter().any(|p| p.ends_with(".a"));

    if !has_input_archives {
        let mut ar_args = vec![
            "--format=darwin".to_string(),
            "rcs".to_string(),
            out_file,
        ];
        ar_args.extend(inputs);
        return exec_tool(xc, &ar, &ar_args);
    }

    let mut mri = String::new();
    let esc = |s: &str| s.replace('\\', "/");
    mri.push_str(&format!("CREATE \"{}\"\n", esc(&out_file)));
    for inp in &inputs {
        if inp.ends_with(".a") {
            mri.push_str(&format!("ADDLIB \"{}\"\n", esc(inp)));
        } else {
            mri.push_str(&format!("ADDMOD \"{}\"\n", esc(inp)));
        }
    }
    mri.push_str("SAVE\nEND\n");

    xc.log_line(&format!("libtool MRI -> {out_file} ({} inputs)", inputs.len()));
    if xc.dry_run {
        println!("[DRY RUN] {} --format=darwin -M\n{mri}", ar.display());
        return ExitCode::SUCCESS;
    }

    let mut child = match Command::new(&ar)
        .args(["--format=darwin", "-M"])
        .stdin(std::process::Stdio::piped())
        .spawn()
    {
        Ok(c) => c,
        Err(e) => {
            eprintln!("[xcross-libtool] Failed to spawn {}: {e}", ar.display());
            return ExitCode::FAILURE;
        }
    };
    if let Some(mut stdin) = child.stdin.take() {
        let _ = stdin.write_all(mri.as_bytes());
    }
    match child.wait() {
        Ok(st) if st.success() => ExitCode::SUCCESS,
        Ok(st) => ExitCode::from(st.code().unwrap_or(1) as u8),
        Err(e) => {
            eprintln!("[xcross-libtool] Wait failed: {e}");
            ExitCode::FAILURE
        }
    }
}

fn run_doctor(xc: &XCrossEnv) -> ExitCode {
    println!("=== XCodeCross Native Windows Driver Doctor ===");
    println!("XCROSS_ROOT      : {}", xc.root.display());
    println!(
        "Active Profile   : {} (Xcode {} {}, {})",
        xc.profile.name,
        if xc.profile.xcode_version.is_empty() { "unknown" } else { &xc.profile.xcode_version },
        xc.profile.xcode_build,
        xc.profile
            .profile_json
            .as_ref()
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| "legacy-sdks".to_string())
    );
    println!(
        "Flag Rules       : {}",
        xc.rules
            .source_path
            .as_ref()
            .map(|p| format!(
                "{} (strip={}, with_arg={}, prefix={})",
                p.display(),
                xc.rules.strip_exact.len(),
                xc.rules.strip_with_arg.len(),
                xc.rules.strip_prefixes.len()
            ))
            .unwrap_or_else(|| "builtin-defaults".to_string())
    );
    println!("LLVM bin         : {}", xc.llvm_bin.display());
    println!("Darwin RT dir    : {}", xc.darwin_rt_dir().display());

    let mut ok = true;
    for tool in [
        "clang",
        "clang++",
        "ld64.lld",
        "llvm-ar",
        "llvm-strip",
        "llvm-nm",
        "llvm-objdump",
        "llvm-readobj",
    ] {
        let p = xc.tool_exe(tool);
        let exists = p.exists();
        println!(
            "  [{:<4}] {:<16} {}",
            if exists { "OK" } else { "MISS" },
            tool,
            p.display()
        );
        if !exists {
            ok = false;
        }
    }
    println!("  [OK  ] {:<16} built-in native Mach-O Fat/Universal writer", "xcross-lipo");

    for plat in [TargetPlatform::Ios, TargetPlatform::IosSim, TargetPlatform::MacOs] {
        let sdk = xc.sdk_path_for(plat);
        let ver = read_sdk_version(&sdk).unwrap_or_else(|| "NOT_FOUND".to_string());
        let rt_profile = xc.darwin_rt_file(plat).exists();
        let rt_llvm = xc.llvm_has_darwin_rt(plat);
        let ready = sdk.exists() && (rt_profile || rt_llvm);
        println!(
            "  [{:<4}] {:<16} ver={} rt_profile={} rt_llvm_legacy={} ({})",
            if ready { "OK" } else { "WARN" },
            plat.ld_platform_name(),
            ver,
            rt_profile,
            rt_llvm,
            sdk.display()
        );
        if plat == TargetPlatform::Ios && !ready {
            ok = false;
        }
    }

    if ok {
        println!("[OK] Native Windows Apple cross-toolchain is ready.");
        ExitCode::SUCCESS
    } else {
        println!("[FAIL] Missing required toolchain components.");
        ExitCode::FAILURE
    }
}

fn exec_tool(xc: &XCrossEnv, tool: &Path, args: &[String]) -> ExitCode {
    xc.log_line(&format!("exec: {} {}", tool.display(), args.join(" ")));
    if xc.dry_run {
        println!("[DRY RUN] {} {}", tool.display(), args.join(" "));
        return ExitCode::SUCCESS;
    }

    let mut cmd = if let Some(sccache) = env::var_os("XCROSS_SCCACHE").filter(|v| !v.is_empty()) {
        let mut c = Command::new(sccache);
        c.arg(tool);
        c
    } else {
        Command::new(tool)
    };
    cmd.args(args);

    match cmd.status() {
        Ok(st) if st.success() => ExitCode::SUCCESS,
        Ok(st) => ExitCode::from(st.code().unwrap_or(1) as u8),
        Err(e) => {
            eprintln!("[xcross] Failed to execute {}: {e}", tool.display());
            ExitCode::FAILURE
        }
    }
}

fn main() -> ExitCode {
    let mut all_args = env::args();
    let argv0 = all_args.next().unwrap_or_default();
    let mut args: Vec<String> = all_args.collect();

    let mode = detect_mode(&argv0, &mut args);
    if mode == DriverMode::Lipo {
        return run_lipo(args);
    }

    let explicit_profile = extract_global_profile_flag(&mut args);
    let xc = XCrossEnv::discover(explicit_profile.as_deref());

    match mode {
        DriverMode::Doctor => run_doctor(&xc),
        DriverMode::Cc | DriverMode::Cxx | DriverMode::Ld => run_compile_or_link(&xc, mode, args),
        DriverMode::Ar => {
            let mut ar_args = vec!["--format=darwin".to_string()];
            ar_args.extend(args);
            exec_tool(&xc, &xc.tool_exe("llvm-ar"), &ar_args)
        }
        DriverMode::Libtool => run_libtool(&xc, args),
        DriverMode::Lipo => run_lipo(args),
        DriverMode::Strip => exec_tool(&xc, &xc.tool_exe("llvm-strip"), &args),
        DriverMode::Nm => exec_tool(&xc, &xc.tool_exe("llvm-nm"), &args),
        DriverMode::Objdump => exec_tool(&xc, &xc.tool_exe("llvm-objdump"), &args),
        DriverMode::Readobj => exec_tool(&xc, &xc.tool_exe("llvm-readobj"), &args),
    }
}
