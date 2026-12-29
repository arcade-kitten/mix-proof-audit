# Mix Proof Audit

A local render-integrity checker for musicians and mix engineers. It turns a WAV into a small evidence-only JSON report: exact source hash, frames, format, sample amplitude, full-scale counts, optional loudness and true peak, and section deltas between two exports.

**Local measurement tool, not a mix critic.** It does not rate your music or infer whether words are intelligible, a compressor is working, a vocal is on beat, or a mix sounds good. Every result explicitly says `NOT_HEARD`.

## Requirements

Python 3.9+; no third-party Python packages. FFmpeg is optional and must already be installed. No download, authentication, API token, paid service, upload, DAW, or network connection. Ordinary RIFF/WAVE only: PCM 8/16/24/32-bit and IEEE float32/64, mono/stereo and up to 64 channels. WAVE_FORMAT_EXTENSIBLE is accepted for these encodings when valid bits equal container bits. RF64, RIFX, MP3, FLAC, unsupported valid-bit variants, multiple audio data chunks and malformed files are intentionally rejected.

## Quick start

From the repository:

```sh
python mix_proof_audit.py path/to/mix.wav
python mix_proof_audit.py path/to/mix.wav --no-loudness --expect-rate 48000 --expect-channels 2 --no-full-scale --output proof.json
python mix_proof_audit.py earlier.wav --compare newer.wav --section verse=25:51 --section outro=98:110 --output comparison.json
```

Use `--ffmpeg /path/to/ffmpeg` if FFmpeg is installed but not on PATH. Use `--expect-frames 5280000` for an exact 110 s, 48 kHz render when that is genuinely the intended frame count. The actual file's frame count is always included. Section timestamps are converted using Python nearest-frame rounding; reports preserve exact start and exclusive end frame. Sections must fit each input. The output is JSON to stdout unless `--output` is given; file output is exclusive creation and refuses to overwrite even an existing proof.

Exit codes:

- **0**: measurement completed and all requested integrity gates passed. This is not music approval.
- **2**: measurement completed but at least one requested gate failed. JSON is still written.
- **1**: unreadable/malformed input, invalid section/range, source changed during reading, or output already exists.
- Parser errors (bad CLI syntax) also exit 2 with usage text, not a measurement result.

## Reproducible demonstration

Generate tiny synthetic test impulses, not music, in a disposable directory:

```sh
python examples/generate_fixtures.py examples/local-fixtures
python mix_proof_audit.py examples/local-fixtures/fixture-a.wav --compare examples/local-fixtures/fixture-b.wav --section first=0:0.5 --section second=0.5:1 --expect-frames 48000 --expect-rate 48000 --expect-channels 2 --no-full-scale
python -m unittest discover -s tests -v
```

The sample candidate JSON in `examples/sample-proof.json` was generated using the actual CLI and installed FFmpeg. It has exact 48,000 frames per file, stereo 48 kHz, no full-scale frames; section 0Ã¢â‚¬â€œ0.5 seconds RMS delta 0 dB, section 0.5Ã¢â‚¬â€œ1 seconds +6.0206 dB. FFmpeg measured A Ã¢Ë†â€™39.19 LUFS / Ã¢Ë†â€™17.64 dBTP and B Ã¢Ë†â€™35.16 LUFS / Ã¢Ë†â€™11.62 dBTP. Different FFmpeg versions may vary slightly. These numbers are **not music loudness targets**, only synthetic smoke evidence.

## How to interpret the evidence

| Field | Means | Does not prove |
| --- | --- | --- |
| SHA-256 and bytes | Entire WAV container identity | Which project or plugin settings produced it |
| frames, channels, rate, encoding | Exact format and length from validated RIFF chunks | Arrangement or correct export selection without expected frames |
| peak/RMS in dBFS | Digital sample amplitude, RMS over all channels | True peak or perceived loudness |
| full-scale samples / frames | PCM values at either integer rail; float absolute values >=1 | That a rail necessarily sounds clipped, or that prior-stage clipping is absent |
| integrated LUFS / dBTP | FFmpeg loudnorm input readings (not output or automatic normalization) | That the mix meets a delivery platform's requirements or sounds better |
| stereo Pearson correlation | DC-centered L/R covariance via stable online Welford moments | Frequency-specific phase, timing or a mixing recommendation |
| mono-fold RMS delta | Direct time-domain equal-weight `(L+R)/2` RMS vs average stereo-channel RMS | Mono playback quality, sub cancellation by frequency or a creative verdict |
| comparison | B minus A at specified matching frame intervals | Correct temporal alignment, gain matching, isolated vocal level or causal explanation |

Silence/undefined/nonfinite logarithmic values are JSON `null`; exact antiphase mono fold is also `null` because the reduction is negative infinity. Mono metrics are only supplied for stereo, not inferred for surround. The optional FFmpeg meter reports unavailable or skipped explicitly; silence can have a measured status with null LUFS. It does not render or normalize an audio file. Frame gates are run on both inputs when comparing. Section comparisons are suppressed for mismatched sample rate, frames or channel count; full-file deltas remain informational. No automatic resampling, alignment, EQ, compression, trimming or edits occur. The meter reads source audio locally and hashes before/after to detect changes during measurement; concurrent changes that restore identical bytes/metadata cannot be ruled out.

## Privacy and licensing

Run locally. By default report JSON uses byte hashes, measurements and your section labels, not source paths or filenames. A hash still fingerprints audio, and labels may contain private names; review reports before sharing. The executable never contacts a service. FFmpeg is a user-supplied local executable; do not point it at unknown software. Never include private WAVs, project files, credentials or commercially distributed references in a public repository. `.gitignore` helps, but it is not a security boundary.

MIT license in `LICENSE`. No claims of adoption, independent listening, or outside code review.
