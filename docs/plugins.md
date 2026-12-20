# Operation plugins (`gcodile.ops`)

An operation kind beyond the built-in ones (`cut_out`, `cut_hole`, `pocket`, `engrave`, `vcarve`, `drill`) can come
from another Python package, as an experiment that runs on the Python engine only
([adapters.md](architecture/target/adapters.md), "An operation, as an experiment"). The registry is
`gcodile/opkinds.py`; `gcodile.opkinds.capabilities()` is `capabilities.ops` of `engine.hello`, so a plugin's kind
shows up in every adapter's form without a change there.

The plugin's `pyproject.toml` names the kind in the `gcodile.ops` entry-point group. The entry point's name is the
kind's name; it points at an `OpKind` or at a callable without arguments that returns one:

```toml
[project.entry-points."gcodile.ops"]
slot = "gcodile_slot:SLOT"
```

```python
# gcodile_slot.py
from gcodile.opkinds import OpKind, Param
from gcodile.ops import Trace

def _slot(op, ctx):
    """op: the job document's operation with every parameter checked and its default filled in;
    ctx: OpInput(cutter, thickness, tabs, overcut). Returns op objects with generate(job) -> Toolpath."""
    return [Trace(op["lines"], ctx.cutter, op["depth"], label=op.get("label") or "slot")]

SLOT = OpKind("slot", "Slot", "mill", "lines", "A groove along the lines.",
              {"depth": Param("number", "How deep.", unit="mm", exclusive_minimum=0, maximum=20, default=2.0,
                              required=True)},
              _slot)
```

Rules the loader holds to (`opkinds.plugin_findings()` reports each as a WARNING, the engine goes on):
- Plugins load the first time the registry is asked, not when gcodile is imported.
- A plugin that fails to import, gives something that is not an `OpKind`, names another kind than its entry point,
  or whose description breaks `gcodile/data/schemas/opkind.schema.json` (a default outside its own limits too) is
  left out (`job.ops.plugin_broken`).
- A plugin never replaces a kind that is already there, a built-in above all, nor another plugin's
  (`job.ops.plugin_clash`).
- A plugin's factory that raises something other than `InputError` becomes one plain ERROR sentence naming the
  plugin, not a traceback.
