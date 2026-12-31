"""Native debugging primitives. No engine-specific paths or app IDs here."""
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys


def bootstrap(base, root):
    llvm = Path(base)
    lib = llvm / "bin/liblldb.dll"
    packages = llvm / f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    if not (packages / "lldb/__init__.py").is_file():
        raise RuntimeError("NDK 缺少匹配的 LLDB Python 绑定。请选用 Windows NDK r29。")
    sys.path.insert(0, str(packages))
    sys.path.insert(0, str(Path(root) / "tools/xcross-deploy"))
    # On Windows the NDK provides PyInit__lldb in liblldb.dll, not a .pyd.
    global dll_dir
    dll_dir = os.add_dll_directory(str(lib.parent))
    loader = importlib.machinery.ExtensionFileLoader("_lldb", str(lib))
    spec = importlib.util.spec_from_loader("_lldb", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    sys.modules["_lldb"] = mod
    import lldb
    return lldb


def source_path(spec):
    return os.path.join(spec.GetDirectory() or "", spec.GetFilename() or "").replace("\\", "/")


def location(addr):
    line = addr.GetLineEntry()
    return dict(file=source_path(line.GetFileSpec()), line=line.GetLine(),
                function=addr.GetFunction().GetName() or addr.GetSymbol().GetName(),
                uuid=addr.GetModule().GetUUIDString())


def normalized(uid):
    return (uid or "").replace("-", "").lower()


class Target:
    def __init__(self, lldb):
        self.api = lldb
        self.debugger = lldb.SBDebugger.Create(False)
        self.debugger.SetAsync(False)
        self.target = None
        self.paths = []

    def close(self):
        if self.debugger:
            self.api.SBDebugger.Destroy(self.debugger)
            self.debugger = None

    def command(self, text):
        result = self.api.SBCommandReturnObject()
        self.debugger.GetCommandInterpreter().HandleCommand(text, result)
        if not result.Succeeded():
            raise RuntimeError(result.GetError() or "LLDB command failed")
        return result.GetOutput() or ""

    def load(self, cfg):
        from xcross_device.debug_package import validate_symbols
        from xcross_device.native_lldb import DebugTarget
        binary = Path(cfg["program"]).resolve(strict=True)
        info = validate_symbols(binary, Path(cfg["dsym"]) if cfg.get("dsym") else None)
        self.uuid = info["uuid"]
        paths = {k.replace("\\", "/"): Path(v) for k, v in cfg.get("sourceMap", {}).items()}
        desc = DebugTarget(binary=binary,
                           dwarf=Path(info["dwarf"]) if info.get("dwarf") else None,
                           device_support=Path(cfg["deviceSupport"]) if cfg.get("deviceSupport") else None,
                           source_map=paths)
        for command in desc.setup():
            self.command(command)
        self.target = self.debugger.GetSelectedTarget()
        self.module = self.target.GetModuleAtIndex(0)
        if not self.target.IsValid() or normalized(self.module.GetUUIDString()) != normalized(self.uuid):
            raise ValueError("本地主程序和 LLDB 载入的 UUID 不一致。")
        self.paths = [(k.rstrip("/"), v.as_posix().rstrip("/")) for k,v in paths.items()]
        return info

    def local(self, path):
        for old, new in sorted(self.paths, key=lambda x:-len(x[0])):
            if path.startswith(old+"/"):
                return new + path[len(old):]
        return path

    def breakpoint(self, point):
        from xcross_device.native_lldb import breakpoint_command
        count = self.target.GetNumBreakpoints()
        self.command(breakpoint_command(point))
        if self.target.GetNumBreakpoints() != count + 1:
            raise RuntimeError("LLDB 没有创建断点")
        return self.target.GetBreakpointAtIndex(count)
