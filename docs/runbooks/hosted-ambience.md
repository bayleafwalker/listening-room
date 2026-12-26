# Hosted ambience authoring

The workshop can prepare a capped batch of original environmental sound-effect
requests. Stable Audio 3 Large is the provisional preferred source for extended
beds, and ElevenLabs SFX v3 is a shorter-detail or alternate source. The tool
never starts playback, changes a room, or installs a generated artifact. Start
with a rain pilot and listen before considering a catalogue batch.

Existing web-app, DAW and authorized MCP exports can enter the same listening
review workflow through [offline ambience intake](ambience-intake.md), without
using this API batch manifest or executing a paid request.

## Plan locally

From the Listening Room checkout, use the repository development shell. Planning
and the default `run` are offline and need no keys. The explicit estimate cap
limits the batch; provider credit caps default to the maximum first catalogue
pass and can be reduced. Choose a new manifest file outside shipped assets.

```sh
nix develop -c python scripts/hosted-ambience.py plan \
  --out /path/to/rain-pilot.json --scope pilot --provider stability \
  --max-estimated-usd 0.16 --max-stability-credits 16 --max-eleven-credits 0
nix develop -c python scripts/hosted-ambience.py run /path/to/rain-pilot.json
```

Use `--provider both` (the default) for the comparison pilot with a 180-second
and a 360-second Stable WAV and a 30-second ElevenLabs MP3 with loop requested.
That plan estimates 16 Stability credits and 1,200 ElevenLabs credits ($0.40 in
allocated usage). `--provider elevenlabs` selects only the short pilot.
The rain prompt fixes the listener and microphone in the same study facing one
thick pane, varies only rainfall intensity, and excludes movement and drone.
The two provider jobs are independent, with no automatic fallback between them.

`--scope catalogue` covers rain on glass, fireplace, distant thunder, forest
wind, train carriage and café murmur. Each bed has four independent long Stable
requests (180, 360, 180 and 360 seconds, distinct explicit seeds) and six
30-second short ElevenLabs requests (alternating requested loop flag). The
complete both-provider plan contains 60 jobs with an estimate of 192 Stability
credits and 43,200 ElevenLabs credits, $10.56 allocated usage. The provider
selection can also limit this catalogue to 24 Stable or 36 ElevenLabs jobs.
For an extended Stability-only source plan, `--long-variants 12 --long-duration
360` requests twelve distinct six-minute sources per bed (72 jobs, 576 credits,
$5.76 allocated usage). Explicitly raise the Stability-credit cap and choose a
new manifest; the default cap covers the first 24-job pass. This is 72 minutes
of source audio per bed, useful for an hour-long provisional mix before overlap
and human rejection. The catalogue options allow 1–12 variants and fixed
180/360-second durations; the pilot retains its two lengths. For example:

```sh
nix develop -c python scripts/hosted-ambience.py plan \
  --out /path/to/extended-stability.json --scope catalogue --provider stability \
  --long-variants 12 --long-duration 360 --max-estimated-usd 5.76 \
  --max-stability-credits 576 --max-eleven-credits 0
```

### Focus on selected beds

Use `--scope focused` with one or more distinct `--catalogue-id` values when
only specific beds need a trial. The order of selectors determines job order;
Stable seeds stay deterministic for each catalogue ID and variant regardless
of that selection order. The existing pilot and catalogue manifests remain
valid and unchanged. Focused plans record their catalogue selection and short
parameters as additional fields. The default focused shape is one long and one
short job per selected bed, restricted to the chosen provider. Long requests
allow 1–12 variants and 180 or 360 seconds (alternating when no duration is
chosen); short requests allow 1–6 one-shot detail variants, 1–30 whole seconds,
and use the existing 40-credits-per-second estimate. The short detail request
has the loop flag off, to preserve natural transitions such as a distant thunder
roll fading away. Existing pilot and catalogue loop flags remain unchanged.

For one long Stable Audio fireplace source, estimated 8 credits/$0.08:

```sh
nix develop -c python scripts/hosted-ambience.py plan \
  --out /path/to/fireplace-trial.json --scope focused --provider stability \
  --catalogue-id fireplace --long-variants 1 --long-duration 180 \
  --max-estimated-usd 0.08 --max-stability-credits 8 --max-eleven-credits 0
```

For three separate 20-second ElevenLabs details (thunder, fireplace and wind),
estimated 2,400 credits/$0.48:

```sh
nix develop -c python scripts/hosted-ambience.py plan \
  --out /path/to/short-detail-trials.json --scope focused --provider elevenlabs \
  --catalogue-id distant-thunder --catalogue-id fireplace --catalogue-id forest-wind \
  --short-variants 1 --short-duration 20 \
  --max-estimated-usd 0.48 --max-eleven-credits 2400 --max-stability-credits 0
```

A single 20-second detail estimates 800 credits/$0.16; a 30-second detail
estimates 1,200 credits/$0.24. Validate and preview the focused manifest with
the same dry-run `run` command and inspect its explicit caps before any
separately approved paid execution. Exact existing catalogue prompts are used.
All completed provider receipts, raw bytes and human review remain subject to
the same retrieval and approval workflow.

Amounts are planning estimates, using $0.01 per Stability credit and $0.0002
per ElevenLabs credit, with 8 credits per successful Stable generation and 40
ElevenLabs credits per requested second. Current subscription, taxes,
plan-dependent format fees, purchases, and actual invoices are separate from
this estimate. Confirm the provider's terms and current pricing before spending.

The manifest binds every request to the exact original wording, provider/model,
parameters, estimated credits, allocated USD and selected cap. It also binds
provider receipts and state to the plan with digests, to detect accidental
changes. It contains neither an API key nor a provider-supplied error body.
Keep this file and its artifacts together; altering or losing the receipt
prevents reliable resumption. It is local authoring state under the operator's
control, not an external billing ledger or a signed authorization service.

## Execute only when approved

A separately authorized generation run requires the explicit `--execute` flag
and provider access configured outside the manifest. Set `STABILITY_API_KEY`
and/or `ELEVENLABS_API_KEY` in the invoking process environment, only for
providers included in the outstanding jobs. The tool never reads those variables
in dry-run mode, never prints them, never sends data to arbitrary endpoints and
never follows redirects. Only generic catalogue prompts are transmitted; no
recordings or private library content are supplied.

```sh
# Only after approval of the provider calls and their cost.
nix develop -c python scripts/hosted-ambience.py run \
  /path/to/rain-pilot.json --execute
```

One batch owner holds an exclusive local manifest lock. A paid POST is recorded
and its estimated credits reserved before the network request starts. Stable
Audio submits a multipart request with `model=stable-audio-3`, explicit
`duration`, `seed`, `steps`, `cfg_scale` and WAV output. It requires HTTP 202 and
a safe 64-character generation ID; the manifest is saved before polling that
ID. The result GET uses the same fixed provider and key. Each in-progress
response must name the same ID and `status: in-progress`. The result must be
HTTP 200 raw audio with the exact requested seed and decoded expected codec.
The documented successful finish-reason header is accepted when present. A real
result returned HTTP 200, exact seed and valid WAV without that header; in this
case the receipt retains `finish_reason: null` and the explicit completion
basis `http-200-exact-seed-decoded-codec`. An explicitly unsuccessful finish
reason still stops retrieval. Polling is bounded to 60 GETs per run with ten seconds between in-progress
checks. `--max-polls` can reduce the bound. A subsequent run resumes the
saved generation ID instead of submitting another paid request.

ElevenLabs uses the explicit `eleven_text_to_sound_v3` model, the `loop` Boolean,
`duration_seconds`, `prompt_influence`, and the MP3 output-format query
parameter. The response is the unchanged audio file, and the optional
`character-cost` header is recorded as reported billing. A request begun
without a trustworthy completion receipt has ambiguous charge state; the tool
will refuse to submit it again. A missing or malformed ElevenLabs billing
header records unknown actual credits and blocks additional paid submissions
in that batch. The Stable published 8-credit flat rate remains an estimate
and is not recorded as actual billed credits. Actual overages consume the
remaining cap and block further paid submissions. A pending GET may be resumed
with `run ... --execute`; a missing/expired Stable result or unresolved paid POST
requires operator reconciliation with the provider before another submission.
Do not reset state or delete a receipt to retry. Local preflight and response
validation do not guarantee a provider will honor the estimated price.

[ElevenLabs SFX endpoint](https://elevenlabs.io/docs/api-reference/text-to-sound-effects/convert)
· [Stability text-to-audio endpoint](https://docs.stability.ai/api-reference/stable-audio/text-to-audio)
· [Stability result endpoint](https://docs.stability.ai/api-reference/audio-results/fetch-audio-result).

The ElevenLabs endpoint accepts 0.5–30 seconds and prompt influence from 0 to 1;
Stable's API accepts duration 1–380, nonzero seed up to 4294967294, 4–8 steps,
CFG scale 1–25, WAV or MP3. The tool uses 30-second MP3 and 180/360-second WAV requests, with bounded long catalogue variants; it does not claim that a real
loop request yields a seamless result. Stability has no loop parameter. The
seeded long requests are all within the stated six-minute product maximum.

## Inspect completed artifacts

Each exact raw audio file appears under `<manifest-stem>-artifacts/`, marked
complete only after the actual bytes decode in the expected codec, with a
SHA-256, byte count, sample rate, channel count, decoded duration and provider
receipt. Existing artifacts are never replaced. A completed API receipt means
retrieval and technical receipt validation succeeded; it leaves sound identity,
intended duration matching, genuine seamlessness, suitability and licensing
pending review. Unexpected decoded duration is preserved in the receipt to
be compared, not silently resampled or retimed. An exact codec and checksum
make the candidate replayable without more paid requests. To measure it:

```sh
nix develop -c python scripts/audio-compare.py /path/to/authored-rain.wav \
  /path/to/rain-pilot-artifacts/rain-glass-long-1.wav \
  --out /path/to/new-rain-review.json
```

Compare gain-matched auditions and the actual loop boundary by ear. Build any
long listening preview separately from accepted variants, preserving the raw
files. No provider-generated asset inherits the catalogue's original CC0
provenance. Confirm the provider license and redistribution terms and record
the operator's acceptance before any promotion. Asset packaging, user-facing
preset changes and playback remain the existing offline workflow.

The guarded tests inject synthetic local HTTP responses and genuine fixture
WAV/MP3 bytes; they never make hosted generation requests or spend credits.
The paid path is opt-in and its live API/price and perceptual acceptance still
need a separately authorized pilot.
