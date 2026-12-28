#!/usr/bin/env python3
"""
XCodeCross Generic Xcode Project / Workspace AST Loader -> BuildPlan IR (v1.0)

Parses any standard .xcworkspace / .xcodeproj/project.pbxproj (including Xcode 16+
PBXFileSystemSynchronizedRootGroup, multi-target dependencies, .xcconfig inheritance,
conditional build settings, and .xcframework references) into a stable, engine-agnostic
BuildPlan IR JSON document.
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

_PROJ_DIR = Path(__file__).resolve().parent
_TOOLS_DIR = _PROJ_DIR.parent
_PACK_DIR = _TOOLS_DIR / "xcross-pack"
for _p in (str(_TOOLS_DIR), str(_PROJ_DIR), str(_PACK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from openstep_plist import load_plist  # noqa: E402
from xcconfig import BuildSettingsResolver, SettingEntry, entries_from_pbx_dict, parse_xcconfig_file  # noqa: E402
from xcross_core.profile import XcodeProfile, load_profile, normalize_platform_key  # noqa: E402
from xcross_pack import resolve_xcframework_slice  # noqa: E402

COMPILABLE_EXTS = {".c", ".cc", ".cpp", ".cxx", ".m", ".mm", ".s", ".S"}
HEADER_EXTS = {".h", ".hh", ".hpp", ".hxx", ".inl", ".pch"}
LINKABLE_EXTS = {".a", ".dylib", ".tbd", ".framework", ".xcframework"}
SKIP_SYNC_FILES = {".DS_Store", "Info.plist"}

PRODUCT_TYPE_MAP = {
    "com.apple.product-type.application": "application",
    "com.apple.product-type.tool": "tool",
    "com.apple.product-type.library.static": "static_library",
    "com.apple.product-type.library.dynamic": "dynamic_library",
    "com.apple.product-type.framework": "framework",
    "com.apple.product-type.bundle.unit-test": "bundle",
    "com.apple.product-type.metal-library": "metal_library",
}


def resolve_project_from_workspace(ws_path: Path, preferred_name: str | None = None) -> Path:
    data_xml = ws_path / "contents.xcworkspacedata"
    if not data_xml.exists():
        raise FileNotFoundError(f"Missing contents.xcworkspacedata in {ws_path}")
    tree = ET.parse(data_xml)
    candidates: list[Path] = []
    for ref in tree.findall(".//FileRef"):
        loc = ref.attrib.get("location", "")
        if loc.startswith("group:"):
            rel = loc[len("group:") :].replace("\\", "/")
            p = (ws_path.parent / rel).resolve()
            if p.suffix == ".xcodeproj" and p.exists():
                candidates.append(p)
        elif loc.startswith("container:"):
            rel = loc[len("container:") :].replace("\\", "/")
            p = (ws_path.parent / rel).resolve()
            if p.suffix == ".xcodeproj" and p.exists():
                candidates.append(p)
    if not candidates:
        raise FileNotFoundError(f"No .xcodeproj found in workspace {ws_path}")
    if preferred_name:
        for c in candidates:
            if c.stem.lower() == preferred_name.lower():
                return c
    for c in candidates:
        if not c.stem.startswith("Unreal"):
            return c
    return candidates[0]


def resolve_scheme(container_path: Path, scheme_name: str) -> dict[str, str]:
    """Locate <scheme_name>.xcscheme inside .xcodeproj or .xcworkspace to infer target & config."""
    search_dirs = [
        container_path / "xcshareddata" / "xcschemes",
    ]
    user_data = container_path / "xcuserdata"
    if user_data.exists():
        search_dirs.extend(user_data.glob("*.xcuserdatad/xcschemes"))
    for sdir in search_dirs:
        cand = sdir / f"{scheme_name}.xcscheme"
        if cand.exists():
            tree = ET.parse(cand)
            root = tree.getroot()
            out: dict[str, str] = {"scheme": scheme_name}
            ref = root.find(".//BuildActionEntries/BuildActionEntry/BuildableReference")
            if ref is not None:
                if ref.attrib.get("BlueprintName"):
                    out["target"] = ref.attrib["BlueprintName"]
                rc = ref.attrib.get("ReferencedContainer", "")
                if rc.startswith("container:"):
                    out["project_rel"] = rc[len("container:") :]
            launch = root.find(".//LaunchAction")
            if launch is not None and launch.attrib.get("buildConfiguration"):
                out["configuration"] = launch.attrib["buildConfiguration"]
            return out
    return {"scheme": scheme_name, "target": scheme_name}


class PbxProjectGraph:
    def __init__(self, xcodeproj_path: Path) -> None:
        self.xcodeproj = xcodeproj_path.resolve()
        self.pbxproj = self.xcodeproj / "project.pbxproj" if self.xcodeproj.is_dir() else self.xcodeproj
        if self.pbxproj.name == "project.pbxproj":
            self.xcodeproj = self.pbxproj.parent
        self.project_dir = self.xcodeproj.parent
        if not self.pbxproj.exists():
            raise FileNotFoundError(f"project.pbxproj not found: {self.pbxproj}")

        raw = load_plist(self.pbxproj)
        self.root_id: str = raw["rootObject"]
        self.objects: dict[str, dict[str, Any]] = raw["objects"]
        self.project_obj: dict[str, Any] = self.objects[self.root_id]
        self.parent_map: dict[str, str] = {}
        self._build_parent_map()

    def _build_parent_map(self) -> None:
        for oid, obj in self.objects.items():
            isa = obj.get("isa", "")
            if isa in ("PBXGroup", "PBXVariantGroup"):
                for cid in obj.get("children", []):
                    self.parent_map[cid] = oid

    def obj(self, oid: str | None) -> dict[str, Any]:
        if not oid:
            return {}
        return self.objects.get(oid, {})

    def resolve_node_path(
        self,
        oid: str,
        sdk_root: Path | None = None,
        built_products_dir: Path | None = None,
    ) -> Path:
        """Resolve any PBXFileReference / PBXGroup / PBXFileSystemSynchronizedRootGroup to an absolute Path."""
        node = self.obj(oid)
        source_tree = str(node.get("sourceTree") or "<group>")
        rel_path = str(node.get("path") or "").replace("\\", "/")

        if source_tree == "<absolute>":
            return Path(rel_path)
        if source_tree in ("SOURCE_ROOT", "PROJECT_DIR"):
            return (self.project_dir / rel_path).resolve()
        if source_tree == "BUILT_PRODUCTS_DIR":
            base = built_products_dir or (self.project_dir / "build")
            return (base / rel_path).resolve()
        if source_tree == "SDKROOT":
            base = sdk_root or Path(".")
            return (base / rel_path).resolve()
        if source_tree == "DEVELOPER_DIR":
            return Path(rel_path)

        # <group>: walk parent chain
        segments: list[str] = []
        cur: str | None = oid
        base_dir = self.project_dir
        guard = 0
        while cur and guard < 64:
            guard += 1
            cnode = self.obj(cur)
            p = str(cnode.get("path") or "").replace("\\", "/")
            st = str(cnode.get("sourceTree") or "<group>")
            if p:
                segments.append(p)
            if st == "<absolute>":
                base_dir = Path("/")
                break
            if st in ("SOURCE_ROOT", "PROJECT_DIR"):
                base_dir = self.project_dir
                break
            if st == "BUILT_PRODUCTS_DIR":
                base_dir = built_products_dir or (self.project_dir / "build")
                break
            if st == "SDKROOT":
                base_dir = sdk_root or Path(".")
                break
            cur = self.parent_map.get(cur)

        segments.reverse()
        if not segments:
            return base_dir.resolve()
        joined = Path(segments[0])
        for s in segments[1:]:
            joined = joined / s
        if joined.is_absolute():
            return joined
        return (base_dir / joined).resolve()

    def list_targets(self) -> list[dict[str, Any]]:
        out = []
        for tid in self.project_obj.get("targets", []):
            t = self.obj(tid)
            if t:
                out.append({"id": tid, **t})
        return out

    def find_target(self, target_name: str | None = None) -> tuple[str, dict[str, Any]]:
        targets = self.list_targets()
        if not targets:
            raise ValueError(f"No targets found in {self.pbxproj}")
        if target_name:
            for t in targets:
                if t.get("name") == target_name or t.get("productName") == target_name:
                    return t["id"], t
            for t in targets:
                if str(t.get("name", "")).lower() == target_name.lower():
                    return t["id"], t
            names = [t.get("name") for t in targets]
            raise ValueError(f"Target '{target_name}' not found in {self.xcodeproj.name}. Available: {names}")
        # Prefer first application target, then first native target, else first target
        for t in targets:
            if t.get("productType") == "com.apple.product-type.application":
                return t["id"], t
        for t in targets:
            if t.get("isa") == "PBXNativeTarget":
                return t["id"], t
        return targets[0]["id"], targets[0]

    def resolve_dependency_order(self, root_target_id: str) -> list[str]:
        order: list[str] = []
        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(tid: str) -> None:
            if tid in visited or tid in visiting:
                return
            visiting.add(tid)
            t = self.obj(tid)
            for dep_id in t.get("dependencies", []):
                dep = self.obj(dep_id)
                sub_tid = dep.get("target")
                if sub_tid and sub_tid in self.objects:
                    dfs(sub_tid)
            visiting.remove(tid)
            visited.add(tid)
            order.append(tid)

        dfs(root_target_id)
        return order

    def _find_build_config(self, config_list_id: str | None, config_name: str) -> dict[str, Any]:
        cl = self.obj(config_list_id)
        configs = [self.obj(cid) for cid in cl.get("buildConfigurations", [])]
        for c in configs:
            if str(c.get("name", "")).lower() == config_name.lower():
                return c
        default_name = cl.get("defaultConfigurationName")
        for c in configs:
            if default_name and c.get("name") == default_name:
                return c
        return configs[0] if configs else {}

    def _build_settings_for_target(
        self,
        target_obj: dict[str, Any],
        config_name: str,
        profile: XcodeProfile,
        platform_key: str,
        archs: list[str],
        build_dir: Path,
        cli_overrides: dict[str, str],
    ) -> BuildSettingsResolver:
        sdk = profile.sdk_for(platform_key)
        target_name = str(target_obj.get("name", self.xcodeproj.stem))
        product_name = str(target_obj.get("productName") or target_name)
        built_products_dir = (build_dir / "products" / f"{config_name}-{platform_key}").resolve()
        obj_dir = (build_dir / "intermediates" / target_name / config_name).resolve()

        defaults: dict[str, str] = {
            "SRCROOT": str(self.project_dir).replace("\\", "/"),
            "PROJECT_DIR": str(self.project_dir).replace("\\", "/"),
            "PROJECT_NAME": self.xcodeproj.stem,
            "TARGET_NAME": target_name,
            "PRODUCT_NAME": product_name,
            "EXECUTABLE_NAME": product_name,
            "CONFIGURATION": config_name,
            "SDKROOT": str(sdk.path).replace("\\", "/"),
            "PLATFORM_NAME": platform_key,
            "ARCHS": " ".join(archs),
            "ARCHS_STANDARD": "arm64" if platform_key != "macosx" else "arm64 x86_64",
            "CURRENT_ARCH": archs[0] if archs else "arm64",
            "BUILT_PRODUCTS_DIR": str(built_products_dir).replace("\\", "/"),
            "TARGET_BUILD_DIR": str(built_products_dir).replace("\\", "/"),
            "CONFIGURATION_BUILD_DIR": str(built_products_dir).replace("\\", "/"),
            "OBJECT_FILE_DIR": str(obj_dir).replace("\\", "/"),
            "DERIVED_FILE_DIR": str(obj_dir / "derived").replace("\\", "/"),
            "IPHONEOS_DEPLOYMENT_TARGET": "15.0",
            "MACOSX_DEPLOYMENT_TARGET": "13.0",
            "CLANG_ENABLE_OBJC_ARC": "YES",
            "CLANG_CXX_LANGUAGE_STANDARD": "gnu++20",
            "GCC_C_LANGUAGE_STANDARD": "gnu11",
            "ENABLE_HARDENED_RUNTIME": "NO",
            "MARKETING_VERSION": "1.0.0",
            "CURRENT_PROJECT_VERSION": "1",
        }

        proj_cfg = self._find_build_config(self.project_obj.get("buildConfigurationList"), config_name)
        tgt_cfg = self._find_build_config(target_obj.get("buildConfigurationList"), config_name)

        layers: list[list[SettingEntry]] = [entries_from_pbx_dict(defaults)]

        # Project .xcconfig
        if proj_cfg.get("baseConfigurationReference"):
            p_xc = self.resolve_node_path(proj_cfg["baseConfigurationReference"], sdk.path, built_products_dir)
            if p_xc.exists():
                layers.append(parse_xcconfig_file(p_xc))

        # Project buildSettings
        layers.append(entries_from_pbx_dict(proj_cfg.get("buildSettings", {})))

        # Target .xcconfig
        if tgt_cfg.get("baseConfigurationReference"):
            t_xc = self.resolve_node_path(tgt_cfg["baseConfigurationReference"], sdk.path, built_products_dir)
            if t_xc.exists():
                layers.append(parse_xcconfig_file(t_xc))

        # Target buildSettings
        layers.append(entries_from_pbx_dict(tgt_cfg.get("buildSettings", {})))

        # CLI overrides
        if cli_overrides:
            layers.append(entries_from_pbx_dict(cli_overrides))

        ctx = {
            "sdk": sdk.canonical_name or platform_key,
            "arch": archs[0] if archs else "arm64",
            "config": config_name,
            "variant": "normal",
        }
        return BuildSettingsResolver(layers, ctx)

    def _infer_platform(self, target_obj: dict[str, Any], config_name: str, explicit_sdk: str | None) -> str:
        if explicit_sdk:
            return normalize_platform_key(explicit_sdk)
        # Check target + project buildSettings SDKROOT / SUPPORTED_PLATFORMS
        for cl_id in (target_obj.get("buildConfigurationList"), self.project_obj.get("buildConfigurationList")):
            cfg = self._find_build_config(cl_id, config_name)
            bs = cfg.get("buildSettings", {})
            sdkroot = str(bs.get("SDKROOT", "")).lower()
            if "macosx" in sdkroot or sdkroot == "macos":
                return "macosx"
            if "iphonesimulator" in sdkroot:
                return "iphonesimulator"
            if "iphoneos" in sdkroot:
                return "iphoneos"
            plats = str(bs.get("SUPPORTED_PLATFORMS", "")).lower()
            if "macosx" in plats and "iphone" not in plats:
                return "macosx"
        return "iphoneos"

    def _collect_synchronized_groups(
        self,
        target_id: str,
        target_obj: dict[str, Any],
        sdk_root: Path,
        built_products_dir: Path,
    ) -> tuple[list[dict[str, Any]], list[Path], list[Path]]:
        """
        Resolve Xcode 16+ PBXFileSystemSynchronizedRootGroup +
        PBXFileSystemSynchronizedBuildFileExceptionSet!
        Returns (compile_units, resource_paths, link_paths).
        """
        compile_units: list[dict[str, Any]] = []
        resources: list[Path] = []
        link_paths: list[Path] = []

        sync_group_ids = target_obj.get("fileSystemSynchronizedGroups", [])
        if not sync_group_ids:
            return compile_units, resources, link_paths

        for gid in sync_group_ids:
            grp = self.obj(gid)
            if grp.get("isa") != "PBXFileSystemSynchronizedRootGroup":
                continue
            root_path = self.resolve_node_path(gid, sdk_root, built_products_dir)
            if not root_path.exists():
                continue

            excluded: set[str] = set()
            extra_flags: dict[str, str] = {}
            for exc_id in grp.get("exceptions", []):
                exc = self.obj(exc_id)
                if exc.get("isa") != "PBXFileSystemSynchronizedBuildFileExceptionSet":
                    continue
                if exc.get("target") and exc.get("target") != target_id:
                    continue
                for rel in exc.get("membershipExceptions", []):
                    excluded.add(str(rel).replace("\\", "/"))
                for rel, flg in (exc.get("additionalCompilerFlagsByRelativePath") or {}).items():
                    extra_flags[str(rel).replace("\\", "/")] = str(flg)

            for item in sorted(root_path.rglob("*")):
                rel_posix = item.relative_to(root_path).as_posix()
                if rel_posix in excluded or item.name in SKIP_SYNC_FILES:
                    continue
                # Treat .xcframework/.framework/.storyboardc/.xcassets as atomic bundles (don't recurse inside)
                if any(
                    part.endswith((".xcframework", ".framework", ".storyboardc", ".xcassets", ".app", ".bundle"))
                    for part in item.relative_to(root_path).parts[:-1]
                ):
                    continue
                suf = item.suffix.lower()
                if item.is_dir():
                    if suf in (".xcframework", ".framework"):
                        link_paths.append(item)
                    elif suf in (".storyboardc", ".bundle"):
                        resources.append(item)
                    continue

                if suf in COMPILABLE_EXTS:
                    compile_units.append({
                        "file": str(item.resolve()),
                        "compiler_flags": extra_flags.get(rel_posix, ""),
                        "source": "synchronized_group",
                    })
                elif suf in (".a", ".dylib", ".tbd"):
                    link_paths.append(item)
                elif suf in HEADER_EXTS or suf in (".xcconfig", ".entitlements", ".metal"):
                    continue
                else:
                    resources.append(item)

        return compile_units, resources, link_paths

    def _project_header_dirs(self, sdk_root: Path, built_products_dir: Path) -> list[str]:
        cached = getattr(self, "_project_header_dirs_cache", None)
        if cached is not None:
            return cached
        root = self.project_dir.resolve()
        dirs: list[str] = []
        for oid, node in self.objects.items():
            if node.get("isa") != "PBXFileReference":
                continue
            if Path(str(node.get("path") or "")).suffix.lower() not in HEADER_EXTS:
                continue
            try:
                p = self.resolve_node_path(oid, sdk_root, built_products_dir).resolve()
                p.relative_to(root)
            except (OSError, ValueError):
                continue
            if p.parent.is_dir():
                s = str(p.parent)
                if s not in dirs:
                    dirs.append(s)
        self._project_header_dirs_cache = dirs
        return dirs

    def generate_build_plan(
        self,
        target_name: str | None = None,
        configuration: str = "Release",
        sdk: str | None = None,
        archs: list[str] | None = None,
        profile_ref: str | None = None,
        build_dir: Path | None = None,
        cli_overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        profile = load_profile(profile_ref)
        root_tid, root_tobj = self.find_target(target_name)
        platform_key = self._infer_platform(root_tobj, configuration, sdk)
        sdk_meta = profile.sdk_for(platform_key)

        effective_build_dir = (build_dir or (self.project_dir / "build" / f"xcross-{platform_key}-{configuration}")).resolve()
        ordered_tids = self.resolve_dependency_order(root_tid)

        # Map productReference ID -> producing target name & artifact path
        product_ref_to_target: dict[str, dict[str, Any]] = {}
        plan_targets: list[dict[str, Any]] = []

        for tid in ordered_tids:
            tobj = self.obj(tid)
            isa = tobj.get("isa", "")
            tname = str(tobj.get("name", self.xcodeproj.stem))

            # Determine architectures
            req_archs = list(archs) if archs else []
            if not req_archs:
                # Peek build settings to see if ARCHS is explicitly specified
                probe = self._build_settings_for_target(
                    tobj, configuration, profile, platform_key, ["arm64"], effective_build_dir, cli_overrides or {}
                )
                bs_archs = probe.as_list("ARCHS")
                if bs_archs:
                    req_archs = bs_archs
                elif platform_key == "macosx":
                    req_archs = ["arm64"]
                else:
                    req_archs = ["arm64"]

            bs = self._build_settings_for_target(
                tobj, configuration, profile, platform_key, req_archs, effective_build_dir, cli_overrides or {}
            )

            # Handle PBXLegacyTarget (e.g. UE5 or external script target)
            if isa == "PBXLegacyTarget":
                plan_targets.append({
                    "id": tid,
                    "name": tname,
                    "isa": isa,
                    "kind": "legacy",
                    "build_tool_path": str(tobj.get("buildToolPath", "")),
                    "build_arguments_string": str(tobj.get("buildArgumentsString", "")),
                    "build_working_directory": str(tobj.get("buildWorkingDirectory", "")),
                    "settings": bs.snapshot(),
                })
                continue

            if isa == "PBXAggregateTarget":
                plan_targets.append({
                    "id": tid,
                    "name": tname,
                    "isa": isa,
                    "kind": "aggregate",
                    "dependencies": [self.obj(self.obj(d).get("target")).get("name", "") for d in tobj.get("dependencies", [])],
                    "settings": bs.snapshot(),
                })
                continue

            ptype_raw = str(tobj.get("productType", "com.apple.product-type.tool"))
            kind = PRODUCT_TYPE_MAP.get(ptype_raw, "tool")
            product_name = bs.get("PRODUCT_NAME", tname)
            exe_name = bs.get("EXECUTABLE_NAME", product_name)
            built_products_dir = Path(bs.get("BUILT_PRODUCTS_DIR"))

            # Resolve compile units, frameworks, resources, embed phases
            compile_units: list[dict[str, Any]] = []
            seen_compile: set[str] = set()
            system_frameworks: list[str] = []
            system_libs: list[str] = []
            local_libs: list[str] = []
            xcframeworks: list[str] = []
            embed_frameworks: list[str] = []
            resources: list[str] = []
            shell_scripts: list[dict[str, str]] = []
            extra_header_paths: list[str] = []
            extra_framework_paths: list[str] = []
            extra_library_paths: list[str] = []

            def register_link_item(path: Path, fref_id: str | None = None) -> None:
                # Check if this references an in-project sibling target's product!
                if fref_id and fref_id in product_ref_to_target:
                    prod = product_ref_to_target[fref_id]
                    if prod["kind"] == "static_library":
                        local_libs.append(prod["output_path"])
                    elif prod["kind"] == "dynamic_library":
                        local_libs.append(prod["output_path"])
                    elif prod["kind"] == "framework":
                        fw_dir = Path(prod["output_path"])
                        extra_framework_paths.append(str(fw_dir.parent))
                        system_frameworks.append(fw_dir.stem)
                    return

                suf = path.suffix.lower()
                if suf == ".xcframework" and path.exists():
                    xcframeworks.append(str(path))
                    slc, hdrs = resolve_xcframework_slice(path, platform_key, req_archs[0])
                    if hdrs:
                        extra_header_paths.append(str(hdrs))
                    if slc.suffix.lower() == ".a":
                        local_libs.append(str(slc))
                    elif slc.suffix.lower() == ".framework":
                        extra_framework_paths.append(str(slc.parent))
                        system_frameworks.append(slc.stem)
                    elif slc.suffix.lower() == ".dylib":
                        local_libs.append(str(slc))
                elif suf == ".framework":
                    if path.exists() and not str(path).startswith(str(sdk_meta.path)):
                        extra_framework_paths.append(str(path.parent))
                    fw_name = path.stem
                    if fw_name not in system_frameworks:
                        system_frameworks.append(fw_name)
                elif suf in (".tbd", ".dylib"):
                    if path.exists() and not str(path).startswith(str(sdk_meta.path)):
                        local_libs.append(str(path))
                    else:
                        stem = path.stem
                        lib_flag = stem[3:] if stem.startswith("lib") else stem
                        if lib_flag not in system_libs:
                            system_libs.append(lib_flag)
                elif suf == ".a":
                    if path.exists():
                        local_libs.append(str(path))
                    else:
                        stem = path.stem
                        lib_flag = stem[3:] if stem.startswith("lib") else stem
                        if lib_flag not in system_libs:
                            system_libs.append(lib_flag)

            for pid in tobj.get("buildPhases", []):
                phase = self.obj(pid)
                pisa = phase.get("isa", "")
                if pisa == "PBXSourcesBuildPhase":
                    for bfid in phase.get("files", []):
                        bf = self.obj(bfid)
                        fref_id = bf.get("fileRef")
                        if not fref_id:
                            continue
                        fpath = self.resolve_node_path(fref_id, sdk_meta.path, built_products_dir)
                        if fpath.suffix.lower() in COMPILABLE_EXTS:
                            fstr = str(fpath)
                            if fstr not in seen_compile:
                                seen_compile.add(fstr)
                                cflags = str((bf.get("settings") or {}).get("COMPILER_FLAGS", ""))
                                compile_units.append({
                                    "file": fstr,
                                    "compiler_flags": cflags,
                                    "source": "sources_phase",
                                })
                elif pisa == "PBXFrameworksBuildPhase":
                    for bfid in phase.get("files", []):
                        bf = self.obj(bfid)
                        fref_id = bf.get("fileRef")
                        if not fref_id:
                            continue
                        fpath = self.resolve_node_path(fref_id, sdk_meta.path, built_products_dir)
                        register_link_item(fpath, fref_id)
                elif pisa == "PBXResourcesBuildPhase":
                    for bfid in phase.get("files", []):
                        bf = self.obj(bfid)
                        fref_id = bf.get("fileRef")
                        if not fref_id:
                            continue
                        fpath = self.resolve_node_path(fref_id, sdk_meta.path, built_products_dir)
                        if fpath.exists() and str(fpath) not in resources:
                            resources.append(str(fpath))
                elif pisa == "PBXCopyFilesBuildPhase":
                    dst_spec = str(phase.get("dstSubfolderSpec", ""))
                    for bfid in phase.get("files", []):
                        bf = self.obj(bfid)
                        fref_id = bf.get("fileRef")
                        if not fref_id:
                            continue
                        if fref_id in product_ref_to_target:
                            fpath = Path(product_ref_to_target[fref_id]["output_path"])
                        else:
                            fpath = self.resolve_node_path(fref_id, sdk_meta.path, built_products_dir)
                        if dst_spec == "10":  # Frameworks
                            if str(fpath) not in embed_frameworks:
                                embed_frameworks.append(str(fpath))
                        elif dst_spec == "7":  # Resources
                            if fpath.exists() and str(fpath) not in resources:
                                resources.append(str(fpath))
                elif pisa == "PBXShellScriptBuildPhase":
                    shell_scripts.append({
                        "name": str(phase.get("name", "Run Script")),
                        "shell": str(phase.get("shellPath", "/bin/sh")),
                        "script": str(phase.get("shellScript", "")),
                    })

            # Xcode 16+ PBXFileSystemSynchronizedRootGroup
            sync_units, sync_res, sync_links = self._collect_synchronized_groups(
                tid, tobj, sdk_meta.path, built_products_dir
            )
            for u in sync_units:
                if u["file"] not in seen_compile:
                    seen_compile.add(u["file"])
                    compile_units.append(u)
            for r in sync_res:
                if str(r) not in resources:
                    resources.append(str(r))
            for lp in sync_links:
                register_link_item(lp, None)

            # Determine output binary/library path
            if kind == "static_library":
                lib_fname = product_name if product_name.startswith("lib") else f"lib{product_name}"
                if not lib_fname.endswith(".a"):
                    lib_fname += ".a"
                output_path = built_products_dir / lib_fname
            elif kind == "dynamic_library":
                lib_fname = product_name if product_name.startswith("lib") else f"lib{product_name}"
                if not lib_fname.endswith(".dylib"):
                    lib_fname += ".dylib"
                output_path = built_products_dir / lib_fname
            elif kind == "framework":
                output_path = built_products_dir / f"{product_name}.framework"
            elif kind == "application":
                output_path = built_products_dir / exe_name
            else:
                output_path = built_products_dir / exe_name

            # Record product reference for downstream targets
            if tobj.get("productReference"):
                product_ref_to_target[tobj["productReference"]] = {
                    "target_name": tname,
                    "kind": kind,
                    "output_path": str(output_path),
                }

            # Resolve Info.plist & entitlements paths
            def _resolve_proj_rel(val: str) -> str:
                if not val:
                    return ""
                p = Path(val)
                if not p.is_absolute():
                    p = (self.project_dir / p).resolve()
                return str(p) if p.exists() else ""

            info_plist = _resolve_proj_rel(bs.get("INFOPLIST_FILE", ""))
            entitlements = _resolve_proj_rel(bs.get("CODE_SIGN_ENTITLEMENTS", ""))

            # Collect search paths & flags from resolved BuildSettings
            def _clean_paths(raw_list: list[str]) -> list[str]:
                out = []
                for item in raw_list:
                    clean = item.rstrip("/\\")
                    if not clean:
                        continue
                    p = Path(clean)
                    if not p.is_absolute():
                        p = (self.project_dir / p).resolve()
                    s = str(p)
                    if s not in out:
                        out.append(s)
                return out

            header_paths = _clean_paths(bs.as_list("HEADER_SEARCH_PATHS") + bs.as_list("USER_HEADER_SEARCH_PATHS"))
            for hp in self._project_header_dirs(sdk_meta.path, built_products_dir):
                if hp not in header_paths:
                    header_paths.append(hp)
            for ep in extra_header_paths:
                if ep not in header_paths:
                    header_paths.append(ep)
            framework_paths = _clean_paths(bs.as_list("FRAMEWORK_SEARCH_PATHS"))
            for ep in extra_framework_paths:
                if ep not in framework_paths:
                    framework_paths.append(ep)
            library_paths = _clean_paths(bs.as_list("LIBRARY_SEARCH_PATHS"))
            for ep in extra_library_paths:
                if ep not in library_paths:
                    library_paths.append(ep)

            min_os = (
                bs.get("MACOSX_DEPLOYMENT_TARGET", "13.0")
                if platform_key == "macosx"
                else bs.get("IPHONEOS_DEPLOYMENT_TARGET", "15.0")
            )

            plan_targets.append({
                "id": tid,
                "name": tname,
                "isa": isa,
                "kind": kind,
                "product_name": product_name,
                "executable_name": exe_name,
                "bundle_id": bs.get("PRODUCT_BUNDLE_IDENTIFIER", f"com.xcross.{tname.lower()}"),
                "marketing_version": bs.get("MARKETING_VERSION", "1.0.0"),
                "build_number": bs.get("CURRENT_PROJECT_VERSION", "1"),
                "min_os": min_os,
                "archs": req_archs,
                "output_path": str(output_path),
                "built_products_dir": str(built_products_dir),
                "obj_dir": str(Path(bs.get("OBJECT_FILE_DIR"))),
                "compile_units": compile_units,
                "defines": bs.as_list("GCC_PREPROCESSOR_DEFINITIONS"),
                "header_search_paths": header_paths,
                "framework_search_paths": framework_paths,
                "library_search_paths": library_paths,
                "c_std": bs.get("GCC_C_LANGUAGE_STANDARD", "gnu11"),
                "cxx_std": bs.get("CLANG_CXX_LANGUAGE_STANDARD", "gnu++20"),
                "enable_arc": bs.as_bool("CLANG_ENABLE_OBJC_ARC", True),
                "enable_modules": bs.as_bool("CLANG_ENABLE_MODULES", False),
                "debug_info": bs.as_bool("GCC_GENERATE_DEBUGGING_SYMBOLS", configuration.lower() == "debug"),
                "opt_level": bs.get("GCC_OPTIMIZATION_LEVEL", "0" if configuration.lower() == "debug" else "2"),
                "other_cflags": bs.as_list("OTHER_CFLAGS"),
                "other_cxxflags": bs.as_list("OTHER_CPLUSPLUSFLAGS"),
                "other_ldflags": bs.as_list("OTHER_LDFLAGS"),
                "rpaths": bs.as_list("LD_RUNPATH_SEARCH_PATHS"),
                "system_frameworks": system_frameworks,
                "system_libs": system_libs,
                "local_libs": local_libs,
                "xcframeworks": xcframeworks,
                "embed_frameworks": embed_frameworks,
                "resources": resources,
                "info_plist": info_plist,
                "entitlements": entitlements,
                "hardened_runtime": bs.as_bool("ENABLE_HARDENED_RUNTIME", False),
                "icon_file": _resolve_proj_rel(bs.get("XCROSS_ICON_FILE", "")),
                "shell_scripts": shell_scripts,
                "dependencies": [self.obj(self.obj(d).get("target")).get("name", "") for d in tobj.get("dependencies", [])],
            })

        return {
            "schema_version": "1.0",
            "project": str(self.xcodeproj),
            "project_dir": str(self.project_dir),
            "configuration": configuration,
            "platform": platform_key,
            "profile": {
                "name": profile.name,
                "ref": str(profile.source) if profile.source else profile.name,
                "xcode_version": profile.xcode_version,
                "xcode_build": profile.xcode_build,
                "sdk_path": str(sdk_meta.path),
                "sdk_version": sdk_meta.version,
                "darwin_rt_dir": str(profile.darwin_rt_dir),
            },
            "build_dir": str(effective_build_dir),
            "root_target": root_tobj.get("name", self.xcodeproj.stem),
            "targets": plan_targets,
        }


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Parse an Xcode project/workspace into BuildPlan IR JSON")
    ap.add_argument("-project", "--project", type=Path, default=None)
    ap.add_argument("-workspace", "--workspace", type=Path, default=None)
    ap.add_argument("-scheme", "--scheme", default=None)
    ap.add_argument("-target", "--target", default=None)
    ap.add_argument("-configuration", "--configuration", default="Release")
    ap.add_argument("-sdk", "--sdk", default=None)
    ap.add_argument("-arch", "--arch", action="append", default=[])
    ap.add_argument("--profile", default=None)
    ap.add_argument("--build-dir", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    proj = args.project
    target = args.target
    config = args.configuration
    if args.workspace and not proj:
        if args.scheme:
            si = resolve_scheme(args.workspace, args.scheme)
            target = target or si.get("target")
            if si.get("project_rel"):
                cand = (args.workspace.parent / si["project_rel"]).resolve()
                if cand.exists():
                    proj = cand
        if not proj:
            proj = resolve_project_from_workspace(args.workspace, target)
    elif proj and args.scheme and not target:
        si = resolve_scheme(proj, args.scheme)
        target = si.get("target")

    if not proj:
        print("[FAIL] Provide -project or -workspace", file=sys.stderr)
        return 1

    graph = PbxProjectGraph(proj)
    plan = graph.generate_build_plan(
        target_name=target,
        configuration=config,
        sdk=args.sdk,
        archs=args.arch or None,
        profile_ref=args.profile,
        build_dir=args.build_dir,
    )
    txt = json.dumps(plan, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(txt + "\n", encoding="utf-8")
        print(f"[OK] Wrote BuildPlan IR: {args.out}")
    else:
        print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
