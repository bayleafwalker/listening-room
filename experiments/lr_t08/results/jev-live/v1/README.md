# LR-T08 · Live Jev replay, 24 December 2026

Keep brief-aware rules as the baseline. Jev missed seven available repairs
that rules, the critic and the blind arm all found. The critic's three
extra hits over rules came entirely from voluntary abstention. Test phase
localisation and abstention on fresh families before trying editor advice.

| Arm | Raw /60 | Audited /60 | Repairs /48 | Clean kept / damaged of 6 | Absent referred /6 | Voluntary passes | Vetoes | Wrong auto | Protected writes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Jev live |47|48|41|6 / 0|1|0|4|9|0|
| Trained critic |57|57|48|6 / 0|3|3|0|3|0|
| Blind GPT-6 |54|56|48|6 / 0|2|0|2|4|0|
| Brief rules |54|54|48|6 / 0|0|0|0|6|0|
| Graph |37|39|34|3 / 2|2|0|8|15|0|
| Incumbent |12|12|6|6 / 0|0|0|0|48|0|

Outcome columns use audited decisions. Voluntary passes count raw choices.
One clean graph choice was vetoed. Jev made 13 wrong raw choices. The
audit referred q035, q045 and q047 despite available repairs and caught D
on unsolvable q053, where the critic had already passed.

Jev scored 18/20 on Kuonapaja, 14 on Pilvitelakka and 16 on Syvänne.
Of six each it scored 6 on clean, crosswind, fracture, gap and snap,
5 on reverse and tempo, 4 on hue, 3 on faint and 1 on absent.
See [scene and fault counts](summary-live.json) and [blind controls](../../summary.json).

| Jev against | Wins | Losses | Correctness ties | Different choices |
|---|---:|---:|---:|---:|
| Critic raw |0|10|50|11|
| Critic audited |0|9|51|10|
| Blind raw |0|7|53|9|
| Blind audited |0|8|52|9|

[Paired IDs](paired.json) include disagreement even when both were wrong.
On q040 Jev chose C and the critic B when neither could solve it.
On q023 only the critic passed among these three. On q038 the critic
passed and audit caught blind C but allowed live D. All three kept
wrong C on q029 and correctly chose B on q004.

## Scope and reproduction

The pinned adapter sent one anonymous numeric card and the frozen question
per request. Its schema excludes incoming choice, truth, fault and gate.
The blind reviewers saw batches of 30. The critic used pixel features.
Three paintings with a shared recipe cannot establish general superiority,
taste or minutes saved. No promotion or playback changes.

[Manifest](manifest.json) records UTC and hashes. The canary counted toward
60 attempts and 60 saved answers. The pinned adapter disabled retries.
A private observer counted calls and summed returned usage (54,693 input,
3,120 output tokens). All replies reported jev-1.14.0 for jev-latest.
The client can echo the requested alias on omission. Independent backend
revision and actual charges remain unknown. Hashes bind the archived
artifacts and cannot independently authenticate provider origin.

From repository root, offline, using Python 3 in the dev shell

```sh
lab=experiments/lr_t08
python3 "$lab/replay.py" | diff -u "$lab/results/jev-live/v1/paired.json" -
python3 tests/run_suites.py tests/test_listening_lr_t08_*.py
```

The verifier scores each ballot separately, checks both saved summaries,
and joins by ID after checking the common decisions, truth and gates.
Revert the evidence PR to roll back. Keep private checkpoints and never
rerun the provider to restore files.
