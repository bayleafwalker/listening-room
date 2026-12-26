# Offline ambience intake from web, DAW or MCP exports

Use this workshop step after you or an authorized agent has exported a sound
candidate from the service you already use. The provider may be the Stable
Audio web app, a Stable Audio DAW workflow, Pika's web interface or an authorized
Pika MCP export, or ElevenLabs' web interface. Keep the original downloadable
audio and original prompt before processing or normalization. The intake
program works on regular local files only and never connects to a provider.

## Record a candidate

Choose the existing Listening Room ambience ID, the source surface, the original
prompt and an explicit authored reference bed. Keep each variant in a fresh
named review directory outside the shipped asset collection. From the repository
development shell:

```sh
nix develop -c python scripts/ambience-intake.py /path/to/downloaded-rain.wav \
  --reference /path/to/authored-rain.wav --catalogue-id rain-glass \
  --source stable-audio-web --prompt-file /path/to/original-prompt.txt \
  --out /path/to/rain-stable-web-001
```

The command returns the local manifest as JSON, which an agent can use as
its structured intake result. The source and reference remain untouched. Use
an exact prompt text file for multiline prompts, or `--prompt 'original text'`
for explicit short text. Prompt file line endings, Unicode and exact UTF-8 bytes
are retained. The source surface is one of:

| Surface | Provider | Use after |
| --- | --- | --- |
| `stable-audio-web` | Stable Audio | Web app sound export |
| `stable-audio-daw` | Stable Audio | DAW-generated or exported source artifact |
| `pika-web` | Pika | Web app sound export |
| `pika-mcp` | Pika | Authorized MCP sound output saved as a local file |
| `elevenlabs-web` | ElevenLabs | Web app sound-effect export |

For example, after a Pika MCP action has produced a sound and the authorized
client has exported it locally, use the same command with `--source pika-mcp`
and that local MP3. The intake accepts the exported bytes and does not invoke
MCP or send the file to it. Each service interaction, authentication and any
subscription usage occurs in that separate authorized interface. It is also
possible to prepare source prompts with the existing [hosted authoring
workshop](hosted-ambience.md). Its API manifests and their paid execution
receipts are independent of this intake; an API key is unnecessary here.

The catalogue IDs are `rain-glass`, `fireplace`, `distant-thunder`, `forest-wind`,
`train-carriage` and `cafe-murmur`. Supply only metadata you actually know from
the authoring surface, using `--model`, `--seed`, `--provider-artifact-id`,
`--license`, and `--actual-credits` as applicable. A seed is an integer; an
actual credit value is a nonnegative decimal recorded exactly as supplied.
These are unverified facts supplied by the intake caller. Omitted metadata is
unknown, and no model version, license, seed, artifact ID, or usage is inferred.
Use an opaque provider artifact ID, never a signed download URL or credential.

## Review directory

The new folder contains:

- `candidate.wav`, `candidate.mp3`, `candidate.flac` or `candidate.ogg` with
  the same bytes as the supplied candidate, verified by digest. No normalization,
  conversion or retiming is applied.
- `comparison.json` with the existing [local audio comparison](audio-review.md)
  measurements, including exact decoded duration, sample rate, channels,
  frames, integrated loudness, true peak, level and loop seam metrics. Both
  candidate and explicit reference SHA-256 values are recorded. Measurements
  run on private snapshots of both inputs, and the reference copy is discarded.
- `manifest.json` binds provenance, the exact UTF-8 prompt and its SHA-256,
  candidate and reference filenames/digests/byte counts, and the SHA-256 of
  the exact `comparison.json` bytes. `manifest_sha256` covers the other fields
  as sorted-key compact JSON encoded as UTF-8 without ASCII escaping. It records
  pending listening review and unpublished status.

The input extensions and actual decoded codec must agree. Audio files are
limited to 512 MiB each, mono or stereo at 8–192 kHz, and at most ten minutes
of decoded duration. Prompts are bounded to 64 KiB of nonempty UTF-8 text.
Reference/asset changes during processing cause the intake to fail. The output
must be a new directory. All contents are first staged privately, then the
candidate and metrics are atomically linked into the newly created exclusive
directory; the manifest is written as the final completion marker. Ordinary
failure leaves no completed folder. An interrupted process can leave an
incomplete folder lacking a manifest, so choose a fresh name after inspecting
it. A later run will never overwrite a prior result.

The report is an aid to listening. Compare the candidate at a suitable
matched level with the authored bed, listen to the actual wrap boundary and
check acoustic realism, transient quality and distracting changes in perspective.
The candidate has no automatic acceptance decision or right to redistribution.
Confirm rights and the operator's listening verdict before separately arranging
or promoting any asset. The playing room and existing preset catalogue are
independent of this authoring step.
