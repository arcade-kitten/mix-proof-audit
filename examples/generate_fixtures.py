"""Create tiny nonmusical deterministic test impulses, with no user audio."""
import argparse
from pathlib import Path
import struct
import wave

p=argparse.ArgumentParser()
p.add_argument("directory",type=Path)
a=p.parse_args()
a.directory.mkdir(parents=True,exist_ok=True)
for name,gain in (("fixture-a.wav",1),("fixture-b.wav",2)):
    path=a.directory/name
    with path.open("xb") as target:
        with wave.open(target,"wb") as w:
            w.setparams((2,2,48000,0,"NONE","not compressed"))
            # sparse fixed bipolar impulses; no melody, recording or rhythm performance
            samples=[]
            for n in range(48000):
                v=(4000 if n%1000==10 else -4000 if n%1000==11 else 0)
                v*=gain if n>=24000 else 1
                samples.append(struct.pack("<hh",v,v))
            w.writeframes(b"".join(samples))
