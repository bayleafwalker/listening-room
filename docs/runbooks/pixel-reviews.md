# Edit a history and replay a correction

Open **Scene editor…** from the app menu. The drawing, local loop and
longer history share one undo stack. The player keeps its own clock and
audio. [Compare the two original histories](pixel-scenes.md#compare-histories)
before editing.

## Follow one pixel to a decision

1. Choose **Review…**, enter the method that produced this proposal and
   a short brief, then **Start review**. This optional step freezes the
   current drawing and history. Start before making the first correction.
2. Choose **World**, jump to the instant below and select the starting
   branch. **Explain** pauses the preview. Click the indicated pixel.
   The inspector shows its palette entry, actual draw order, colour changes,
   regions and upstream signals. Follow a link to edit the cause. The
   trace follows the visible layers. In **Loop** it follows local motion.
3. In **History → Branches**, select the starting branch and **Fork this
   branch**. Give the fork the id `study` and name *Quiet watch*. Select
   **Use as playback default** and **Fork branch**. It starts with the
   same events. In **Events**, find the event below, untick *Quiet watch*
   under **Runs on** and choose **Apply event**.
4. Return to the same instant on *Quiet watch*. **Original** compares
   against the scene opened from disk. **Changes** highlights pixels
   different from the proposal at review start in orange. When one version
   lacks a requested branch it uses its own default. The two versions can
   have different defaults. Check the resolved branch in replay.
5. Turn off **Original**, show all layers and choose **Pin frame**.
   This records the time, branch and any explicit environmental overrides.
   Pin that combination again to remove it. Select **Finish review…**,
   give the reason and choose **Accept** or **Reject**.

| Painting | Start | Pixel (x, y) | Omit on the fork | What to inspect |
| --- | --- | --- | --- | --- |
| Talvisatama | Ferry runs (`crossing`) at 02:18 | 500, 456 | `pass` | Follow the curved wake back to the crossing. The beacon keeps pulsing without it |
| Kipinäkoski | `tended` at 11:30 | 1280, 479 | `log` | The fire has burned down. Check the reflected light on the kettle and the unchanged waterfall |

These forks remove one event. The bundled alternatives can have other
differences. Changes in a distant region may share a cause with the pixel
you picked.

## Author the rest of the history

A pack with only a local loop can start with **History → Create history**.
This supplies one branch, three environmental controls and sixteen minutes.
Use **Defaults** for the saved duration, branch, axis values and snow gain.
The controls under the painting only affect the preview.

- **Events and markers**. Click an event on the strip to inspect it. Drag
  to retime it. Shift removes the coarse snapping. Type an exact
  millisecond in the form. Add markers for instants worth returning to.
- **Signals**. Set an event-relative curve, its idle level and keys, or
  combine existing inputs with invert, product or mix. Apply validates
  references and rejects dependency cycles before committing the change.
- **Regions**. Edit colour selection, draw areas and cut-outs, move
  vertices and check the mask. Delete removes a point, Shift+Delete a
  shape. A drag previews the geometry and commits on release.
- **Effects**. Bind a signal to a region. Choose tint, add, patch or wave,
  set the parameters and move the effect earlier or later in draw order.

Apply or reset a draft before changing sections or saving. Undo and redo
cover drawing and history edits in order. Preview choices, failed proposals
and abandoned form drafts do not enter the edit log. A rejected review is
an explicit decision on a complete proposal and its edits.

## Keep, replay or recover

Both decisions write a fresh, private JSON file under
`$XDG_DATA_HOME/listening-hub/corrections` (normally
`~/.local/share/listening-hub/corrections`). **Discard** drops the pending
record. All three leave the working drawing in place. Use **Save copy…**
to add a scene to Mix, or **Export…** for a portable folder. Neither
includes the review. The original pack remains available.

Open any copy with the matching indexed plate. Choose **Review… → Replay…**
and select the record. Verification replays the ordered patches and
rerenders the stored proofs. Pick the pinned sample, compare with
**Proposal** or **Final** and drag the **Split** divider. Try
**Differences → Focus changes** to locate small corrections. Scrub the
revision slider. Zero is the untouched proposal. **Use revision** restores
a valid step as one undoable edit. If a draft step cannot compile, move
to a valid neighbour. An invalid record or different plate cannot replace
the current document.

## Reproduce both workflows

From the repository root in the development environment, run the direct
tests and isolated GTK probes. The studio probe emits screenshots and two
scripted reviews. It accepts the harbour fork and rejects the hearth fork
to exercise both decisions. These labels carry no aesthetic judgement.

```sh
python3 tests/run_suites.py test_listening_pixel_studio test_listening_pixel_trace \
  test_listening_pixel_corrections test_listening_pixel_corpus
tool=scripts/pixel-scene.py
harbour=src/pixel_scenes/talvisatama
falls=src/pixel_scenes/kipinakoski
study=$(mktemp -d)
scripts/listening-dev.sh probe "$study/editor" listening-scene-studio
scripts/listening-dev.sh probe "$study/forms" listening-history-forms
a="$study/editor/talvisatama-review.json"
b="$study/editor/kipinakoski-review.json"

python3 "$tool" explain "$harbour" 500 456 --time-ms 138000 --branch crossing --no-snow
python3 "$tool" explain "$falls" 1280 479 --time-ms 690000 --branch tended
python3 "$tool" verify-correction "$harbour" "$a"
python3 "$tool" verify-correction "$falls" "$b"
python3 "$tool" replay-correction "$harbour" "$a" "$study/copies" --step 0 --title "First proposal"
fork=$(python3 "$tool" replay-correction "$harbour" "$a" "$study/copies")
python3 "$tool" capture-correction "$harbour" "$fork" "$study/import" \
  --method fixture --brief 'Compare an offline fork' --outcome accepted --note 'Imported endpoints'
python3 "$tool" correction-summary "$a" "$b"
python3 "$tool" correction-corpus "$study/corpus" \
  --pair "$harbour" "$a" --pair "$falls" "$b" --holdout "$falls"
```

The first proof in each scripted review requests `study`. At the original
resolution the harbour changes 81,910 pixels and the fire scene changes
78,241. The probes check all 32 final sample hashes per painting after a
fresh save and reopen. A count measures the extent of the difference.
It says nothing about whether the change improved the scene.

## What the evidence supports

- **Record**. `listening-room.pixel-correction/v1` stores both editable
  endpoints, method, brief, decision, note, ordered before/after changes
  including undo and redo, and elapsed milliseconds including idle time.
  An imported pair has no observed session or intermediate actions.
  The editor holds the pending review in memory until finished. Keep
  sessions under 4,096 edits and 16 MiB per file.
- **Proof**. Up to 32 samples per record. Pinned requests come first,
  followed by a bounded selection of marker times, defaults and branches.
  Each stores requested time and overrides, resolved branch and axes,
  RGBA hashes, changed pixel count and inclusive bounds or null. Proofs
  use all layers. The plate identity covers dimensions, decoded palette
  indices and colours. Hashes detect drift. They do not authenticate an
  author. Keep the matching plate and renderer revision for future replay.
- **Summary**. Counts distinct records by method without rendering. For
  verification use `verify-correction` or the corpus exporter. Only
  observed editor sessions contribute elapsed time. Reserve methods
  `fixture` and `gtk-fixture` for scripted runs. The raw timer remains
  available for debugging.
- **Corpus**. Choose a fresh directory outside all scene packs. The
  exporter verifies every input and deduplicates identical records. A
  holdout follows a plate across renames and re-encodings with identical
  decoded data. Select related but distinct plates together to keep an
  entire source family out of training. The manifest indexes programs
  in `records/` by review digest and includes their own digests. Four
  JSONL files separate train and holdout, accepted and rejected. Each
  row points to one record and proof. Empty partitions are valid.
  Free-form briefs and decision notes stay out of this export. The
  editable programs, labels, actions and method remain. Inspect those
  before sharing. Nothing is uploaded automatically.

Use the bundled pair to check the pipeline. Exclude both from model
training and from claims about authoring speed. The
[first matched trial](../../experiments/lr_t07/README.md) uses three
fresh paintings, nine first proposals, machine review, negative controls
and anonymous comparisons. It includes commands for opening the results
here and inspecting a targeted correction.
