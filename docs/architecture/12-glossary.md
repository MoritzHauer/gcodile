# 12. Glossary

| Term | Meaning |
|---|---|
| Air frame | An optional pass at the start of a mill file that traces the outer bound of the cuts 3 mm above the stock, so the human can see where the job will go |
| Checker | `gcodile check` and `gcodile/check.py`: rules applied to a parsed G-code file, independent of how the file was made |
| Finding | One result of a check, with a level (`ERROR`, `WARNING`, `INFO`) and text (`problems.Finding`; `check.Finding` still works). A file with an `ERROR` does not run |
| Generator | Code that turns a design into moves: the operations in `ops.py`, `vcarve.py`, `inlay.py`, `stack.py`, `plate.py` and friends |
| GEOS | The C/C++ geometry library behind shapely: offsets, booleans, buffers |
| Job | One piece of stock, one machine, a list of operations (`gcodile/job.py`); built into one `.nc` file per tool |
| Kind | A machine kind, `mill` or `laser`. Code may depend on the kind, never on a concrete machine |
| Medial axis | The lines equally far from two parts of an outline; a V-bit along them cuts both walls at once (`gcodile/medial.py`) |
| Milled result | The design compared with what the simulated G-code leaves (`gcodile/milled.py`) |
| Operation | A class with `generate(job) -> Toolpath`, for example `Profile`, `Pocket`, `VCarve` |
| Plate | One board with icons, letters and shapes, each colour one operation (`gcodile/plate.py`) |
| Profile (machine) | `gcodile/data/machines/<id>.toml`: the data of one concrete machine |
| Setup sheet | `SETUP.md`: machine, stock, tool, zero point, check results, for the human at the machine |
| Sheet load | One board in the nesting plan, with the parts milled from it in one setup (`gcodile/plan.py`) |
| Stack | A layered project: several boards cut separately and assembled back to front (`gcodile/stack.py`) |
| Stepdown | The largest depth a cutter takes in one pass |
| Sweep, engagement | The exact check of how deep a V-bit bites along each move (`gcodile/sweep.py`, `check.vbit_engagement`) |
| Toolpath | The moves of one tool (`gcodile/toolpath.py`), turned into G-code by `gcodile/post.py` |
| V-carve | Cutting a region with a V-bit, as deep as the region is wide, up to a maximum depth (`gcodile/vcarve.py`) |
| V-inlay | Two boards from one drawing: a pocket and a mirrored plug cut with the same V-bit and glued together (`gcodile/inlay*.py`) |
| `VERIFY`, `ESTIMATE` | Marks on profile values that are an assumption or a rough number, not a measured fact |
| Workflow | The image-to-machine-files steps in `gcodile/workflow/`, shared by `gcodile workflow`, the app and Python |
