"""Local, evidence-only WAV render audit. No network or audio writes."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys

VERSION = "0.1.0"
SCHEMA = "mix-proof-audit/1"
CHUNK_FRAMES = 4096

class AuditError(Exception):
    pass

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def db(value, amplitude=True):
    return (20 if amplitude else 10) * math.log10(value) if value > 0 else None

def parse_wave(f):
    """Strict ordinary little-endian RIFF/WAVE, single fmt/data chunks."""
    header = f.read(12)
    if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
        raise AuditError("supported input is little-endian RIFF/WAVE, not RF64 or compressed audio")
    end = struct.unpack_from("<I", header, 4)[0] + 8
    size = os.fstat(f.fileno()).st_size
    if end != size:
        raise AuditError("RIFF size does not match file size")
    fmt = data = None
    while f.tell() < end:
        raw = f.read(8)
        if len(raw) != 8:
            raise AuditError("truncated chunk header")
        tag, n = struct.unpack("<4sI", raw)
        pos = f.tell()
        if pos + n + (n & 1) > end:
            raise AuditError("truncated RIFF chunk")
        if tag == b"fmt ":
            if fmt is not None or not 16 <= n <= 4096:
                raise AuditError("invalid or duplicate fmt chunk")
            fmt = f.read(n)
        elif tag == b"data":
            if data is not None:
                raise AuditError("multiple data chunks not supported")
            data = (pos, n)
        f.seek(pos+n+(n & 1))
    if fmt is None or data is None:
        raise AuditError("missing fmt or data chunk")
    code, channels, rate, byte_rate, align, bits = struct.unpack_from("<HHIIHH", fmt)
    if code == 0xfffe:
        if len(fmt) < 40 or struct.unpack_from("<H", fmt, 16)[0] < 22:
            raise AuditError("incomplete WAVE extensible format")
        valid = struct.unpack_from("<H", fmt, 18)[0]
        guid = fmt[24:40]
        if guid[4:] != bytes.fromhex("00001000800000aa00389b71") or valid != bits:
            raise AuditError("unsupported extensible subtype or valid-bit count")
        code = struct.unpack_from("<I", guid)[0]
    if code == 1 and bits in (8, 16, 24, 32):
        kind = "pcm"
    elif code == 3 and bits in (32, 64):
        kind = "float"
    else:
        raise AuditError("unsupported WAV encoding")
    if not (1 <= channels <= 64 and 1 <= rate <= 768000):
        raise AuditError("invalid channel count or sample rate")
    if align != channels * (bits//8) or byte_rate != rate * align or data[1] % align:
        raise AuditError("invalid block alignment, byte rate, or partial frame")
    frames = data[1]//align
    if frames == 0:
        raise AuditError("empty audio data")
    return dict(encoding=kind, bits=bits, channels=channels, sample_rate=rate,
                frames=frames, block_align=align, data_offset=data[0])

def decode(raw, kind, bits):
    """Yield normalized sample values and rail flags (PCM endpoint or float |x|>=1)."""
    if kind == "float":
        for (x,) in struct.iter_unpack("<f" if bits==32 else "<d", raw):
            if not math.isfinite(x):
                raise AuditError("non-finite float sample")
            yield x, abs(x) >= 1.0
    elif bits == 8:
        for x in raw:
            yield (x-128)/128, x in (0,255)
    elif bits == 24:
        for i in range(0,len(raw),3):
            x = int.from_bytes(raw[i:i+3],"little",signed=True)
            yield x/8388608, x in (-8388608,8388607)
    else:
        limit = 2**(bits-1)
        for (x,) in struct.iter_unpack("<h" if bits==16 else "<i", raw):
            yield x/limit, x in (-limit, limit-1)

class Stats:
    def __init__(self, channels):
        self.c = channels
        self.n = self.rail_samples = self.rail_frames = 0
        self.sq = [0.0]*channels
        self.peak = [0.0]*channels
        # Online centered moments avoid cancellation with large DC offsets.
        self.mean_l = self.mean_r = 0.0
        self.m2_l = self.m2_r = self.cov = 0.0
        self.mono_sq = 0.0

    def add(self, frame):
        self.n += 1
        clipped = False
        vals = []
        for j,(x,rail) in enumerate(frame):
            vals.append(x)
            self.sq[j] += x*x
            self.peak[j] = max(self.peak[j], abs(x))
            self.rail_samples += int(rail)
            clipped |= rail
        self.rail_frames += int(clipped)
        if self.c == 2:
            l,r = vals
            dl,dr = l-self.mean_l,r-self.mean_r
            self.mean_l += dl/self.n
            self.mean_r += dr/self.n
            self.m2_l += dl*(l-self.mean_l)
            self.m2_r += dr*(r-self.mean_r)
            self.cov += dl*(r-self.mean_r)
            # Fold in time domain: do not subtract almost equal stereo energies.
            mono = 0.5*l+0.5*r
            self.mono_sq += mono*mono

    def result(self):
        if not self.n:
            return None
        rms = math.sqrt(sum(self.sq)/(self.n*self.c))
        peak = max(self.peak)
        corr = mono_delta = None
        if self.c == 2:
            # Pearson correlation with DC removed; fold energy uses actual signal.
            va = max(0,self.m2_l)
            vb = max(0,self.m2_r)
            if va > 0 and vb > 0:
                corr = max(-1,min(1,self.cov/math.sqrt(va)/math.sqrt(vb)))
            stereo_ms = sum(self.sq)/(2*self.n)
            mono_ms = self.mono_sq/self.n
            mono_delta = db(mono_ms/stereo_ms,False) if stereo_ms else None
        return dict(frames=self.n, sample_peak_dbfs=db(peak), rms_dbfs=db(rms),
                    channel_peak_dbfs=[db(p) for p in self.peak],
                    full_scale_samples=self.rail_samples, full_scale_frames=self.rail_frames,
                    stereo_pearson_correlation=corr, mono_fold_rms_delta_db=mono_delta)

def parse_section(s):
    try:
        name, interval = s.split("=",1)
        start,end = map(float,interval.split(":",1))
        if not name or not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
            raise ValueError
        return name,start,end
    except ValueError:
        raise argparse.ArgumentTypeError("section must be NAME=START:END in seconds, with 0<=start<end")

def resolve_sections(sections, rate, frames):
    resolved = {}
    for name,start,end in sections:
        a,b = round(start*rate),round(end*rate)
        if name in resolved or not 0<=a<b<=frames:
            raise AuditError("duplicate section name or section outside available frames")
        resolved[name] = (a,b)
    return resolved

def loudness(path, ffmpeg):
    # Local executable only. A lack of readings is explicit, never invented.
    exe = shutil.which(ffmpeg) if ffmpeg else shutil.which("ffmpeg")
    if not exe:
        return {"status":"unavailable","reason":"ffmpeg not found"}
    cmd = [exe,"-nostdin","-hide_banner","-nostats","-threads","1","-filter_threads","1",
           "-i",str(Path(path).resolve()),"-map","0:a:0","-af",
           "loudnorm=I=-23:TP=-1:LRA=7:print_format=json","-f","null","-"]
    try:
        ver = subprocess.run([exe,"-version"],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=10,check=False)
        version = re.search(r"^ffmpeg version (\S+)", ver.stdout)
        run = subprocess.run(cmd,capture_output=True,text=True,encoding="utf-8",errors="replace",
                             timeout=300,check=False)
        found = re.findall(r'\{\s*"input_i"\s*:.*?\}',run.stderr,re.S)
        if run.returncode != 0 or not found:
            return {"status":"unavailable","reason":"ffmpeg loudnorm failed"}
        obj = json.loads(found[-1])
        def finite(key):
            x = float(obj[key])
            return x if math.isfinite(x) else None
        return {"status":"measured","method":"ffmpeg loudnorm input readings","ffmpeg_version":version.group(1) if version else None,
                "integrated_lufs":finite("input_i"),"true_peak_dbtp":finite("input_tp"),
                "loudness_range_lu":finite("input_lra")}
    except (OSError,subprocess.TimeoutExpired,ValueError,KeyError):
        return {"status":"unavailable","reason":"ffmpeg loudnorm unavailable or invalid output"}

def audit(path, sections=(), ffmpeg=None, no_loudness=False):
    path = Path(path)
    before = path.stat()
    digest = sha256(path)
    with path.open("rb") as f:
        fmt = parse_wave(f)
        n,c = fmt["frames"],fmt["channels"]
        spans = resolve_sections(sections,fmt["sample_rate"],n)
        totals = Stats(c)
        accum = {name:Stats(c) for name in spans}
        f.seek(fmt["data_offset"])
        i=0
        while i<n:
            take = min(CHUNK_FRAMES,n-i)
            raw=f.read(take*fmt["block_align"])
            if len(raw)!=take*fmt["block_align"]:
                raise AuditError("audio data truncated during read")
            it=iter(decode(raw,fmt["encoding"],fmt["bits"]))
            for _ in range(take):
                frame=tuple(next(it) for _ in range(c))
                totals.add(frame)
                for name,(a,b) in spans.items():
                    if a<=i<b:
                        accum[name].add(frame)
                i+=1
    meter = {"status":"skipped"} if no_loudness else loudness(path,ffmpeg)
    after = path.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns) or sha256(path)!=digest:
        raise AuditError("source changed during audit; results discarded")
    info = {k:v for k,v in fmt.items() if k not in ("block_align","data_offset")}
    info["duration_seconds"] = n/fmt["sample_rate"]
    return {"schema":SCHEMA,"tool_version":VERSION,"status":"measured_only","listening_status":"NOT_HEARD",
            "source_sha256":digest,"source_bytes":before.st_size,"format":info,
            "measurements":totals.result(),"loudness":meter,
            "sections":{name:{"start_frame":a,"end_frame_exclusive":b,**accum[name].result()} for name,(a,b) in spans.items()}}

def compare(a,b):
    keys=("frames","sample_rate","channels")
    equal={k:a["format"][k]==b["format"][k] for k in keys}
    def delta(x,y):
        return y-x if x is not None and y is not None else None
    def stats_delta(x,y):
        return {k+"_delta":delta(x[k],y[k]) for k in ("rms_dbfs","sample_peak_dbfs","stereo_pearson_correlation","mono_fold_rms_delta_db")}
    result={"format_matches":equal,"same_file_bytes":a["source_sha256"]==b["source_sha256"],
            "whole_file":stats_delta(a["measurements"],b["measurements"]),
            "sections":{},"alignment_status":"NOT_VERIFIED","interpretation":"Differences are B minus A; matching duration is not proof of musical alignment."}
    if all(equal.values()):
        for name,x in a["sections"].items():
            y=b["sections"].get(name)
            if y and (x["start_frame"],x["end_frame_exclusive"])==(y["start_frame"],y["end_frame_exclusive"]):
                result["sections"][name]=stats_delta(x,y)
    for key in ("integrated_lufs","true_peak_dbtp"):
        result["whole_file"][key+"_delta"]=delta(a["loudness"].get(key),b["loudness"].get(key))
    return result

def checks(report,args):
    fmt=report["format"]
    results={}
    for key,want in (("frames",args.expect_frames),("sample_rate",args.expect_rate),("channels",args.expect_channels)):
        if want is not None:
            results[key]={"expected":want,"actual":fmt[key],"pass":fmt[key]==want}
    if args.no_full_scale:
        count=report["measurements"]["full_scale_frames"]
        results["no_full_scale"]={"actual":count,"pass":count==0}
    return results

def cli(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path)
    p.add_argument("--compare",type=Path,metavar="B")
    p.add_argument("--section",action="append",type=parse_section,default=[])
    p.add_argument("--ffmpeg",help="path to installed ffmpeg executable")
    p.add_argument("--no-loudness",action="store_true")
    p.add_argument("--expect-frames",type=int)
    p.add_argument("--expect-rate",type=int)
    p.add_argument("--expect-channels",type=int)
    p.add_argument("--no-full-scale",action="store_true")
    p.add_argument("--output",type=Path,help="new JSON file; refuses overwrite")
    args=p.parse_args(argv)
    try:
        a=audit(args.input,args.section,args.ffmpeg,args.no_loudness)
        a["checks"]=checks(a,args)
        outcome=a
        if args.compare:
            b=audit(args.compare,args.section,args.ffmpeg,args.no_loudness)
            b["checks"]=checks(b,args)
            outcome={"schema":SCHEMA,"tool_version":VERSION,"status":"measured_only",
                     "listening_status":"NOT_HEARD","a":a,"b":b,"comparison":compare(a,b)}
        passed=all(c["pass"] for c in a["checks"].values()) and (
            not args.compare or all(c["pass"] for c in b["checks"].values()))
        out=json.dumps(outcome,indent=2,allow_nan=False,sort_keys=True)+"\n"
        if args.output:
            with args.output.open("x",encoding="utf-8",newline="\n") as f:
                f.write(out)
        else:
            sys.stdout.write(out)
        return 0 if passed else 2
    except (AuditError,OSError,OverflowError,ValueError) as e:
        # Avoid leaking paths in filesystem errors.
        msg = e.strerror if isinstance(e,OSError) else str(e)
        print("audit error: "+(msg or "operation failed"),file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(cli())
