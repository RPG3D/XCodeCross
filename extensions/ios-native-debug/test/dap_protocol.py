"""Exercise the actual adapter's wire format without USB. Use the NDK python."""
import json
import io
from pathlib import Path
import subprocess
import sys

adapter=Path(__file__).resolve().parents[1]/'adapter'
sys.path.insert(0,str(adapter))
from dap import read_packet

base, root, device_python, binary=sys.argv[1:]
def request(seq, command, **args):
    msg=json.dumps(dict(seq=seq,type='request',command=command,arguments=args)).encode()
    return f'Content-Length: {len(msg)}\r\n\r\n'.encode()+msg

for invalid in ['Content-Length: -1\r\n\r\n','Bad: 1\r\n\r\n']:
    try:
        read_packet(io.BytesIO(invalid.encode()))
    except ValueError:
        continue
    raise AssertionError("Invalid packet was accepted")
data=request(1,'initialize')+request(2,'attach',program=binary,dsym=binary+'.missing.dSYM',bundleId='example.test')
result=subprocess.run([sys.executable,'-I','-B','-u',adapter/'dap.py',base,root,device_python],
                      input=data,capture_output=True,timeout=30,check=True)
f=io.BytesIO(result.stdout)
assert read_packet(f)['body']['supportsFunctionBreakpoints']
fail=read_packet(f)
assert not fail['success'] and 'missing.dSYM' in fail['message'],fail
assert read_packet(f)['event']=='terminated'
assert not f.read()
print('PASS DAP frames and rejected missing symbols before USB')
