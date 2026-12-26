# Local ambience comparison

Use the workshop tool to compare an authored bed and one or more local candidate
files. No playback, editing, provider request or publishing occurs.

```sh
nix develop -c python scripts/audio-compare.py \
  /path/to/authored.wav /path/to/candidate.wav --out /path/to/new-report.json
```

The report identifies input artifacts by filename and SHA-256, with native
sample rate, channel count, duration and decoded frame count. FFmpeg measures
integrated LUFS, true peak and loudness range. SoundFile supplies decoded PCM
for whole-file RMS/peak dBFS and per-channel loop boundary measurements. The
seam step is the difference from the final frame to the first. Seam curvature
is the larger of the two second differences spanning that boundary. Ratios
compare those quantities with the RMS of first and second differences away from
the boundary. The first and last 100 ms RMS measurements help identify an
abrupt level change. A larger ratio indicates an unusually prominent seam for
that artifact. Absolute dBFS measurements give context, especially with quiet
or sparse material. Zero and unavailable logarithmic/ratio values are `null`.
Integrated loudness is unavailable for silence and files shorter than 400 ms.
Loudness range is unavailable for files shorter than three seconds. Compressed
formats may decode differently between the two libraries near padding.

Supported inputs are local mono/stereo WAV, FLAC, Ogg and MP3 files at 8–192 kHz,
up to ten minutes each. The report file must be new. No audio is copied into
the report. Use the same authored reference, levels and playback arrangement
when making a listening decision. A report leaves listening review pending;
loop seam measurements do not establish perceptual suitability. Retain the
candidate and reference locally for that decision.

For a downloaded web, DAW or MCP sound candidate, [offline ambience intake](ambience-intake.md) retains the original prompt, exact candidate bytes and this comparison report together in a fresh review folder.
