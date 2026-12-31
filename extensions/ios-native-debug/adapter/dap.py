"""Debug Adapter Protocol on stdin/stdout, one NDK LLDB instance per session."""
import itertools
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import Target, bootstrap, source_path, normalized


def read_packet(stream):
    size = None
    while True:
        line = stream.readline(8193)
        if not line:
            return None
        if len(line) > 8192:
            raise ValueError("Oversized header")
        if line in (b"\r\n", b"\n"):
            break
        k, _, v = line.partition(b":")
        if k.lower() == b"content-length":
            size = int(v)
    if size is None or not 0 < size <= 16 * 1024 * 1024:
        raise ValueError("Invalid content length")
    buf = bytearray()
    while len(buf) < size:
        part = stream.read(size-len(buf))
        if not part:
            raise EOFError()
        buf.extend(part)
    return json.loads(buf)


def read_loop(stream, inbox):
    try:
        while True:
            request = read_packet(stream)
            if request is None:
                break
            inbox.put(request)
    finally:
        inbox.put(None)


class USB:
    def __init__(self, root, python):
        self.python = python
        self.root = root
        self.child = None

    def start(self, cfg):
        args = {k: cfg.get(k) for k in ("request", "bundleId", "udid", "launchArgs")}
        args.update(xcrossRoot=self.root, action="session")
        self.child = subprocess.Popen(
            [self.python, "-I", "-u", "-B", str(Path(__file__).with_name("bridge.py"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.child.stdin.write(json.dumps(args).encode()+b"\n")
        self.child.stdin.flush()
        ready = queue.Queue()
        threading.Thread(target=lambda: ready.put(self.child.stdout.readline()), daemon=True).start()
        try:
            line = ready.get(timeout=75)
        except queue.Empty:
            raise TimeoutError("等待 USB 调试服务超时，请检查设备解锁、开发者模式和开发者镜像。")
        if not line:
            raise RuntimeError("设备桥提前退出，请检查 iosNative.python。")
        result = json.loads(line)
        if result.get("error"):
            raise RuntimeError(result["error"])
        return result

    def close(self, detached):
        if not self.child:
            return
        if self.child.poll() is None:
            try:
                if detached:
                    self.child.stdin.write(b"detach\n")
                self.child.stdin.close()
            except OSError:
                pass
            try:
                self.child.wait(5)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        self.child.stdout.close()
        self.child = None


class Adapter:
    def __init__(self, engine, bridge, stream):
        self.engine, self.usb, self.stream = engine, bridge, stream
        self.api = engine.api
        self.seq = itertools.count(1)
        self.next_handle = itertools.count(1)
        self.groups = {}
        self.handles = {}
        self.process = None
        self.running = False
        self.finished = False
        self.stop_entry = False
        self.pausing = False
        self.last_stop = None

    def send(self, **msg):
        raw = json.dumps(dict(seq=next(self.seq), **msg), ensure_ascii=False).encode("utf-8")
        self.stream.write(f"Content-Length: {len(raw)}\r\n\r\n".encode()+raw)
        self.stream.flush()

    def event(self, event, **body):
        self.send(type="event", event=event, body=body)

    def reply(self, req, body=None, error=None):
        self.send(type="response", request_seq=req["seq"], command=req["command"],
                  success=error is None, body=body or {}, **({"message":error} if error else {}))

    def remember(self, obj):
        ref = next(self.next_handle)
        self.handles[ref] = obj
        return ref

    def get(self, key):
        if key not in self.handles:
            raise ValueError("当前帧已失效，请在暂停后重新选择。")
        return self.handles[key]

    def connect(self, cfg):
        from xcross_device.native_lldb import _quote
        remote = self.usb.start(cfg)
        target = self.engine.target
        exe = remote["remote"]
        if cfg.get("frameworks"):
            path = exe.rsplit("/",1)[0]+"/Frameworks"
            self.engine.command("target modules search-paths add "+_quote(path)+" "+_quote(Path(cfg["frameworks"])))
        self.engine.module.SetPlatformFileSpec(self.api.SBFileSpec(exe))
        debugger = self.engine.debugger
        debugger.SetAsync(True)
        try:
            port = int(remote["port"])
            if not 0 < port < 65536:
                raise ValueError("Invalid debugserver port")
            self.engine.command(f"process connect --plugin gdb-remote connect://127.0.0.1:{port}")
        finally:
            debugger.SetAsync(False)
        self.process = target.GetProcess()
        self.engine.command("process attach --pid "+str(int(remote["pid"])))
        self.process = target.GetProcess()
        if self.process.GetProcessID() != remote["pid"] or not self.process.is_alive:
            raise RuntimeError("LLDB 未能附加到所选进程。")
        if self.process.GetState() != self.api.eStateStopped:
            raise RuntimeError("进程未停在可设置断点的状态。")
        main = target.GetModuleAtIndex(0)
        if (normalized(main.GetUUIDString()) != normalized(self.engine.uuid) or
                main.GetObjectFileHeaderAddress().GetLoadAddress(target) == self.api.LLDB_INVALID_ADDRESS):
            raise RuntimeError("设备主程序未加载或与本地主程序 UUID 不匹配。请检查安装包和符号。")
        debugger.SetAsync(True)

    def set_breakpoints(self, group, entries):
        t = self.engine.target
        for bp in self.groups.pop(group, []):
            t.BreakpointDelete(bp.GetID())
        self.groups[group] = []
        result = []
        for entry in entries:
            try:
                point = (group + ":" + str(int(entry["line"]))) if group else entry["name"]
                bp = self.engine.breakpoint(point)
                self.groups[group].append(bp)
                if entry.get("condition"):
                    bp.SetCondition(entry["condition"])
                item = {"id":bp.GetID(), "verified":bool(bp.GetNumLocations())}
                if not item["verified"]:
                    item["message"] = "没有匹配位置，请检查源码映射和调试信息。"
                elif group:
                    actual = bp.GetLocationAtIndex(0).GetAddress().GetLineEntry().GetLine()
                    item["line"] = actual or entry["line"]
                result.append(item)
            except Exception as exc:
                result.append({"verified":False, "message":str(exc)})
        return {"breakpoints":result}

    def thread(self, tid):
        thread = self.process.GetThreadByID(tid)
        if not thread.IsValid():
            raise ValueError("线程已退出。")
        return thread

    def stack(self, args):
        thread = self.thread(args["threadId"])
        start = max(0, args.get("startFrame",0))
        total = thread.GetNumFrames()
        frames = []
        for i in range(start, min(total,start+(args.get("levels") or total))):
            frame = thread.GetFrameAtIndex(i)
            ref = self.remember(frame)
            addr = hex(frame.GetPC())
            module = frame.GetModule().GetFileSpec().GetFilename() or ""
            name = frame.GetDisplayFunctionName() or frame.GetFunctionName() or addr
            line = frame.GetLineEntry()
            item = dict(id=ref, name=f"{module}!{name}", line=0, column=0, instructionPointerReference=addr)
            if line.IsValid():
                spec = line.GetFileSpec()
                item.update(source=dict(name=spec.GetFilename(),path=self.engine.local(source_path(spec))),
                            line=line.GetLine(), column=max(1,line.GetColumn()))
            frames.append(item)
        return dict(stackFrames=frames,totalFrames=total)

    def value(self, value):
        text = value.GetValue() or value.GetSummary()
        children = value.MightHaveChildren()
        if not text:
            text = value.GetError().GetCString() or ("{…}" if children else "<不可用>")
        return {"name":value.GetName() or "", "value":str(text)[:4096],
                "type":value.GetTypeName() or "", "variablesReference":self.remember(value) if children else 0}

    def variables(self, args):
        obj = self.get(args["variablesReference"])
        if isinstance(obj,self.api.SBValueList):
            count, at = obj.GetSize(), obj.GetValueAtIndex
        else:
            count, at = obj.GetNumChildren(), obj.GetChildAtIndex
        start = max(0,args.get("start",0))
        end = min(count,start+min(1000,args.get("count") or 200))
        values = [self.value(at(i)) for i in range(start,end)]
        if end < count and not args.get("count"):
            values.append(dict(name="…",value=f"还有 {count-end} 项，使用监视表达式查看",variablesReference=0))
        return {"variables":values}

    def evaluate(self,args):
        frame = (self.get(args["frameId"]) if args.get("frameId") else
                 self.process.GetSelectedThread().GetSelectedFrame())
        expr = args["expression"].strip()
        if not expr:
            raise ValueError("表达式为空")
        val = frame.GetValueForVariablePath(expr)
        if not val.IsValid() or val.GetError().Fail():
            opts = self.api.SBExpressionOptions()
            opts.SetTimeoutInMicroSeconds(2000000)
            opts.SetIgnoreBreakpoints(True)
            if args.get("context") != "repl":
                opts.SetAllowJIT(False)
            val = frame.EvaluateExpression(expr,opts)
        if not val.IsValid() or val.GetError().Fail():
            raise ValueError(val.GetError().GetCString() or "无法求值")
        result = self.value(val)
        return dict(result=result["value"],type=result["type"],variablesReference=result["variablesReference"])

    def stopped(self, entry=False):
        api = self.api
        reasons = {api.eStopReasonBreakpoint:"breakpoint",api.eStopReasonWatchpoint:"data breakpoint",
                   api.eStopReasonException:"exception",api.eStopReasonSignal:"exception",
                   api.eStopReasonTrace:"step",api.eStopReasonPlanComplete:"step"}
        thread = self.process.GetSelectedThread()
        if not entry:
            for current in self.process:
                if current.GetStopReason() in reasons:
                    thread = current
                    break
        reason = "entry" if entry else ("pause" if self.pausing else reasons.get(thread.GetStopReason(),"pause"))
        self.pausing = self.running = False
        self.handles.clear()
        self.last_stop = self.process.GetStopID()
        info = dict(reason=reason,threadId=thread.GetThreadID(),allThreadsStopped=True)
        if reason=="breakpoint" and thread.GetStopReasonDataCount():
            info["hitBreakpointIds"]=[thread.GetStopReasonDataAtIndex(0)]
        if reason=="exception":
            info["description"]=thread.GetStopDescription(256) or "Exception"
        self.event("stopped",**info)

    def resume(self, cmd, tid=None):
        self.last_stop = self.process.GetStopID()
        self.engine.debugger.SetAsync(True)
        if cmd=="continue":
            err=self.process.Continue()
            if err.Fail():
                raise RuntimeError(str(err))
        else:
            thread=self.thread(tid)
            {"next":thread.StepOver,"stepIn":thread.StepInto,"stepOut":thread.StepOut}[cmd]()
        self.handles.clear()
        self.running=True

    def request(self, req):
        cmd, args = req["command"], req.get("arguments") or {}
        body = {}
        if cmd=="initialize":
            body = dict(supportsConfigurationDoneRequest=True, supportsFunctionBreakpoints=True,
                        supportsConditionalBreakpoints=True,supportsEvaluateForHovers=True,
                        supportsTerminateRequest=False,supportTerminateDebuggee=False)
        elif cmd in ("launch","attach"):
            self.stop_entry = args.get("stopOnEntry",False)
            self.engine.load(args)
            self.connect(dict(args, request=cmd))
            self.event("output",category="console",output=f'已附加到 {args["bundleId"]} · PID {self.process.GetProcessID()} · {self.engine.uuid}\n')
            self.event("initialized")
        elif cmd=="disconnect":
            self.finish(req)
            return
        elif cmd=="setExceptionBreakpoints":
            pass
        elif not self.process:
            raise RuntimeError("未连接调试目标")
        elif cmd=="configurationDone":
            if self.stop_entry:
                self.reply(req)
                self.stopped(entry=True)
                return
            self.resume("continue")
        elif cmd=="setBreakpoints":
            body=self.set_breakpoints(args["source"]["path"],args.get("breakpoints",[]))
        elif cmd=="setFunctionBreakpoints":
            body=self.set_breakpoints(None,args.get("breakpoints",[]))
        elif cmd=="threads":
            body={"threads":[{"id":t.GetThreadID(),"name":t.GetName() or f"Thread {t.GetIndexID()}"} for t in self.process]}
        elif cmd=="pause":
            self.pausing=True
            err=self.process.Stop()
            if err.Fail():
                self.pausing=False
                raise RuntimeError(str(err))
        elif cmd in ("continue","next","stepIn","stepOut"):
            self.resume(cmd,args.get("threadId"))
            if cmd=="continue":
                body={"allThreadsContinued":True}
        elif cmd=="stackTrace":
            body=self.stack(args)
        elif cmd=="scopes":
            frame=self.get(args["frameId"])
            body={"scopes":[
                dict(name=name,expensive=False,variablesReference=self.remember(frame.GetVariables(*flags)))
                for name,flags in (("局部变量",(False,True,False,True)),("参数",(True,False,False,True)))]}
        elif cmd=="variables":
            body=self.variables(args)
        elif cmd=="evaluate":
            body=self.evaluate(args)
        else:
            raise ValueError("不支持的调试操作: "+cmd)
        self.reply(req,body)

    def poll(self):
        if not self.process or self.finished:
            return
        if self.usb.child and self.usb.child.poll() is not None:
            self.event("output",category="stderr",output="USB 连接已结束。\n")
            self.finish()
            return
        api=self.api
        evt=api.SBEvent()
        listener=self.engine.debugger.GetListener()
        while listener.GetNextEvent(evt):
            pass
        state=self.process.GetState()
        if state in (api.eStateExited,api.eStateDetached,api.eStateInvalid):
            if state==api.eStateExited:
                self.event("exited",exitCode=self.process.GetExitStatus())
            self.finish()
        elif self.running and state in (api.eStateStopped,api.eStateCrashed) and (self.pausing or self.last_stop!=self.process.GetStopID()):
            self.stopped()

    def finish(self, disconnect=None):
        if self.finished:
            return
        self.finished=True
        detached=False
        try:
            if self.process and self.process.GetState() in (self.api.eStateRunning,self.api.eStateStopped,
                                                             self.api.eStateStepping,self.api.eStateCrashed):
                self.engine.debugger.SetAsync(False)
                err=self.process.Detach()
                detached=err.Success()
                if not detached:
                    self.event("output",category="stderr",output="LLDB 分离失败: "+str(err)+"\n")
        finally:
            self.usb.close(detached)
            if disconnect is not None:
                self.reply(disconnect)
            self.event("terminated")

    def serve(self, inbox):
        while not self.finished:
            try:
                req=inbox.get(timeout=0.08)
            except queue.Empty:
                self.poll()
                continue
            if req is None:
                break
            try:
                self.request(req)
            except Exception as exc:
                self.reply(req,error=str(exc))
                if req["command"] in ("launch","attach"):
                    self.finish()
            self.poll()


def main():
    base,root,python=sys.argv[1:]
    # LLDB may write diagnostics to fd 1. Keep the DAP channel protocol-only.
    wire=os.fdopen(os.dup(1),"wb",buffering=0)
    os.dup2(2,1)
    engine=Target(bootstrap(base,root))
    adapter=Adapter(engine, USB(root,python),wire)
    inbox=queue.Queue()
    threading.Thread(target=read_loop,args=(sys.stdin.buffer.raw,inbox),daemon=True).start()
    try:
        adapter.serve(inbox)
    finally:
        try:
            adapter.finish()
        finally:
            engine.close()


if __name__=="__main__":
    main()
