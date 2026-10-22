# Machining accuracy

`Pocket.shape` is the finished boundary, including islands. Do not expand an SVG pocket by a cutter radius
or pre-round its tips to make it machinable. The generated tool-centre path subtracts the actual tool radius.
`Profile.side="outside"` adds that radius; `"inside"` subtracts it. `"on"` deliberately cuts on the line.

## Open pocket edges

Before generating G-code, the build derives extra accessible space from later through-profile kerfs and the
space outside the stock. It extends the machining area there, leaving the drawn pocket unchanged. A tapered
pocket meeting a part's outside edge can therefore reach closer to its sharp tip without cutting its neighbours.

Only later cuts using the same tool qualify, so grouping output by tool cannot reorder the promised cut.
The whole kerf is excluded if the pocket is deeper than a holding tab's top. The permitted area is clipped
against every retained part, including pieces nested inside another part's window. It is limited to one pocket
tool diameter around the pocket; disconnected waste is not machined. Profiles that only cut partway through
do not authorize relief. `Pocket(open_edges=False)` keeps the closed-pocket policy for a particular operation.
`Pocket.clearance` is derived build data; do not use it to enlarge a design manually. Calling `generate()`
directly bypasses build preparation; use `prepare_pockets(job)` first if generating files outside `build_job()`.
The union of pocket and relief is closed by 0.1 µm (`SEAM`), so a hairline seam between them cannot become an
island the cutter mills around.

The original stock-edge warning still applies: the space reached by the cutter must be clear of clamps.

## Floor links

`Pocket(link_clearance=0.2)` lifts feed connections between rings 0.2 mm above the current floor, then feeds
back down at the start of the next ring. These are feed moves because a link can cross uncleared material.
The ring passes still finish the floor. `link_clearance=0` restores the previous same-depth links for comparison.
Links across islands or disconnected regions retract to the machine's safe Z. Rapid approach ends 1 mm above
stock before feeding down; safe Z itself comes from the machine profile.

In long, narrow pockets (a wave band) the innermost rings split into slivers along the band's middle, and
nearest-first linking jumps between them. With same-depth links, the cutter fed along the band's centre line
at full depth, more than 100 mm at a time, back and forth: a line in the middle of the floor. Lifted links
cross that floor without touching it.

Same-depth connections can recut a floor and are a possible witness-mark source. Removing them does not prove
that a visible physical line was caused by toolpaths. The ideal flat-cutter simulator does not model spindle
tram, runout, stock flatness, deflection or dust under the workpiece.

## Checks and tolerances

The milled-result check uses the height map simulated from **parsed output G-code**, including all tool files.
It compares that result with the drawn boundaries and warns about overcuts and reachable material left behind,
including material accessible through permitted edge relief. Intentional deeper pockets and through-cuts take
precedence when pocket areas overlap.

The XY tolerance is 1.5 simulation cells (normally 0.3 mm at the default 0.2 mm resolution; larger sheets can use
a coarser grid). The Z tolerance is 0.05 mm. Each build reports its actual tolerances. This is a discretized
comparison, not a machine calibration or a guarantee of the physical cutting tolerance.

## Matching layer edges

Declare a correspondence explicitly; arbitrary overlaps between layers are often intentional:

```python
from gcodile import Alignment, Stack
from shapely.geometry import LineString

stack = Stack("frame", machine, layers, alignments=[
    Alignment("top opening", ("cover", "front"), LineString([(30, 40), (30, 47)])),
])
```

Here the line intersects each layer's actual boundary at a witness point. A polygon region can instead select
whole edge sections. The stack checks the resolved geometry after motion cut-outs, in picture coordinates at
the drawn pose. It warns when either selected edge is missing or their Hausdorff distance exceeds `tolerance`
(default 0.1 mm). Choose a region that contains only the matching edges. The check reports differences; it does
not silently move a frame, change a notch or reduce a structural wall thickness.
