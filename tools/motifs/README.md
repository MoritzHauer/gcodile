# Motifs: the shared library

Shapes to place on a layer of an image project (step 2, "Objects" in `gcodile app`, or
`gcodile workflow object-add <project> shared/<name> <layer>`). The private library is `private/motifs/`, which is
gitignored like everything in `private/`.

A motif is any SVG in mm. Its filled areas and closed outlines (any colour) make the shape, holes included
(even-odd). It is used at its drawn size (scale 1) and placed by its centre. Inkscape files work as they are.

The motifs here are drawn for the 4 mm cutter at scale 1: corners rounded, nothing narrower than about 6 mm. Smaller
on the mill means losing detail (the checks say so); on the laser they can be much smaller.
Add one: `gcodile workflow motif-add shared <name> file.svg` (or `private`), or upload it in the app.

On a plate, a motif's colours can become different operations (see [docs/plates.md](../../docs/plates.md)). The
bundled icon sets in `tools/icons/` are read-only; their licences are recorded there.
