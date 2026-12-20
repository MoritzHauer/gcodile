"""The workflow from an image to machine files, one decision at a time.

    image -> 1 shapes -> 2 layers -> 3 material -> 4 process -> 5 simulate and check -> 6 machine files

This is the one operation layer. Every step is a plain function here: the web app (`gcodile app`), the
command line (`gcodile workflow ...`) and Python call the same functions, so an agent runs the same workflow
without the browser. Each step shows what the tools suggest (`suggest`) and lets the user decide otherwise;
the decisions are kept in the project, so the app and an agent can open, change and continue it.

A project is a folder, `projects/<name>/` or the gitignored `private/<name>/`:

  project.json   the state: image, trace settings, layers (shapes, material, machine, process), shape moves,
                 project settings and a history of the decisions. Plain JSON: read it, edit it, rebuild.
  image.<ext>    the input image
  out/           generated: trace and layer previews, one folder per machine with its files, PROJECT.md

Shapes come from tracing the image into tone levels (gcodile.trace). Layers take shapes by level, per role:
  sheet    the layer's material, cut out along its outline (laser cut, or mill profile with tabs)
  top      mill: stays at full height, the rest of the sheet is pocketed: two picture levels on one sheet
  pocket   mill: milled down to the layer's pocket depth
  engrave  laser: engraved (black fill); mill: milled down to the engrave depth
Single shapes can be moved to another layer or role, or left out (`assign`). Layers are listed back to front.
Objects are placed on a layer on top of its shapes (`add_object`): a motif from the shared or the private library
(gcodile.motifs), text, or a traced shape taken out of its level to move it freely (`detach_shape`). Each has a
position, scale, rotation and mirror, and its own combination of effects: on the sheet (added, cut out, or
neither) and on the face (top level, pocket, engrave, engraved outline).
A layer can be moved within the picture's frame (`offset`, see `shift`), and redrawn in Inkscape: export_layer()
writes it as an SVG in mm (one colour per role), import_layer() reads the edited file back into overrides/, and
from then on the drawing replaces the layer's shapes until revert_layer().

Building (`simulate`, `export`) uses the existing toolchain: mill layers become a Stack's layer jobs (G-code,
checks, milled-result simulation) and nested sheet loads with PLAN.md and viewer.html; laser layers become
laser jobs (hand-off SVG, laser checks, burn simulation) and nested sheets; the whole picture is rendered
front and exploded. Every checker reads the written files, never this module's geometry.
"""
from __future__ import annotations

from .build import (
    _build_laser,
    _build_mill,
    _finish_laser,
    _finish_mill,
    _jsonable,
    _rel,
    _state_hash,
    build,
    describe,
    export,
    last_report,
    mill_summary,
    preview_layers,
    project_sheet,
    simulate,
)
from .checks import _mill_checks, _object_checks, check
from .geometry import (
    _DRAWN,
    Made,
    Resolved,
    _mill_tools,
    _object_geom,
    _parse_layer,
    _same,
    _shade,
    apply_objects,
    drawn_layer,
    make,
    millable,
    object_geom,
    picture_frame,
    resolve,
    shift,
)
from .state import (
    _TRACES,
    ENGRAVED,
    FACE_EFFECTS,
    IMAGE_TYPES,
    OBJECTS,
    OVERRIDES,
    ROLE_COLORS,
    ROLES,
    ROOTS,
    SHEET_EFFECTS,
    SMALL,
    STATE,
    THIN,
    VERSION,
    LaserSettings,
    LayerSpec,
    MillSettings,
    ObjectSpec,
    Project,
    TraceSettings,
    WorkflowError,
    _cast,
    _dump,
    _known,
    _log,
    _make,
    check_version,
    get_trace,
    image_path,
    load,
    slug,
    trace_signature,
)
from .steps import (
    _object,
    _offset,
    _set_object_fields,
    add_layer,
    add_motif,
    add_object,
    assign,
    create,
    detach_shape,
    export_layer,
    import_layer,
    layer_svg,
    move_layer,
    remove_layer,
    remove_object,
    reset_shapes,
    revert_layer,
    set_image,
    set_layer,
    set_object,
    set_settings,
    suggest,
    trace,
)
from .suggest import _suggest_material, _suggest_process, _unique_names, suggest_layers, suggestions
from .view import _object_view, _project_ref, _size, library, path_d, projects, summary, view
