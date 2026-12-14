# Shapeoko 3 XXL

Machine profile: `gcodile/data/machines/shapeoko-3-xxl.toml`. The procedure below is the one at the FLKA
makerspace, condensed from its course slides and checklist (the originals
are the makerspace's, German, and not in this repo). The checklist does not replace the machine introduction.

## Facts
- 3-axis gantry mill for soft materials: wood, plastics, aluminium only with care
- Work area ~820 × 820 × 70 mm, clamping area 880 × 880 × 70 mm
- Little rigidity: start with conservative feeds
- Spindle: **Mafell FM 1000 PV**, 4 000–25 000 rpm, switched on and set **by hand** (no M3)
- Collet chuck **ER16**, collets 1, 2, 3, 4, 5, 6, 8, 10 mm. For odd shanks use the next size up (e.g. 4 mm for 3.175 mm).
- Controller: Grbl (`/dev/ttyACM0`, 115200 baud), operated through CNCjs (FLKA: also reachable via x.flka.space)
- Arcs: Grbl runs G2/G3 with I J centres in the XY plane (G17) and splits them into chords of its arc tolerance
  (`$12`, default 0.002 mm). gcodile writes lines unless a job asks for arcs (`--arcs`, not yet tried on this machine)
- Homing goes to the **back right top** corner

## Procedure
1. Switch on "CNC Shapeoko" in the **Labnet** (kitchen display or x.flka.space), then press the **green button** at the bottom right of the machine. Wait for the PC and the interface.
2. Check that the spoilboard is flat. Sand it briefly if it isn't. Clamp the stock:
   - **screws** (max 18 mm into the spoilboard, never in the toolpath), or
   - **double-sided tape** (vacuum first, use plenty; not for metal)
3. CNCjs: connect (Grbl, `/dev/ttyACM0`, 115200), then **Unlock**, then **Homing**. *From here on the machine moves.*
4. Jog the spindle to the front. Insert the cutter:
   - collets are in the top drawer of the Isel CNC, the wrenches are there too
   - the collet must **click** into the nut
   - clamp the cutter as short as possible
   - check the speed dial, then mount the dust shoe
5. Set the work zero: X/Y where the setup sheet says (the front-left stock corner, or for a stack layer the front-left corner of the cut's outer edge, where the cutter reaches furthest left and front; the setup sheet says how far that lies from the stock corner), then Z on the stock top (paper between cutter and stock). Use **Zero out work offset** on each axis. Raise Z a bit.
6. Load the G-code (USB stick, network share "Felicia", or upload via x.flka.space).
7. Turn on the dust extraction (never for metal), switch the spindle on (switch up), close the enclosure, press **Play**.
8. **Stay with the machine** (fire risk). If something goes wrong: **Pause** or the **E-stop**.
9. Afterwards: spindle off, extraction off, jog out of the way, take out the stock and the cutter, vacuum the machine, switch off in the Labnet. The PC shuts down by itself.

## CNCjs tips
- **Before starting:** the G-code widget shows Min/Max/Dimension per axis after loading. *Z min* is the deepest cut and must match the setup sheet. The visualizer shows the path in 3D.
- **While running:** the Axes widget shows work and machine position, and the Grbl widget shows the current feed rate.
- **Feed override** (Grbl widget: −10 %, −1 %, 100 %, +1 %, +10 %) changes the feed live. Spindle overrides do nothing here, because the spindle isn't controlled by Grbl.
- **Machine settings:** type `$$` in the console (`$110`–`$112` max rates, `$120`–`$122` acceleration, `$130`–`$132` travel, `$20` soft limits), `$G` for the modal state, `$#` for the stored work offsets. **Only read, never change** (`$110=…` changes the shared lab machine).
- **Z warning:** Z jogs with the same step size as X/Y. With a 100 mm step, one click on Z− drives the cutter into the stock. Use big steps first, then small ones.

## Troubleshooting
| Symptom | Likely cause | Fix |
|---|---|---|
| Jog buttons do nothing after homing, `error:15` in the console | Jog target beyond travel: after homing the machine sits at X+/Y+/Z+ max, and Grbl rejects the whole move | Jog in the **minus** direction (Y− = towards the front) with a small step (10 mm) |
| Job does not start, or stops right after the first lines, with no error | A line too long for the sender: CNCjs only sends a line once it fits in GRBL's 128-byte receive buffer | Rebuild the file with current gcodile (no line over 70 characters); `gcodile check` reports a long line as an error |
| Jog buttons greyed out | A loaded program is paused or running | Press **Stop** next to "Upload G-Code" |
| State shows *Alarm* | Grbl is locked | **Unlock** (`$X`) |
| `ALARM:2` right after **Play**, nothing moved | Soft limit: a move of the file lies beyond the machine's travel. Usually the file goes below X0/Y0 (negative X/Y) and the zero sits close to the front-left travel limit | **Unlock** clears the alarm. Run `gcodile check` on the file: it reports moves below X0/Y0 as an error. Zero X/Y on the front-left corner of the cut (rebuild with gcodile), or move the stock and its zero away from the front-left limit |
| State shows *Hold* / *Door* | Paused, or the door switch reports open | Close the enclosure, then **Resume** (`~`) |
| Keyboard jogging does nothing | Keypad jogging is off | Enable the keypad icon in the Axes widget, then click into the page |
| Connection drops mid-job | Known FLKA issue | Pause and resume. If that fails: spindle off, red main switch off, wait 1 min, on again, connect, Unlock, Homing, restart the job. The work zero stays stored. |
| Machine switched itself off / E-stop | – | **Reset** (top right), then Unlock and Homing again |

Console test (safe right after homing, since the spindle is at the top): `$J=G91 G21 Y-10 F1000` moves 10 mm towards the front.

## FLKA tool table (from the checklist, = presets in `gcodile/data/tools/mill.toml`)
| Material | Cutter | Flutes | rpm | Feed mm/min | Stepdown mm |
|---|---|---|---|---|---|
| Wood | 2 mm | 2 | 24 000 | 500 | 2 |
| Wood | 4 mm | 2 | 24 000 | 1000 | 4 |
| Wood | 6 mm | 2 | 24 000 | 1000 | 6 |
| Wood | 8 mm | 2 | 20 000 | 700 | 6 |
| Rigid foam | 5 mm | 3 | 24 000 | 2000 | 10 |
| Aluminium | 3 mm | 1 | 24 000 | 500 | 0.2 |

These are suggestions. The feed may be raised carefully during a run. Questions go to Slack `#cnc`.
