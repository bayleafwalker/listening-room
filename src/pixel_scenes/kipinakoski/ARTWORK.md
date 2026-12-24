# Kipinäkoski

At the last light of a summer evening a silver waterfall drops into a forest
pool. The fire, kettle and rolled blanket occupy the near bank. A break in
the pines shows the last orange strip of sky.

The original AI-generated painting was made for Listening Room. Its brief
called for an ultrawide Finnish forest, a strong vertical cascade, a
separate flame silhouette against dark trees, and distinct clusters of
indexed colour in the style of Amiga-era landscape art. No game assets,
screenshots or recordings were used.

Sharp centre-cropped the original to 1720 × 720 with cover resizing.
The opaque PNG uses a 256-colour palette and dithering at 0.72. The
painting and scene tuning follow the project's
[CC0-1.0 artwork terms](../../../LICENSES/CC0-1.0.txt).

## How it moves

The [editable drawing](strokes.json) uses the same three operations
available to the first harbour painting.

| Detail | How to adjust it |
| --- | --- |
| Waterfall | Three groups of descending strokes use separate blue palettes. Space later points farther apart for the same number of colour steps to accelerate the water. |
| Spray and pool | Short, rising strokes break up the foot of the falls. Four ripple masks distinguish whitewater, dark water, reflected sky and reflected foam. |
| Flames | Warm palettes move up the core, folds and tips at different rates. Ink at the tips alternates between bright gold and the blue-black of the trees. |
| Flying embers | Thin rising paths carry a few hot colours followed by a longer cool interval. The light mask underneath quiets sparks painted into the still. |
| Reflected light | The kettle, nearby ground and base of the fire share the `hearth` signal. The coals follow `draught`. The two signals repeat five and seven times respectively. |

Edit the drawing and [trace it](../../../docs/runbooks/pixel-scenes.md#trace-a-waterfall-or-a-flame)
to regenerate `scene.json`. The player needs only the compiled manifest
and the plate. The full loop takes 576 ticks at 24 fps. For a useful seam
check, follow one ribbon downward and a spark upward from frame 575 to 0.
