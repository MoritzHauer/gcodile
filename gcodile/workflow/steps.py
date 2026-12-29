"""The steps the user decides, one function each (the app's and the CLI's operations)."""
from __future__ import annotations

import math
import re
import shutil
from dataclasses import asdict, fields
from pathlib import Path

from shapely import affinity
from shapely.geometry import box
from shapely.ops import unary_union

from .. import drawing, motifs
from ..config import load_machine
from ..ops import DIRECTIONS
from ..trace import load_image, render_trace
from .geometry import _parse_layer, object_geom, resolve
from .state import (
    FACE_EFFECTS,
    IMAGE_TYPES,
    OBJECTS,
    OVERRIDES,
    ROLE_COLORS,
    ROLES,
    SHEET_EFFECTS,
    STATE,
    LaserSettings,
    LayerSpec,
    MillSettings,
    ObjectSpec,
    Project,
    TraceSettings,
    WorkflowError,
    _cast,
    _known,
    _log,
    get_trace,
    slug,
    trace_signature,
)
from .suggest import _suggest_material, _suggest_process, _unique_names, suggest_layers


def create(folder: Path | str, image: Path | str | None = None, name: str | None = None, width: float | None = None,
           by: str = "python") -> Project:
    """A new project folder with project.json. Under private/ the folder gets a .gitignore first."""
    folder = Path(folder)
    if (folder / STATE).exists():
        raise WorkflowError(f"{folder} already has a {STATE}: open it instead")
    if folder.resolve().parent.name == "private":  # personal projects: never committed
        guard = folder.resolve().parent / ".gitignore"
        if not guard.exists():
            folder.resolve().parent.mkdir(parents=True, exist_ok=True)
            guard.write_text("*\n", encoding="utf-8")
    folder.mkdir(parents=True, exist_ok=True)
    p = Project(folder, name or folder.name)
    if width:
        p.trace.width = float(width)
    _log(p, "new", f"project '{p.name}'", by)
    p.save()
    if image:
        set_image(p, Path(image), by=by)
    return p


def set_image(p: Project, source: Path | str, by: str = "python", name: str | None = None) -> dict:
    """Step 1: take an image into the project (copied as image.<ext>), trace it, suggest layers.
    `name`: the file's original name, for the history (an upload arrives under a temporary one)."""
    source = Path(source)
    if not source.exists():
        raise WorkflowError(f"no image at {source}")
    suffix = source.suffix.lower() or ".png"
    for old in p.folder.glob("image.*"):
        if old.suffix.lower() in IMAGE_TYPES and old.resolve() != source.resolve():
            old.unlink()
    target = p.folder / f"image{suffix}"
    if source.resolve() != target.resolve():
        shutil.copyfile(source, target)
    load_image(target)  # fails here on a file that is not an image
    p.image = target.name
    p.trace.thresholds = None
    _log(p, "image", f"image {name or source.name}", by)
    return trace(p, by=by, _new_image=True)


def trace(p: Project, by: str = "python", _new_image: bool = False, **settings) -> dict:
    """Step 1: trace the image into shapes with these settings (keys of TraceSettings). Changing the number of
    levels or the board makes new layer suggestions; any other change keeps the layers (they take shapes by
    level) but resets single shape moves, since shape ids change."""
    if not p.image:
        raise WorkflowError("no image yet: add one first (step 1)")
    _known(TraceSettings, settings, "trace settings")
    before = asdict(p.trace)
    for k, v in settings.items():
        setattr(p.trace, k, _cast(TraceSettings, k, v))
    if "levels" in settings and "thresholds" not in settings and p.trace.thresholds is not None \
            and len(p.trace.thresholds) != p.trace.levels:
        p.trace.thresholds = None
    if p.trace.thresholds is not None:
        p.trace.levels = len(p.trace.thresholds)
    if p.trace.levels < 1 or p.trace.width <= 0:
        raise WorkflowError("at least one level and a width above 0 mm")
    if p.trace.thresholds and not all(0 < t < 1 for t in p.trace.thresholds):
        raise WorkflowError(f"thresholds are darkness between 0 and 1: {p.trace.thresholds}")
    t = get_trace(p)
    if t is None:
        raise WorkflowError(f"the image {p.image} is missing")
    changed = {k: v for k, v in asdict(p.trace).items() if before[k] != v}
    msg = [f"{len(t.shapes)} shapes in {t.levels} levels, {t.width:g} x {t.height:.0f} mm"]
    new_layers = _new_image or not p.layers or {"levels", "board", "invert"} & set(changed)
    sig = trace_signature(p)
    if new_layers:
        p.layers, p.shapes = suggest_layers(p, t)
        p.shapes_trace = sig
        msg.append(f"suggested {len(p.layers)} layers")
    elif p.shapes_trace != sig:
        if p.shapes:
            msg.append(f"{len(p.shapes)} single shape moves back to the suggestion (the shapes changed)")
        _, p.shapes = suggest_layers(p, t, len(p.layers))
        p.shapes = {k: v for k, v in p.shapes.items() if v.get("layer") is None or v["layer"] in {l.name for l in p.layers}}
        p.shapes_trace = sig
    if not _new_image:  # a new image is logged as such
        _log(p, "trace", ", ".join(f"{k} {v}" for k, v in changed.items()) or "traced again", by)
    p.save()
    p.out.mkdir(parents=True, exist_ok=True)
    render_trace(load_image(p.folder / p.image), t, p.out / "trace.png")
    return {"step": "trace", "message": "; ".join(msg)}


def suggest(p: Project, step: str, count: int | None = None, by: str = "python") -> dict:
    """Apply the tools' suggestion for one step: "trace" (automatic thresholds), "layers" (optionally `count`
    layers; also materials and processes, and thin shapes engraved), "materials", "process", "settings"."""
    t = get_trace(p)
    if step == "trace":
        return trace(p, by=by, thresholds=None)
    if t is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    if step == "layers":
        p.layers, p.shapes = suggest_layers(p, t, count)
        p.shapes_trace = trace_signature(p)
        msg = f"{len(p.layers)} layers: " + ", ".join(l.name for l in p.layers)
    elif step == "materials":
        for l in p.layers:
            _suggest_material(l)
        msg = "; ".join(f"{l.name}: {l.material} {l.thickness:g} mm" for l in p.layers)
    elif step == "process":
        for l in p.layers:
            _suggest_process(l, t)
        msg = "; ".join(f"{l.name}: {l.machine}" for l in p.layers)
    elif step == "settings":
        p.mill, p.laser = MillSettings(), LaserSettings()
        msg = "mill and laser settings back to the defaults"
    else:
        raise WorkflowError(f"nothing to suggest for '{step}' (trace, layers, materials, process, settings)")
    _log(p, "suggest", f"{step}: {msg}", by)
    p.save()
    return {"step": "suggest", "message": msg}


def set_layer(p: Project, layer: int | str, by: str = "python", **changes) -> dict:
    """Steps 2-4: change one layer (keys of LayerSpec): name, color, levels {role: [levels]}, material,
    thickness, machine, pocket_depth, engrave_depth, tool, offset [right, up] in mm (or "dx,dy")."""
    l = p.layer(layer)
    _known(LayerSpec, changes, "layer")
    old_name = l.name
    for k, v in changes.items():
        if k == "levels":
            bad = set(v) - set(ROLES)
            if bad:
                raise WorkflowError(f"unknown roles {', '.join(sorted(bad))} (roles: {', '.join(ROLES)})")
            v = {r: sorted({int(x) for x in v[r]}) for r in ROLES if v.get(r)}
        elif k == "machine" and v:
            load_machine(v)  # unknown ids fail here
        elif k == "offset":
            l.offset = _offset(v)
            continue
        elif k == "drawn":
            raise WorkflowError("a layer is redrawn with import_layer and reverted with revert_layer")
        setattr(l, k, _cast(LayerSpec, k, v))
    if l.name != old_name:
        if not l.name.strip() or sum(o.name == l.name for o in p.layers) > 1:
            l.name = old_name
            raise WorkflowError(f"layer names must be unique and not empty: '{changes['name']}'")
        for mv in p.shapes.values():
            if mv.get("layer") == old_name:
                mv["layer"] = l.name
        for o in p.objects:
            if o.layer == old_name:
                o.layer = l.name
    _log(p, "layer", f"{old_name}: " + ", ".join(f"{k} {v}" for k, v in changes.items()), by)
    p.save()
    return {"step": "layer", "message": f"layer {l.name} changed"}


def _offset(v) -> list[float]:
    try:
        vals = [float(x) for x in (re.split(r"[\s,]+", v.strip()) if isinstance(v, str) else v)]
    except (TypeError, ValueError):
        raise WorkflowError(f"offset: two numbers in mm, right and up, e.g. 0,5 (not {v!r})") from None
    if len(vals) != 2:
        raise WorkflowError(f"offset: two numbers in mm, right and up, e.g. 0,5 (not {v!r})")
    return vals


def add_layer(p: Project, name: str | None = None, by: str = "python") -> dict:
    """Step 2: a new, empty layer in front. Give it shapes with `assign` or level rules with `set_layer`."""
    l = LayerSpec(name or f"layer {len(p.layers) + 1}")
    p.layers.append(l)
    _unique_names(p.layers)
    _suggest_material(l)
    _suggest_process(l, get_trace(p))
    _log(p, "layer", f"added {l.name}", by)
    p.save()
    return {"step": "layer", "message": f"added layer {l.name}"}


def remove_layer(p: Project, layer: int | str, by: str = "python") -> dict:
    l = p.layer(layer)
    p.layers.remove(l)
    if l.drawn:
        (p.folder / l.drawn).unlink(missing_ok=True)
    for mv in p.shapes.values():
        if mv.get("layer") == l.name:
            mv["layer"] = None
    _log(p, "layer", f"removed {l.name}", by)
    p.save()
    return {"step": "layer", "message": f"removed layer {l.name}"}


def move_layer(p: Project, layer: int | str, to: int, by: str = "python") -> dict:
    """Step 2: change the stacking order (0 = back)."""
    l = p.layer(layer)
    p.layers.remove(l)
    to = max(0, min(int(to), len(p.layers)))
    p.layers.insert(to, l)
    _log(p, "layer", f"moved {l.name} to {to}", by)
    p.save()
    return {"step": "layer", "message": f"{l.name} is now layer {to} (0 = back)"}


def assign(p: Project, shapes: list[int], layer: int | str | None, role: str = "sheet", by: str = "python") -> dict:
    """Step 2: put single shapes on a layer with a role, whatever their level says. layer None leaves them out."""
    t = get_trace(p)
    if t is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    if role not in ROLES:
        raise WorkflowError(f"unknown role '{role}' (roles: {', '.join(ROLES)})")
    name = p.layer(layer).name if layer is not None and layer != "" else None
    known = {s.id for s in t.shapes}
    ids = [int(s) for s in shapes]
    bad = [s for s in ids if s not in known]
    if bad:
        raise WorkflowError(f"no shapes {bad} in the trace (ids 0..{max(known, default=0)})")
    sig = trace_signature(p)
    if p.shapes_trace != sig:
        p.shapes, p.shapes_trace = {}, sig
    for s in ids:
        p.shapes[str(s)] = {"layer": name, "role": role}
    what = f"shapes {', '.join(map(str, ids))} -> " + (f"{name} as {role}" if name else "no layer")
    _log(p, "assign", what, by)
    p.save()
    return {"step": "assign", "message": what}


def reset_shapes(p: Project, shapes: list[int] | None = None, by: str = "python") -> dict:
    """Step 2: shapes follow their level again (all of them without `shapes`)."""
    if shapes is None:
        p.shapes = {}
    else:
        for s in shapes:
            p.shapes.pop(str(int(s)), None)
    what = "all shapes" if shapes is None else f"shapes {', '.join(map(str, shapes))}"
    _log(p, "assign", f"{what} follow their level again", by)
    p.save()
    return {"step": "assign", "message": f"{what} follow their level again"}


def layer_svg(p: Project, layer: int | str) -> str:
    """Step 2: the layer as made now (its offset applied) as an SVG to redraw in Inkscape: mm, the page is the
    picture with a margin; one stroke colour per role (red sheet, blue top level, green pocket, black engrave),
    the other layers grey for reference."""
    trace = get_trace(p)
    if trace is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    l = p.layer(layer)
    layers = resolve(p, trace)
    r = next(x for x in layers if x.spec is l)
    frame = box(0, 0, trace.width, trace.height)
    items = [drawing.Drawn(role, f"{l.name}: {role}", r.base[role], ROLE_COLORS[role])
             for role in ROLES if not r.base[role].is_empty]
    ref: list[tuple] = [(o.geom["sheet"], f"layer {o.spec.name}", False, None) for o in layers if o is not r]
    ref += [(g, f"object {o.id} (placed on top, not part of the drawing)", True, "#1f6feb") for o, g in r.objects]
    ref.append((frame.exterior, "the picture's frame", True, None))
    desc = (f"gcodile layer '{l.name}' of the image project '{p.name}'. Red = the sheet (cut out), blue = the top "
            f"level (stays at full height on a mill), green = pocket, black = engrave. Edit the paths of a colour, "
            f"delete them, or draw new ones with that stroke colour; outlines stay closed, a hole is a closed path "
            f"inside another. Save as SVG and load it in the app (2 Layers) or with `gcodile workflow import-layer`.")
    return drawing.page(drawing.frame_of([frame]), slug(l.name), f"{l.name} ({p.name})", desc, items, ref)


def export_layer(p: Project, layer: int | str, path: Path | str | None = None) -> Path:
    """Write layer_svg to a file; default out/layers/<layer>.svg."""
    text = layer_svg(p, layer)
    path = Path(path) if path else p.out / "layers" / f"{slug(p.layer(layer).name)}.svg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def import_layer(p: Project, layer: int | str, svg: str | bytes | Path, by: str = "python",
                 source: str | None = None) -> dict:
    """Step 2: a redrawn layer from an SVG (an exported one, edited). The drawing replaces the layer's shapes,
    with the move it was drawn with, so the offset goes back to 0; revert_layer() brings the shapes back."""
    if isinstance(svg, Path):
        source = source or svg.name
        svg = svg.read_bytes()
    if isinstance(svg, bytes):
        svg = svg.decode("utf-8", errors="replace")
    trace = get_trace(p)
    if trace is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    l = p.layer(layer)
    frame = box(0, 0, trace.width, trace.height)
    geoms, notes = _parse_layer(svg, drawing.frame_of([frame]), l.name)
    outside = unary_union(list(geoms.values())).difference(frame.buffer(0.5)).area
    if outside > 1.0:
        notes.append(f"{outside:.0f} mm² of the drawing lie outside the picture's frame")
    if not l.drawn:
        taken = {o.drawn for o in p.layers}
        name, k = slug(l.name), 1
        while f"{OVERRIDES}/{name}.svg" in taken:
            k += 1
            name = f"{slug(l.name)}-{k}"
        l.drawn = f"{OVERRIDES}/{name}.svg"
    path = p.folder / l.drawn
    path.parent.mkdir(exist_ok=True)
    items = [drawing.Drawn(role, f"{l.name}: {role}", g, ROLE_COLORS[role]) for role, g in geoms.items() if not g.is_empty]
    path.write_text(drawing.page(drawing.frame_of([frame]), slug(l.name), f"{l.name} ({p.name}), redrawn",
                                 f"the redrawn layer '{l.name}' of '{p.name}' (from {source or 'an upload'}).", items,
                                 [(frame.exterior, "the picture's frame", True, None)]), encoding="utf-8")
    moved = any(l.offset)
    l.offset = [0.0, 0.0]
    _log(p, "redraw", f"{l.name} from {source or 'upload'} ({geoms['sheet'].area:.0f} mm²)", by)
    p.save()
    msg = f"{l.name}: the drawing replaces its shapes ({geoms['sheet'].area:.0f} mm² sheet)"
    if moved:
        msg += "; the move is part of the drawing now (offset 0)"
    return {"step": "redraw", "message": msg + "".join(f"; {n}" for n in notes), "notes": notes}


def revert_layer(p: Project, layer: int | str, by: str = "python") -> dict:
    """Step 2: the layer takes its shapes again; the drawing is deleted."""
    l = p.layer(layer)
    if not l.drawn:
        raise WorkflowError(f"layer {l.name} is not redrawn")
    (p.folder / l.drawn).unlink(missing_ok=True)
    l.drawn = ""
    _log(p, "revert", f"{l.name}: its shapes again", by)
    p.save()
    return {"step": "revert", "message": f"{l.name} takes its shapes again"}


def add_object(p: Project, source: str, layer: int | str, by: str = "python", **fields_) -> dict:
    """Step 2: place a motif (`shared/<name>`, `private/<name>`) or text (`text:<words>`) on a layer. Without x, y
    it goes to the middle of the picture; the other fields are those of ObjectSpec (sheet, face, scale, ...)."""
    l = p.layer(layer)
    trace = get_trace(p)
    base = source.split(":", 1)[1] if ":" in source else source.split("/")[-1]
    stem = slug(base)[:20] or "object"
    taken = {o.id for o in p.objects}
    oid, k = stem, 1
    while oid in taken:
        k += 1
        oid = f"{stem}-{k}"
    o = ObjectSpec(oid, source, l.name, x=trace.width / 2 if trace else 0.0, y=trace.height / 2 if trace else 0.0)
    _set_object_fields(o, fields_)
    object_geom(p, o)  # the source must exist
    p.objects.append(o)
    _log(p, "object", f"added {oid} ({source}) on {l.name}", by)
    p.save()
    return {"step": "object", "message": f"{oid} placed on {l.name}", "id": oid}


def _object(p: Project, oid: str) -> ObjectSpec:
    for o in p.objects:
        if o.id == oid:
            return o
    raise WorkflowError(f"no object '{oid}' (objects: {', '.join(o.id for o in p.objects) or 'none'})")


def _set_object_fields(o: ObjectSpec, changes: dict) -> None:
    _known(ObjectSpec, changes, "object")
    for k in ("id", "source", "shape"):
        if k in changes:
            raise WorkflowError(f"object: '{k}' cannot be changed (place a new object instead)")
    for k, v in changes.items():
        if k in ("x", "y", "scale", "rotate", "outline", "size"):
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise WorkflowError(f"object {o.id}: {k} must be a number, not {v!r}") from None
        elif k == "mirror":
            v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
        elif k == "face":
            v = [x for x in (re.split(r"[\s,+]+", v) if isinstance(v, str) else v) if x]
            bad = [x for x in v if x not in FACE_EFFECTS]
            if bad:
                raise WorkflowError(f"object {o.id}: unknown face effects {bad} (face: {', '.join(FACE_EFFECTS)})")
            v = [x for x in FACE_EFFECTS if x in v]
        elif k == "sheet":
            v = "" if v in (None, "none") else str(v)
            if v not in SHEET_EFFECTS:
                raise WorkflowError(f"object {o.id}: sheet is add, cut or none (not {v!r})")
        setattr(o, k, v)
    if o.scale <= 0 or o.size <= 0 or o.outline <= 0:
        raise WorkflowError(f"object {o.id}: scale, size and outline must be above 0")
    if o.sheet == "cut" and o.face:
        raise WorkflowError(f"object {o.id}: a cut-out has no face to {' or '.join(o.face)}: choose add or none")
    if "top" in o.face and "pocket" in o.face:
        raise WorkflowError(f"object {o.id}: top level and pocket exclude each other")


def set_object(p: Project, oid: str, by: str = "python", **changes) -> dict:
    """Step 2: change a placed object: layer, x, y, scale, rotate, mirror, sheet (add, cut, none), face (top,
    pocket, engrave, outline: any that fit together), outline width, size (text), color."""
    o = _object(p, oid)
    if "layer" in changes:
        changes["layer"] = p.layer(changes["layer"]).name
    old = ObjectSpec(**{f.name: getattr(o, f.name) for f in fields(ObjectSpec)})
    try:
        _set_object_fields(o, changes)
    except WorkflowError:
        for f in fields(ObjectSpec):
            setattr(o, f.name, getattr(old, f.name))
        raise
    _log(p, "object", f"{oid}: " + ", ".join(f"{k} {v}" for k, v in changes.items()), by)
    p.save()
    return {"step": "object", "message": f"{oid} changed"}


def remove_object(p: Project, oid: str, by: str = "python") -> dict:
    """Step 2: take an object away. One taken from a traced shape gives the shape back to its level."""
    o = _object(p, oid)
    p.objects.remove(o)
    if o.source.startswith(f"file:{OBJECTS}/"):
        (p.folder / o.source[5:]).unlink(missing_ok=True)
    if o.shape is not None and p.shapes.get(str(o.shape), {}).get("why", "").endswith(f"object {oid}"):
        del p.shapes[str(o.shape)]
    _log(p, "object", f"removed {oid}", by)
    p.save()
    return {"step": "object", "message": f"removed {oid}" + (f"; shape {o.shape} follows its level again"
                                                              if o.shape is not None else "")}


def detach_shape(p: Project, shape: int, by: str = "python") -> dict:
    """Step 2: take a traced shape out of its level and make it an object (to move, turn or scale it): a copy
    in objects/, placed where it was, on the layer and in the role it had."""
    t = get_trace(p)
    if t is None:
        raise WorkflowError("no shapes yet: add an image first (step 1)")
    s_ = next((s for s in t.shapes if s.id == int(shape)), None)
    if s_ is None:
        raise WorkflowError(f"no shape {shape} in the trace")
    on = [(r, role) for r in resolve(p, t) for role, ids in r.ids.items() if s_.id in ids]
    if not on:
        raise WorkflowError(f"shape {shape} is on no layer: put it on one first")
    r, role = on[-1]
    x0, y0, x1, y1 = s_.geom.bounds
    stem, taken, k = f"shape-{s_.id}", {o.id for o in p.objects}, 1
    oid = stem
    while oid in taken:
        k += 1
        oid = f"{stem}-{k}"
    (p.folder / OBJECTS).mkdir(exist_ok=True)
    rel = f"{OBJECTS}/{oid}.svg"
    centred = affinity.translate(s_.geom, -(x0 + x1) / 2, -(y0 + y1) / 2)
    (p.folder / rel).write_text(drawing.page(drawing.frame_of([centred]), oid, f"shape {s_.id} of {p.name}",
                                             "a traced shape, placed as an object.",
                                             [drawing.Drawn(oid, oid, centred, "#000000")], []), encoding="utf-8")
    o = ObjectSpec(oid, f"file:{rel}", r.spec.name, x=(x0 + x1) / 2, y=(y0 + y1) / 2,
                   sheet="add" if role == "sheet" else "", face=[] if role == "sheet" else [role],
                   color=t.colors[s_.level] if role == "top" else "", shape=s_.id)
    sig = trace_signature(p)
    if p.shapes_trace != sig:
        p.shapes, p.shapes_trace = {}, sig
    p.shapes[str(s_.id)] = {"layer": None, "role": "sheet", "why": f"placed as object {oid}"}
    p.objects.append(o)
    _log(p, "object", f"shape {s_.id} -> object {oid} on {r.spec.name} ({role})", by)
    p.save()
    return {"step": "object", "message": f"shape {s_.id} is object {oid} now: move, turn or scale it", "id": oid}


def add_motif(library: str, name: str, svg: str | bytes, by: str = "python") -> dict:
    """Put an SVG into the shared (gcodile/data/tools/motifs) or private (private/motifs) motif library."""
    try:
        mid = motifs.add(library, name, svg)
    except motifs.MotifError as e:
        raise WorkflowError(str(e)) from None
    return {"step": "motif", "message": f"motif {mid} added", "id": mid}


def set_settings(p: Project, mill: dict | None = None, laser: dict | None = None, by: str = "python") -> dict:
    """Step 4: project settings for the mill (cut tool, rpm, stepdown, feed, plunge, direction, overcut,
    margin, round) and the laser (burn preview mode, beam, dpi, power, burn factor; min_gap; margin)."""
    for obj, cls, d in ((p.mill, MillSettings, mill or {}), (p.laser, LaserSettings, laser or {})):
        _known(cls, d, cls.__name__)
        for k, v in d.items():
            if cls is MillSettings and k == "rpm" and v not in (None, ""):
                try:
                    number = float(v)
                except (TypeError, ValueError):
                    raise WorkflowError("rpm must be a positive integer") from None
                if not math.isfinite(number) or number <= 0 or not number.is_integer():
                    raise WorkflowError("rpm must be a positive integer")
            if cls is MillSettings and k == "direction" and v not in DIRECTIONS:
                raise WorkflowError(f"direction: {' or '.join(DIRECTIONS)}, not {v!r}")
            setattr(obj, k, _cast(cls, k, v))
    changes = {**(mill or {}), **(laser or {})}
    _log(p, "settings", ", ".join(f"{k} {v}" for k, v in changes.items()), by)
    p.save()
    return {"step": "settings", "message": "settings changed"}
