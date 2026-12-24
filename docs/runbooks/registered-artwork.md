# Registered artwork and occlusion · LR-T05

These are opt-in copies of the two source paintings. The standard packs
and local Loop view retain their original pixels. In World view a cold
Kipinäkoski shows forest and water through the extinguished flame, with
charred wood, ash and stones on the bank. Talvisatama grows two ice
shelves and three floes over the ripples. The gaps still show moving
water and the foreground snow falls in front.

The [cold hearth](../../experiments/lr_t05/kipinakoski.png) and
[shore ice](../../experiments/lr_t05/talvisatama.png) proof frames show
the full 1720 × 720 output with foreground snow disabled.

## Build and inspect

In the repository's Nix development shell, use a fresh destination slug
for each private copy. Open the resulting painting directories in the
native scene editor. Leave playback and shared catalogues untouched.

```sh
tool=scripts/pixel-scene.py
work=$(mktemp -d)
fire=src/pixel_scenes/kipinakoski
harbour=src/pixel_scenes/talvisatama
python3 "$tool" artwork build "$fire" "$work/my-ash"
python3 "$tool" artwork build "$harbour" "$work/my-ice"
```

| Painting | Reveal | Holdout |
|---|---|---|
| my-ash | Unattended at 11:30 and 13:30. The indexed backing is opaque when cold reaches 0.88 | Tended at the same times retains a live fire. Both histories return to the original drawing on rekindling. Check the falls to the left |
| my-ice | Set season to 0.1 and inspect the wake at 02:18. Ice covers water at season ≤ 0.2 | At 0.5 the shelf is gone. Check reeds, boat and windows, then toggle snow |

These switches choose a complete silhouette at a threshold. They do
not simulate progressive freezing or cooling. The separate still image
never changes. Use Explain on (1280, 543) or (600, 555) to inspect draw
order.

## Registration contract

[scene_artwork.py](../../src/scene_artwork.py) defines both new CC0-1.0
indexed drawings on the original 1720 × 720 coordinate grid. The build
writes the canonical palette, origin, extent, hexadecimal index rows and
source PNG byte digest into artwork.json. Index zero is a hole. The loader
bounds this optional regular file at 512 KiB and matches its bytes to the
approved drawing derived independently for that source. Moving the origin,
dropping even one ink value, substituting a plate, or re-encoding a PNG
requires fresh registration. Only these two source grids are supported.
Keep their original files. The generated copy carries attribution.

Coverage is fixed before sampling. The hearth combines registered colour
selection, explicit silhouettes and the nine named local fire masks. A
stroke outside the backing fails validation. Preserve the registered
layer IDs when editing. The ice uses the authored shelf contours and
foreground cutouts. Both opaque passes run after the world effects and
before the trailing snow block. Review identity includes the artwork.
Copy and export preserve its exact bytes and require the world control.
Legacy tools that ignore or drop the file can still show the ordinary
scene, so use a compatible reader for proofs.

## Atomic selection and recovery

Use a private store per painting. Each installation copies a full native
pack under a fresh version, checks its manifests and hashes, then switches
the active and previous paths together by replacing a single local file.
A reader already holding a version can finish using it. Resolve the
current path again to see a switch. This store does not publish to the
player catalogue, change a running listener or act as a room authority.

```sh
store="$work/fire-store"
python3 "$tool" artwork install "$fire" "$store"
python3 "$tool" artwork install "$work/my-ash" "$store"
python3 "$tool" artwork current "$store"
python3 "$tool" artwork rollback "$store"
```

A failed validation or interrupted selection leaves the prior pointer
intact. Rollback reopens and checks the prior pack before switching.
It exchanges the two positions, so another rollback returns to the
newer version. Keep old versions while readers may hold paths. A missing
or damaged selection needs recovery from the retained original in a new
store. Hashes detect accidental changes. They cannot identify an author. Local rename is atomic within
one filesystem and does not promise durability through hardware failure.

## Reproduce the proof

```sh
set -o pipefail
python3 experiments/lr_t05/prove.py "$work" | cmp - experiments/lr_t05/proof.json
python3 tests/run_suites.py tests/test_listening_registered_artwork.py
```

The [proof](../../experiments/lr_t05/proof.json) records source and
artwork digests and complete RGBA hashes. At the two sampled instants
30,833 cold and 30,264 ice addresses changed, all inside the registered
coverage. Both restored frames matched byte for byte. The optional
output directory receives both full native PNG frames with snow disabled
to expose the coverage. Tests also check snow occlusion, shifted origins,
missing rows, copy integrity and interrupted pointer replacement.
