import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

import mix_proof_audit as m

def riff(path, code, bits, frames, rate=8000, channels=2, junk=False):
    if code==3:
        audio=b"".join(struct.pack("<f" if bits==32 else "<d", v) for row in frames for v in row)
    elif bits==8:
        audio=bytes(v for row in frames for v in row)
    else:
        audio=b"".join(int(v).to_bytes(bits//8,"little",signed=True) for row in frames for v in row)
    align=channels*bits//8
    fmt=struct.pack("<HHIIHH",code,channels,rate,rate*align,align,bits)
    def chunk(tag,data):
        return tag+struct.pack("<I",len(data))+data+(b"\0" if len(data)%2 else b"")
    body=b"WAVE"+(chunk(b"JUNK",b"x") if junk else b"")+chunk(b"fmt ",fmt)+chunk(b"data",audio)
    path.write_bytes(b"RIFF"+struct.pack("<I",len(body))+body)

class AuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=Path(m.__file__).parent)
        self.folder=Path(self.tmp.name)
        self.a=self.folder/"a.wav"
        self.b=self.folder/"b.wav"
    def tearDown(self):
        self.tmp.cleanup()
    def check(self,path=None,sections=()):
        return m.audit(path or self.a,sections,no_loudness=True)

    def test_pcm16_in_phase(self):
        riff(self.a,1,16,[(1000,1000),(-1000,-1000)]*10,junk=True)
        r=self.check()
        self.assertEqual(r["format"]["frames"],20)
        self.assertEqual(r["format"]["duration_seconds"],20/8000)
        self.assertAlmostEqual(r["measurements"]["stereo_pearson_correlation"],1)
        self.assertAlmostEqual(r["measurements"]["mono_fold_rms_delta_db"],0)
        self.assertEqual(r["listening_status"],"NOT_HEARD")
        self.assertEqual(r["source_sha256"],m.sha256(self.a))
        self.assertNotIn(str(self.folder),json.dumps(r))

    def test_anti_phase(self):
        riff(self.a,1,24,[(100000,-100000),(-100000,100000)]*4)
        r=self.check()["measurements"]
        self.assertAlmostEqual(r["stereo_pearson_correlation"],-1)
        self.assertIsNone(r["mono_fold_rms_delta_db"]) # exact silence, -infinity represented null

    def test_rails_pcm_and_float(self):
        riff(self.a,1,24,[(-8388608,8388607),(10,10)])
        self.assertEqual(self.check()["measurements"]["full_scale_samples"],2)
        self.assertEqual(self.check()["measurements"]["full_scale_frames"],1)
        riff(self.a,3,32,[(1.1,-1.0),(.25,.25)])
        self.assertEqual(self.check()["measurements"]["full_scale_samples"],2)
        self.assertGreater(self.check()["measurements"]["sample_peak_dbfs"],0)

    def test_tiny_identical_variation_around_large_dc(self):
        rows=[(.5+(-1)**i*1e-10,.5+(-1)**i*1e-10) for i in range(10000)]
        riff(self.a,3,64,rows)
        r=self.check()["measurements"]
        self.assertAlmostEqual(r["stereo_pearson_correlation"],1.0,places=12)
        self.assertAlmostEqual(r["mono_fold_rms_delta_db"],0.0,places=12)

    def test_near_antiphase_direct_energy(self):
        # The fold is a tiny real residual, not exact cancellation.
        rows=[(.5+(-1)**i*1e-10,-(.5+(-1)**i*1e-10)+1e-9) for i in range(10000)]
        riff(self.a,3,64,rows)
        r=self.check()["measurements"]
        expected=10*math.log10(sum((.5*l+.5*q)**2 for l,q in rows)/
                     (sum(l*l+q*q for l,q in rows)/2))
        self.assertAlmostEqual(r["stereo_pearson_correlation"],-1.0,places=8)
        self.assertAlmostEqual(r["mono_fold_rms_delta_db"],expected,places=8)
        self.assertLess(r["mono_fold_rms_delta_db"],-170)

    def test_constant_stereo_dc_correlation_undefined(self):
        riff(self.a,3,64,[(.5,.5)]*100)
        r=self.check()["measurements"]
        self.assertIsNone(r["stereo_pearson_correlation"])
        self.assertAlmostEqual(r["mono_fold_rms_delta_db"],0.0)

    def test_pcm8_mono_odd_padding(self):
        riff(self.a,1,8,[(0,),(128,),(255,)],channels=1)
        r=self.check()
        self.assertEqual(r["format"]["frames"],3)
        self.assertEqual(r["measurements"]["full_scale_samples"],2)
        self.assertIsNone(r["measurements"]["stereo_pearson_correlation"])

    def test_pcm32_and_float64(self):
        for code,bits,rows in [(1,32,[(1073741824,-1073741824)]),(3,64,[(.5,-.5)])]:
            riff(self.a,code,bits,rows)
            self.assertAlmostEqual(self.check()["measurements"]["sample_peak_dbfs"],-6.0205999)

    def test_sections_and_delta(self):
        riff(self.a,1,16,[(1000,-1000)]*16+[(2000,-2000)]*16)
        riff(self.b,1,16,[(2000,-2000)]*16+[(2000,-2000)]*16)
        s=[("first",0,16/8000),("second",16/8000,32/8000)]
        a,b=self.check(self.a,s),self.check(self.b,s)
        r=m.compare(a,b)
        self.assertEqual(a["sections"]["first"]["frames"],16)
        self.assertAlmostEqual(r["sections"]["first"]["rms_dbfs_delta"],6.0205999)
        self.assertAlmostEqual(r["sections"]["second"]["rms_dbfs_delta"],0)
        self.assertEqual(r["alignment_status"],"NOT_VERIFIED")
        self.assertFalse(r["same_file_bytes"])

    def test_format_mismatch(self):
        riff(self.a,1,16,[(0,0)]*8)
        riff(self.b,1,16,[(0,0)]*8,rate=16000)
        r=m.compare(self.check(self.a),self.check(self.b))
        self.assertFalse(r["format_matches"]["sample_rate"])
        self.assertEqual(r["sections"],{})

    def test_silence_null(self):
        riff(self.a,1,16,[(0,0)]*8)
        r=self.check()["measurements"]
        self.assertIsNone(r["rms_dbfs"])
        self.assertIsNone(r["stereo_pearson_correlation"])

    def test_errors(self):
        riff(self.a,1,16,[(0,0)]*8)
        with self.assertRaises(m.AuditError):
            self.check(sections=[("outside",0,1)])
        self.a.write_bytes(self.a.read_bytes()[:-1])
        with self.assertRaises(m.AuditError): self.check()
        riff(self.a,3,32,[(float("nan"),0)])
        with self.assertRaises(m.AuditError): self.check()

    def test_cli_gate_and_no_overwrite(self):
        riff(self.a,1,16,[(32767,0)]*8)
        out=self.folder/"proof.json"
        args=[sys.executable,str(Path(m.__file__)),str(self.a),"--no-loudness","--expect-frames","8","--no-full-scale","--output",str(out)]
        r=subprocess.run(args,capture_output=True)
        self.assertEqual(r.returncode,2)
        original=out.read_bytes()
        self.assertFalse(json.loads(original)["checks"]["no_full_scale"]["pass"])
        self.assertEqual(subprocess.run(args,capture_output=True).returncode,1)
        self.assertEqual(out.read_bytes(),original)

    def test_extensible_pcm24(self):
        data=(1000).to_bytes(3,"little",signed=True)+(-1000).to_bytes(3,"little",signed=True)
        fmt=struct.pack("<HHIIHHHHI",0xfffe,2,48000,288000,6,24,22,24,3)
        fmt+=bytes.fromhex("0100000000001000800000aa00389b71")
        body=b"WAVE"+b"fmt "+struct.pack("<I",len(fmt))+fmt+b"data"+struct.pack("<I",len(data))+data
        self.a.write_bytes(b"RIFF"+struct.pack("<I",len(body))+body)
        r=self.check()
        self.assertEqual(r["format"]["encoding"],"pcm")
        self.assertEqual(r["format"]["bits"],24)
        self.assertEqual(r["format"]["frames"],1)

    def test_ffmpeg_not_found(self):
        riff(self.a,1,16,[(0,0)]*8)
        r=m.audit(self.a,ffmpeg="unlikely-ffmpeg-nonexistent")
        self.assertEqual(r["loudness"]["status"],"unavailable")

if __name__=="__main__":
    unittest.main()
