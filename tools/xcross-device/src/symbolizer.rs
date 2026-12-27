use crate::doctor::find_llvm_tool;
use crate::ipa::inspect_macho_file;
use serde::Serialize;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

#[derive(Debug, Clone)]
struct SymbolBinaryEntry {
    path: String,
    text_vmaddr: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct MatchedSymbolImage {
    pub image_name: String,
    pub uuid: String,
    pub local_binary: String,
    pub text_vmaddr: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct SymbolicatedFrame {
    pub index: usize,
    pub image: String,
    pub image_offset: u64,
    pub symbol: String,
    pub source_file: Option<String>,
    pub source_line: Option<u64>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SymbolicatedThread {
    pub thread_index: usize,
    pub name: String,
    pub triggered: bool,
    pub frames: Vec<SymbolicatedFrame>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SymbolicatedCrash {
    pub file: String,
    pub name: String,
    pub is_jetsam: bool,
    pub bug_type: String,
    pub app_name: Option<String>,
    pub bundle_id: Option<String>,
    pub timestamp: Option<String>,
    pub os_version: Option<String>,
    pub pid: Option<i64>,
    pub exception: Value,
    pub termination: Value,
    pub faulting_thread: Option<usize>,
    pub largest_process: Option<String>,
    pub memory_status: Value,
    pub symbolizer: Option<String>,
    pub matched_symbols: Vec<MatchedSymbolImage>,
    pub threads: Vec<SymbolicatedThread>,
    pub text_summary: String,
}

fn normalize_uuid(raw: &str) -> String {
    raw.replace('-', "").trim().to_uppercase()
}

fn collect_symbol_candidates(path: &Path, out: &mut Vec<PathBuf>) {
    if !path.exists() {
        return;
    }
    if path.is_file() {
        out.push(path.to_path_buf());
        return;
    }
    let Ok(entries) = fs::read_dir(path) else {
        return;
    };
    for entry in entries.flatten() {
        let p = entry.path();
        if p.is_dir() {
            collect_symbol_candidates(&p, out);
        } else if p.is_file() {
            let ext = p
                .extension()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_lowercase();
            if matches!(
                ext.as_str(),
                "txt" | "json" | "plist" | "png" | "jpg" | "log" | "ips" | "py" | "md" | "o" | "a" | "d"
            ) {
                continue;
            }
            if p.metadata().map(|m| m.len() >= 4096).unwrap_or(false) {
                out.push(p);
            }
        }
    }
}

fn index_symbol_binaries(paths: &[PathBuf]) -> HashMap<String, SymbolBinaryEntry> {
    let mut cands = Vec::new();
    for p in paths {
        collect_symbol_candidates(p, &mut cands);
    }
    let mut index = HashMap::new();
    for cand in cands {
        let Ok(mut f) = fs::File::open(&cand) else {
            continue;
        };
        let mut hdr = [0u8; 4];
        if std::io::Read::read_exact(&mut f, &mut hdr).is_err() {
            continue;
        }
        let is_macho = matches!(
            hdr,
            [0xCF, 0xFA, 0xED, 0xFE]
                | [0xFE, 0xED, 0xFA, 0xCF]
                | [0xCA, 0xFE, 0xBA, 0xBE]
                | [0xBE, 0xBA, 0xFE, 0xCA]
                | [0xCA, 0xFE, 0xBA, 0xBF]
                | [0xBF, 0xBA, 0xFE, 0xCA]
        );
        if !is_macho {
            continue;
        }
        for sl in inspect_macho_file(&cand) {
            if let Some(u) = sl.uuid {
                index.insert(
                    normalize_uuid(&u),
                    SymbolBinaryEntry {
                        path: cand.display().to_string(),
                        text_vmaddr: sl.text_vmaddr,
                    },
                );
            }
        }
    }
    index
}

#[derive(Default, Clone)]
struct ResolvedSym {
    symbol: Option<String>,
    file: Option<String>,
    line: Option<u64>,
}

fn load_oso_fun_map(nm_tool: &Path, obj_path: &str) -> Vec<(u64, u64, String, String)> {
    let Ok(out) = Command::new(nm_tool).args(["-pa", obj_path]).output() else {
        return Vec::new();
    };
    if !out.status.success() {
        return Vec::new();
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let mut entries = Vec::new();
    let mut cur_oso: Option<String> = None;
    let mut pending_fun: Option<(u64, String)> = None;
    for line in text.lines() {
        if let Some((_, right)) = line.split_once(" OSO ") {
            cur_oso = Some(right.trim().to_string());
            pending_fun = None;
        } else if let (Some(oso), Some((left, right))) = (&cur_oso, line.split_once(" FUN ")) {
            let addr_tok = left.trim().split_whitespace().next().unwrap_or("");
            let Ok(val) = u64::from_str_radix(addr_tok, 16) else {
                continue;
            };
            let sym_name = right.trim();
            if !sym_name.is_empty() {
                pending_fun = Some((val, sym_name.to_string()));
            } else if let Some((start_addr, fname)) = pending_fun.take() {
                entries.push((start_addr, start_addr.saturating_add(val.max(1)), fname, oso.clone()));
            }
        }
    }
    entries
}

fn load_obj_symbols(nm_tool: &Path, oso_path: &str) -> HashMap<String, u64> {
    let Ok(out) = Command::new(nm_tool)
        .args(["--defined-only", oso_path])
        .output()
    else {
        return HashMap::new();
    };
    if !out.status.success() {
        return HashMap::new();
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let mut map = HashMap::new();
    for line in text.lines() {
        let mut parts = line.trim().splitn(3, char::is_whitespace);
        let Some(addr_s) = parts.next() else { continue };
        let Some(_ty) = parts.next() else { continue };
        let Some(name) = parts.next() else { continue };
        if let Ok(addr) = u64::from_str_radix(addr_s.trim(), 16) {
            map.insert(name.trim().to_string(), addr);
        }
    }
    map
}

fn batch_symbolize_raw(symbolizer: &Path, obj_path: &str, addrs: &[u64]) -> Vec<ResolvedSym> {
    if addrs.is_empty() {
        return Vec::new();
    }
    let Ok(mut child) = Command::new(symbolizer)
        .args([
            "--output-style=JSON",
            "--demangle",
            "--inlining=false",
            &format!("--obj={obj_path}"),
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    else {
        return vec![ResolvedSym::default(); addrs.len()];
    };

    if let Some(mut stdin) = child.stdin.take() {
        for addr in addrs {
            let _ = writeln!(stdin, "0x{addr:x}");
        }
    }

    let Ok(output) = child.wait_with_output() else {
        return vec![ResolvedSym::default(); addrs.len()];
    };
    let stdout = String::from_utf8_lossy(&output.stdout);
    let mut parsed = Vec::with_capacity(addrs.len());
    for line in stdout.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Ok(val) = serde_json::from_str::<Value>(trimmed) {
            if let Some(s0) = val.get("Symbol").and_then(|v| v.as_array()).and_then(|a| a.first()) {
                let sym = s0
                    .get("FunctionName")
                    .and_then(|v| v.as_str())
                    .filter(|s| !s.is_empty() && *s != "??")
                    .map(|s| s.to_string());
                let file = s0
                    .get("FileName")
                    .and_then(|v| v.as_str())
                    .filter(|s| !s.is_empty() && *s != "??")
                    .map(|s| s.to_string());
                let line_no = s0.get("Line").and_then(|v| v.as_u64()).filter(|&n| n > 0);
                parsed.push(ResolvedSym {
                    symbol: sym,
                    file,
                    line: line_no,
                });
                continue;
            }
        }
        parsed.push(ResolvedSym::default());
    }
    while parsed.len() < addrs.len() {
        parsed.push(ResolvedSym::default());
    }
    parsed
}

fn batch_symbolize(symbolizer: &Path, obj_path: &str, addrs: &[u64]) -> Vec<ResolvedSym> {
    let mut parsed = batch_symbolize_raw(symbolizer, obj_path, addrs);
    let missing: Vec<usize> = parsed
        .iter()
        .enumerate()
        .filter(|(_, p)| p.file.is_none() || p.line.is_none())
        .map(|(i, _)| i)
        .collect();
    if !missing.is_empty() {
        if let Some(nm_tool) = find_llvm_tool("llvm-nm.exe") {
            let oso_map = load_oso_fun_map(&nm_tool, obj_path);
            if !oso_map.is_empty() {
                let mut obj_cache: HashMap<String, HashMap<String, u64>> = HashMap::new();
                let mut oso_queries: HashMap<String, Vec<(usize, u64)>> = HashMap::new();
                for idx in missing {
                    let qaddr = addrs[idx];
                    for (start_a, end_a, raw_sym, oso_p) in &oso_map {
                        if qaddr >= *start_a && qaddr < *end_a && Path::new(oso_p).is_file() {
                            let syms = obj_cache
                                .entry(oso_p.clone())
                                .or_insert_with(|| load_obj_symbols(&nm_tool, oso_p));
                            if let Some(&base_in_o) = syms.get(raw_sym) {
                                oso_queries
                                    .entry(oso_p.clone())
                                    .or_default()
                                    .push((idx, base_in_o.saturating_add(qaddr - start_a)));
                            }
                            break;
                        }
                    }
                }
                for (oso_p, qitems) in oso_queries {
                    let sub_addrs: Vec<u64> = qitems.iter().map(|(_, a)| *a).collect();
                    let sub_res = batch_symbolize_raw(symbolizer, &oso_p, &sub_addrs);
                    for ((orig_idx, _), sr) in qitems.into_iter().zip(sub_res.into_iter()) {
                        if sr.file.is_some() {
                            parsed[orig_idx].file = sr.file;
                        }
                        if sr.line.is_some() {
                            parsed[orig_idx].line = sr.line;
                        }
                        if parsed[orig_idx].symbol.is_none() && sr.symbol.is_some() {
                            parsed[orig_idx].symbol = sr.symbol;
                        }
                    }
                }
            }
        }
    }
    parsed
}

pub fn symbolicate_ips(
    ips_path: &Path,
    symbol_paths: &[PathBuf],
    all_threads: bool,
) -> Result<SymbolicatedCrash, String> {
    let raw = fs::read_to_string(ips_path).map_err(|e| format!("读取 .ips 失败: {e}"))?;
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err(format!("空的 .ips 文件: {}", ips_path.display()));
    }

    let (header, payload): (Value, Value) = match trimmed.split_once('\n') {
        Some((first, rest)) => match (
            serde_json::from_str::<Value>(first.trim()),
            serde_json::from_str::<Value>(rest.trim()),
        ) {
            (Ok(h), Ok(p)) => (h, p),
            _ => (
                Value::Object(Default::default()),
                serde_json::from_str::<Value>(trimmed).map_err(|e| format!("解析 .ips JSON 失败: {e}"))?,
            ),
        },
        None => (
            Value::Object(Default::default()),
            serde_json::from_str::<Value>(trimmed).map_err(|e| format!("解析 .ips JSON 失败: {e}"))?,
        ),
    };

    let bug_type = header
        .get("bug_type")
        .or_else(|| payload.get("bug_type"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let is_jetsam = bug_type == "298"
        || payload.get("largestProcess").is_some()
        || payload.get("memoryStatus").is_some();

    let name = ips_path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_string();
    let app_name = header
        .get("app_name")
        .or_else(|| payload.get("procName"))
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());
    let bundle_id = header
        .get("bundleID")
        .or_else(|| payload.get("bundleInfo").and_then(|b| b.get("CFBundleIdentifier")))
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());
    let timestamp = header
        .get("timestamp")
        .or_else(|| payload.get("captureTime"))
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());
    let os_version = header
        .get("os_version")
        .or_else(|| payload.get("osVersion").and_then(|o| o.get("train")))
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());
    let pid = payload.get("pid").and_then(|v| v.as_i64());
    let exception = payload.get("exception").cloned().unwrap_or(Value::Null);
    let termination = payload.get("termination").cloned().unwrap_or(Value::Null);
    let faulting_thread = payload
        .get("faultingThread")
        .and_then(|v| v.as_u64())
        .map(|n| n as usize);
    let largest_process = payload
        .get("largestProcess")
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());
    let memory_status = payload.get("memoryStatus").cloned().unwrap_or(Value::Null);

    if is_jetsam {
        let text_summary = format!(
            "[Jetsam OOM] {name} | largestProcess={} | memoryStatus={}",
            largest_process.as_deref().unwrap_or("?"),
            memory_status
        );
        return Ok(SymbolicatedCrash {
            file: ips_path.display().to_string(),
            name,
            is_jetsam: true,
            bug_type,
            app_name,
            bundle_id,
            timestamp,
            os_version,
            pid,
            exception,
            termination,
            faulting_thread,
            largest_process,
            memory_status,
            symbolizer: None,
            matched_symbols: Vec::new(),
            threads: Vec::new(),
            text_summary,
        });
    }

    let sym_tool = find_llvm_tool("llvm-symbolizer.exe");
    let sym_index = index_symbol_binaries(symbol_paths);

    let used_images = payload
        .get("usedImages")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let threads = payload
        .get("threads")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();

    let target_threads: Vec<usize> = if all_threads {
        (0..threads.len()).collect()
    } else if let Some(ft) = faulting_thread.filter(|&i| i < threads.len()) {
        vec![ft]
    } else if !threads.is_empty() {
        vec![0]
    } else {
        Vec::new()
    };

    let mut queries_by_obj: HashMap<String, Vec<(usize, usize, u64)>> = HashMap::new();
    let mut matched_symbols = Vec::new();
    let mut seen_uuids = HashSet::new();

    for &t_idx in &target_threads {
        let frames = threads[t_idx]
            .get("frames")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        for (f_idx, fr) in frames.iter().enumerate() {
            let Some(img_idx) = fr.get("imageIndex").and_then(|v| v.as_u64()).map(|n| n as usize) else {
                continue;
            };
            let Some(img) = used_images.get(img_idx) else {
                continue;
            };
            let Some(raw_uuid) = img.get("uuid").and_then(|v| v.as_str()) else {
                continue;
            };
            let norm = normalize_uuid(raw_uuid);
            let Some(entry) = sym_index.get(&norm) else {
                continue;
            };
            if seen_uuids.insert(norm) {
                matched_symbols.push(MatchedSymbolImage {
                    image_name: img
                        .get("name")
                        .and_then(|v| v.as_str())
                        .unwrap_or("?")
                        .to_string(),
                    uuid: raw_uuid.to_string(),
                    local_binary: entry.path.clone(),
                    text_vmaddr: format!("0x{:x}", entry.text_vmaddr),
                });
            }
            if let Some(rel_off) = fr.get("imageOffset").and_then(|v| v.as_u64()) {
                let query_addr = entry.text_vmaddr.saturating_add(rel_off);
                queries_by_obj
                    .entry(entry.path.clone())
                    .or_default()
                    .push((t_idx, f_idx, query_addr));
            }
        }
    }

    let mut resolved_map: HashMap<(usize, usize), ResolvedSym> = HashMap::new();
    if let Some(tool) = &sym_tool {
        for (obj_path, items) in &queries_by_obj {
            let addrs: Vec<u64> = items.iter().map(|(_, _, a)| *a).collect();
            let results = batch_symbolize(tool, obj_path, &addrs);
            for ((t_idx, f_idx, _), res) in items.iter().zip(results.into_iter()) {
                resolved_map.insert((*t_idx, *f_idx), res);
            }
        }
    }

    let mut summary_lines = vec![
        format!(
            "Crash: {} | App: {} ({}) | OS: {}",
            name,
            app_name.as_deref().unwrap_or("?"),
            bundle_id.as_deref().unwrap_or("?"),
            os_version.as_deref().unwrap_or("?")
        ),
        format!(
            "Exception: {} / {} ({})",
            exception.get("type").and_then(|v| v.as_str()).unwrap_or("?"),
            exception.get("signal").and_then(|v| v.as_str()).unwrap_or("?"),
            exception.get("subtype").and_then(|v| v.as_str()).unwrap_or("")
        ),
    ];
    if !termination.is_null() {
        summary_lines.push(format!(
            "Termination: {} code={} indicator={}",
            termination.get("namespace").and_then(|v| v.as_str()).unwrap_or("?"),
            termination.get("code").map(|v| v.to_string()).unwrap_or_default(),
            termination.get("indicator").and_then(|v| v.as_str()).unwrap_or("")
        ));
    }

    let mut out_threads = Vec::new();
    for &t_idx in &target_threads {
        let th = &threads[t_idx];
        let t_name = th
            .get("name")
            .or_else(|| th.get("queue"))
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
            .unwrap_or_else(|| format!("Thread {t_idx}"));
        let is_fault = faulting_thread == Some(t_idx);
        summary_lines.push(format!(
            "\n--- Thread {t_idx} ({t_name}){} ---",
            if is_fault { " [CRASHED]" } else { "" }
        ));
        let mut out_frames = Vec::new();
        let frames = th
            .get("frames")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        for (f_idx, fr) in frames.iter().enumerate() {
            let img_name = fr
                .get("imageIndex")
                .and_then(|v| v.as_u64())
                .and_then(|i| used_images.get(i as usize))
                .and_then(|im| im.get("name"))
                .and_then(|v| v.as_str())
                .unwrap_or("?")
                .to_string();
            let img_off = fr.get("imageOffset").and_then(|v| v.as_u64()).unwrap_or(0);
            let res = resolved_map.get(&(t_idx, f_idx));
            let symbol = res
                .and_then(|r| r.symbol.clone())
                .or_else(|| fr.get("symbol").and_then(|v| v.as_str()).map(|s| s.to_string()))
                .unwrap_or_else(|| format!("+0x{img_off:x}"));
            let source_file = res
                .and_then(|r| r.file.clone())
                .or_else(|| fr.get("sourceFile").and_then(|v| v.as_str()).map(|s| s.to_string()));
            let source_line = res
                .and_then(|r| r.line)
                .or_else(|| fr.get("sourceLine").and_then(|v| v.as_u64()));

            let loc = match (&source_file, source_line) {
                (Some(f), Some(l)) => format!(" ({f}:{l})"),
                _ => String::new(),
            };
            summary_lines.push(format!("  #{f_idx:<2} {img_name:<24} {symbol}{loc}"));
            out_frames.push(SymbolicatedFrame {
                index: f_idx,
                image: img_name,
                image_offset: img_off,
                symbol,
                source_file,
                source_line,
            });
        }
        out_threads.push(SymbolicatedThread {
            thread_index: t_idx,
            name: t_name,
            triggered: is_fault,
            frames: out_frames,
        });
    }

    Ok(SymbolicatedCrash {
        file: ips_path.display().to_string(),
        name,
        is_jetsam: false,
        bug_type,
        app_name,
        bundle_id,
        timestamp,
        os_version,
        pid,
        exception,
        termination,
        faulting_thread,
        largest_process,
        memory_status,
        symbolizer: sym_tool.map(|p| p.display().to_string()),
        matched_symbols,
        threads: out_threads,
        text_summary: summary_lines.join("\n"),
    })
}
