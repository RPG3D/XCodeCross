"""Windows-only integration test. One real native process, no USB or app needed."""
import io
import sys
from pathlib import Path
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"adapter"))
from dap import Adapter, USB, read_packet
from engine import Target, bootstrap

base, root, exe = sys.argv[1:]
api = bootstrap(base, root)
engine = Target(api)
client = io.BytesIO()
adapter = Adapter(engine, USB(root, ""), client)
pos = 0
seq = 0


def messages():
    global pos
    buf = io.BytesIO(client.getvalue()[pos:])
    pos = len(client.getvalue())
    events = []
    while packet := read_packet(buf):
        assert packet.get("success", True), packet
        events.append(packet)
    return events


def request(command, **args):
    global seq
    seq += 1
    adapter.request(dict(seq=seq, command=command, arguments=args))
    packets = messages()
    response = next(p for p in packets if p.get("request_seq")==seq)
    return response["body"]


def wait_for(event):
    end = time.monotonic()+15
    while time.monotonic()<end:
        adapter.poll()
        for packet in messages():
            if packet.get("event")==event:
                return packet["body"]
            assert packet.get("event")!="terminated",packet
        time.sleep(0.03)
    raise RuntimeError(f"timeout waiting for {event}, state={adapter.process.GetState()}")


try:
    request("initialize")
    engine.target = engine.debugger.CreateTarget(exe)
    engine.command("process launch --stop-at-entry")
    adapter.process = engine.target.GetProcess()
    result = request("setBreakpoints",source={"path":str(Path(exe).with_suffix(".c"))},breakpoints=[{"line":3}])
    assert result["breakpoints"][0]["verified"],result
    request("configurationDone")
    hit = wait_for("stopped")
    assert hit["reason"]=="breakpoint",hit
    tid=hit["threadId"]
    assert any(t["id"]==tid for t in request("threads")["threads"])
    frame=request("stackTrace",threadId=tid)["stackFrames"][0]
    assert frame["line"]==3 and 'compute' in frame["name"],frame
    scopes=request("scopes",frameId=frame["id"])["scopes"]
    values={}
    for scope in scopes:
        for v in request("variables",variablesReference=scope["variablesReference"])["variables"]:
            values[v["name"]]=v["value"]
    assert values["value"]=="42" and values["n"]=="30",values
    assert request("evaluate",frameId=frame["id"],expression="value")["result"]=="42"
    request("next",threadId=tid)
    step=wait_for("stopped")
    assert step["reason"]=="step",step
    frame=request("stackTrace",threadId=tid)["stackFrames"][0]
    assert frame["line"]==4,frame
    assert request("evaluate",frameId=frame["id"],expression="value")["result"]=="84"
    request("continue",threadId=tid)
    assert wait_for("exited")["exitCode"]==84
    print("PASS: breakpoint line 3, frame, args, local, evaluate, next line 4, value 42 -> 84, exit 84")
finally:
    adapter.finish()
    engine.close()
