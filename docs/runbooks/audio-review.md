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

## Check the offline catalogue

Unpack the lossless Night masters into a fresh directory, then check both
presentations. Use the repository development shell for Python, NumPy,
SoundFile and FFmpeg.

```sh
out=$(mktemp -d)
nix develop -c python src/render_atmospheres.py "$out"
nix develop -c python src/ambience_check.py "$out/atmospheres" > "$out/review.json"
```

For a pack of six local replacements, run `nix develop -c python src/ambience_check.py --local /path/to/atmospheres`. This checks one presentation at its native rate. Pass one WAV instead of the directory to review just that file.

The check exits nonzero for missing or malformed files or any failed limit.
Each JSON entry includes the file hash, the comparison measurements above
and a list of failures. The limits are project review criteria for background
listening. They do not predict whether a sound feels real or pleasant.

| Check | What triggers review |
| --- | --- |
| Signal | Either channel is at or below −60 dBFS RMS after subtracting DC |
| Headroom | FFmpeg true peak exceeds −1 dBTP or is unavailable |
| Mono | Averaging left and right loses over 4 dB relative to mean channel power |
| Seam | The boundary step or curvature reaches six times its interior RMS |
| Burst | Either channel rises over 16 dB above its local level for a 20 ms window |
| Limiting | Over 100 samples per million reach 98% of the renderer's peak ceiling |

The burst check advances by 10 ms and compares window power with the median
10 ms block power in the surrounding second. Both windows wrap through the
join. Start listening a second before `burst_seconds` to hear the highest
contrast in context. A high count near the ceiling can indicate sustained
limiting. A low count can still hide an intersample peak, so check both.

The CLI defaults to Night. The integration test in `tests/test_listening_atmospheres.py`
compares both playback paths to the lossless masters sample for sample.
Use `--procedural` in a separate directory to render the older CC0 reference set.
The independent sound and spatial suites below exercise that procedural renderer.
They check the defining events of each scene, including how well they
survive mono playback, with deliberately broken controls.

```sh
nix develop -c python tests/test_listening_atmosphere_character.py
nix develop -c python tests/test_listening_o7_oracles.py
nix develop -c python tests/test_listening_o16s_oracles.py
```

Compare old and new sounds at matched levels, both alone and under a familiar
station. Listen through at least two joins on speakers and headphones. Check
for telltale repeating accents, tiring high frequencies and distracting
changes in position. Keep original takes outside the package. Update the Night provenance notes
when promoting a new lossless master.

## Optional local scene recognition

The workshop script compares a folder of six sound beds against a fixed set
of scene descriptions with [CLAP](https://huggingface.co/Xenova/clap-htsat-unfused/tree/c28f2883575e590e04d3146ff0713c2448d691ba).
It also reports the top five [YAMNet](https://huggingface.co/mydubber-org/yamnet-onnx/tree/fc1697c7001385c7aead5a7411cf0474a4812a5d)
tags and selected scene tags. The two models can disagree. A train's
low rumble can score highly for thunder, and running water can resemble
rain. Use these results to decide which passages to audition. A match
does not establish naturalness, listener comfort or the absence of speech.

Run the following inside `nix develop` with `curl` and `uv` available.
One-time setup downloads about 640 MB. The optional tokenizer goes in the
review cache, outside the application. Neither model is needed for playback.

```bash
review="${XDG_CACHE_HOME:-$HOME/.cache}/listening-room/audio-review"
mkdir -p "$review/models"
clap=https://huggingface.co/Xenova/clap-htsat-unfused/resolve/c28f2883575e590e04d3146ff0713c2448d691ba
yamnet=https://huggingface.co/mydubber-org/yamnet-onnx/resolve/fc1697c7001385c7aead5a7411cf0474a4812a5d
for file in onnx/audio_model.onnx onnx/text_model.onnx tokenizer.json; do
  curl -fLsS "$clap/$file" -o "$review/models/${file##*/}"
done
for file in yamnet.onnx yamnet_class_map.csv; do
  curl -fLsS "$yamnet/$file" -o "$review/models/$file"
done
uv pip install --target "$review/tools" --python "$(command -v python)" --no-deps tokenizers==1.0.1
```

With `review` set as above and `out` pointing to the rendered assets, both
passes run locally on CPU. Add more directories to either command for an
identical comparison across versions. Include the headphones directory
explicitly when reviewing both presentations.

```bash
export PYTHONPATH="$review/tools${PYTHONPATH:+:$PYTHONPATH}"
python scripts/ambience-recognition.py "$review/models" "$out/atmospheres" "$out/atmospheres/headphones" > "$out/scenes.json"
python scripts/ambience-recognition.py --cross-check "$review/models" "$out/atmospheres" "$out/atmospheres/headphones" > "$out/cross-check.json"
```

The script verifies the five model input hashes before loading them. It
removes DC from the mono average and adjusts the level toward 0.05 RMS
with a peak cap of 0.99. CLAP ranks all six descriptions and four common
confusions by cosine similarity in each ten-second window. The second
pass rephrases the prompts and starts five seconds later, wrapping through
the join. These windows overlap the first pass. Do not pool the counts
as independent observations. YAMNet always sees the full mono waveform
at 16 kHz. Its scores are averaged over time, so brief events may rank low.
The reports include SHA-256 hashes of the exact WAV files. Retain the
reports with the corresponding audio and record which comparisons informed
the selection. Google’s AudioSet class names are licensed under CC BY 4.0.
