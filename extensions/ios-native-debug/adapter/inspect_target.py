import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import bootstrap, location, Target


def inspect(c):
    api = bootstrap(c["base"], c["xcrossRoot"])
    if c["action"] == "symbols":
        from xcross_device.debug_build import make_symbols
        path = Path(c["program"])
        if c.get("dsym") and Path(c["dsym"]).exists():
            raise FileExistsError("符号文件已存在，未覆盖。可用「离线验证断点」检查 UUID。")
        dest = Path(c.get("dsym") or str(path)+".dSYM")
        if dest.suffix.lower() != ".dsym":
            raise ValueError("生成符号时输出必须是 .dSYM 目录。")
        result = make_symbols(path, dest, Path(c["base"])/"bin/dsymutil.exe")
        return dict(result, message="已生成并验证 "+str(dest))
    engine = Target(api)
    try:
        result = engine.load(c)
        bp = engine.breakpoint(c["point"])
        count = bp.GetNumLocations()
        if not count:
            raise ValueError("没有找到断点位置。请检查编译优化、源码映射、.o 文件或匹配的 dSYM。")
        loc = location(bp.GetLocationAtIndex(0).GetAddress())
        message = f'{count} 个位置 · {loc["function"] or c["point"]}'
        if loc["file"] and loc["line"]:
            message += ' · '+engine.local(loc["file"])+':'+str(loc["line"])
        else:
            message += ' · 无源码行号，仅能确认符号'
        return dict(result, locations=count, first=loc, message=message)
    finally:
        engine.close()


if __name__ == "__main__":
    try:
        print(json.dumps(inspect(json.loads(sys.stdin.buffer.readline()))))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}))
        sys.exit(1)
