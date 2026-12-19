"""Controller dialects as data (ADR 0013): `gcodile/dialect.py`, the shipped `grbl.toml`, and the writer, reader,
checker, profiles and settings that follow `mill.dialect`."""
from dataclasses import FrozenInstanceError, replace
from types import MappingProxyType

import pytest

from gcodile import Job, Stock, check, config, gcode, inlay, post, settings
from gcodile.config import load_machine, load_tools
from gcodile.dialect import (
    Dialect,
    DialectError,
    dialect_toml,
    list_dialects,
    load_dialect,
    parse_dialect_toml,
)
from gcodile.job import resolved
from gcodile.model.errors import InputError, UnknownName
from gcodile.toolpath import Move, Toolpath

GRBL_TOML = dialect_toml("grbl")
MACHINE = load_machine("shapeoko-3-xxl")
TOOLS = load_tools("mill")


def with_(old: str, new: str, text: str = GRBL_TOML) -> str:
    assert old in text, old
    return text.replace(old, new, 1)


# ---------------------------------------------------------------- the shipped dialect

def test_grbl_is_shipped_and_reproduces_todays_words():
    assert list_dialects() == ["grbl"]
    d = load_dialect("grbl")
    assert load_dialect() is d                       # read once per id
    assert d.id == "grbl" and d.source == GRBL_TOML
    assert (d.format.decimals, d.format.max_line, d.format.comment) == (3, 70, "paren")
    assert d.program.preamble == ("G21 G90 G17 G94",) and d.program.postamble == ("G0 X0 Y0",)
    assert d.program.end == "M2" and d.program.end_word == ("M", 2.0)
    assert (d.dwell.word, d.dwell.unit, d.dwell.seconds(3)) == ("G4 P{t}", "s", 3)
    assert (d.spindle.on, d.spindle.off, d.spindle.spin_up_s) == ("M3 S{rpm}", "M5", 3)
    assert d.arcs.expressible
    assert d.strict.g == (0, 1, 4, 17, 21, 90, 94) and d.strict.m == (2, 3, 5) and d.strict.letters == "GMXYZFSP"
    assert d.lenient.pass_g == (4, 17, 94, 54, 40, 49, 80) and d.lenient.ignore_letters == "NT"
    assert d.provenance["spindle.spin_up_s"].flag == "ESTIMATE"
    # the reader's module constants are the grbl dialect's
    assert gcode.MAX_LINE == 70 and d.strict.g == gcode.STRICT_G and d.strict.m == gcode.STRICT_M


def test_unknown_dialect_and_wrong_file_name():
    with pytest.raises(UnknownName, match="unknown dialect 'fluidnc'"):
        dialect_toml("fluidnc")
    with pytest.raises(DialectError, match="does not match the file name"):
        parse_dialect_toml(GRBL_TOML, expected_id="fluidnc")
    assert issubclass(DialectError, InputError)


@pytest.mark.parametrize("old, new, why", [
    ("schema = 1", "schema = ", "not valid TOML"),
    ("schema = 1", "extra = 1\nschema = 1", "dialect: unknown key 'extra'"),
    ("schema = 1\n", "", "dialect: missing key 'schema'"),
    ("schema = 1", "schema = 2", "schema must be 1"),
    ("schema = 1", "schema = true", "schema must be a whole number"),
    ('id = "grbl"', 'id = "Grbl"', "id must be lower-case"),
    ('id = "grbl"', 'id = 1', "id must be text"),
    ("[arcs]", "[arcs]\nwhat = 1", r"\[arcs\]: unknown key 'what'"),
    ("expressible = true", "expressible = 1", "arcs.expressible must be true or false"),
    ("[format]", "[formats]\n[format]", "dialect: unknown key 'formats'"),
    ("decimals = 3", "decimals = 0", "format.decimals must be from 1 to 8"),
    ("decimals = 3", "decimals = 9", "format.decimals must be from 1 to 8"),
    ("decimals = 3", "decimals = 3.0", "format.decimals must be a whole number"),
    ("max_line = 70", "max_line = 71", "format.max_line must be at most 70"),
    ("max_line = 70", "max_line = 63", "format.max_line must be at least 64"),
    ('comment = "paren"', 'comment = "hash"', "format.comment must be"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G90 G17"]', "program.preamble must set G21"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G17"]', "program.preamble must set G90"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90 X0"]', "program.preamble must not move"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = "G21 G90"', "program.preamble must be a list of lines"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90 é"]', r"program.preamble\[0\] must be one"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21\\nG90"]', r"program.preamble\[0\] must be one"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90", "  "]', r"program.preamble\[1\] must be one"),
    # comments do not count: neither for G21/G90 nor as a move
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["(G21 G90)"]', "program.preamble must set G21"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 ; G90"]', "program.preamble must set G90"),
    # mm and absolute only
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90 G20"]', r"program.preamble must not set G20 \(inches\)"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90", "g91"]',
     r"program.preamble must not set G91 \(relative moves\)"),
    # an ASCII control character is a line break to the reader (str.splitlines): \v \f \x1c-\x1e, and \r, DEL
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90\\u000bG17"]', r"program.preamble\[0\] must be one"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90\\fG17"]', r"program.preamble\[0\] must be one"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90\\u001cG17"]', r"program.preamble\[0\] must be one"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90\\u001eG17"]', r"program.preamble\[0\] must be one"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90\\rG17"]', r"program.preamble\[0\] must be one"),
    ('preamble = ["G21 G90 G17 G94"]', 'preamble = ["G21 G90\\u007f"]', r"program.preamble\[0\] must be one"),
    ('off = "M5"', 'off = "M5\\u000c"', "spindle.off must be one non-empty line"),
    ('word = "G4 P{t}"', 'word = "G4\\u000bP{t}"', "dwell.word must be one non-empty line"),
    ('postamble = ["G0 X0 Y0"]', "postamble = [1]", r"program.postamble\[0\] must be text"),
    ('end = "M2"', 'end = "M30"', "program.end must be one M word of read.strict.m"),
    ('end = "M2"', 'end = "M2 M5"', "program.end must be one M word"),
    ('end = "M2"', 'end = "G0"', "program.end must be one M word"),
    ('end = "M2"', 'end = "M2 X"', "program.end must be one M word"),
    ('unit = "s"', 'unit = "min"', "dwell.unit must be"),
    ('word = "G4 P{t}"', 'word = "G4 P1"', "dwell.word must hold"),
    ('on = "M3 S{rpm}"', 'on = "M3 S18000"', "spindle.on must hold"),
    ('off = "M5"', 'off = ""', "spindle.off must be one non-empty line"),
    ("spin_up_s = 3", "spin_up_s = -1", "spindle.spin_up_s must be 0 or more"),
    ("spin_up_s = 3", 'spin_up_s = "3"', "spindle.spin_up_s must be a number"),
    ("spin_up_s = 3", "spin_up_s = nan", "spindle.spin_up_s must be a number"),
    ("spin_up_s = 3", "spin_up_s = inf", "spindle.spin_up_s must be a number"),
    ("g = [0, 1, 4, 17, 21, 90, 94]", "g = [0, 1, 2, 4, 17, 21, 90, 94]", "read.strict.g must not hold G2"),
    ("g = [0, 1, 4, 17, 21, 90, 94]", "g = [0, 1, 3, 4, 17, 21, 90, 94]", "read.strict.g must not hold G3"),
    ("g = [0, 1, 4, 17, 21, 90, 94]", 'g = [0, "1"]', r"read.strict.g\[1\] must be a number"),
    ("g = [0, 1, 4, 17, 21, 90, 94]", "g = 0", "read.strict.g must be a list of numbers"),
    ('letters = "GMXYZFSP"', 'letters = "GMXYZFSPI"', "read.strict.letters must not hold I"),
    ('letters = "GMXYZFSP"', 'letters = "GMXYZFSPJ"', "read.strict.letters must not hold J"),
    ('letters = "GMXYZFSP"', 'letters = "gm"', "read.strict.letters must be upper-case"),
    ("m = [2, 3, 5]", "m = [3, 5]", "program.end must be one M word of read.strict.m"),
    ("[read.lenient]", "[read.loose]\n[read.lenient]", r"\[read\]: unknown key 'loose'"),
    ('ignore_letters = "NT"\n', "", r"\[read.lenient\]: missing key 'ignore_letters'"),
    ('"dwell.unit" = { note = "Grbl 1.1 reads the P of G4 as seconds" }',
     '"dwell.unit" = { note = "x", flag = "MAYBE" }', "provenance.dwell.unit.flag must be"),
    ('"dwell.unit" = { note = "Grbl 1.1 reads the P of G4 as seconds" }',
     '"dwell.unit" = { note = "x", source = "y" }', "provenance.dwell.unit has unknown key"),
    ('"dwell.unit" = { note = "Grbl 1.1 reads the P of G4 as seconds" }',
     '"dwell.unit" = 3', "provenance.dwell.unit must be a table or a string"),
])
def test_every_rule_of_adr_0013_refuses(old, new, why):
    with pytest.raises(DialectError, match=why):
        parse_dialect_toml(with_(old, new))


@pytest.mark.parametrize("letter", list("GMXYZIJKRFSP"))
def test_the_reader_never_drops_a_meaningful_letter(letter):
    with pytest.raises(DialectError, match=f"must not hold {letter}"):
        parse_dialect_toml(with_('ignore_letters = "NT"', f'ignore_letters = "N{letter}"'))


def test_the_line_floor_follows_arcs_and_the_title_must_say_something():
    no_arcs = with_("expressible = true", "expressible = false")
    assert parse_dialect_toml(with_("max_line = 70", "max_line = 48", no_arcs)).format.max_line == 48
    with pytest.raises(DialectError, match="at least 48"):
        parse_dialect_toml(with_("max_line = 70", "max_line = 47", no_arcs))
    blank = "\n".join('title = "   "' if line.startswith("title = ") else line for line in GRBL_TOML.splitlines())
    with pytest.raises(DialectError, match="title must not be empty"):
        parse_dialect_toml(blank)
    assert parse_dialect_toml(with_('end = "M2"', 'end = "m2"')).program.end_word == ("M", 2.0)


def test_preamble_comments_are_kept_but_never_read_as_words():
    pre = 'preamble = ["G21 G90 G17 G94"]'
    d = parse_dialect_toml(with_(pre, 'preamble = ["G21 G90 (X0 G20) ; G91 Y5", "G21\\tG90"]'))
    assert d.program.preamble == ("G21 G90 (X0 G20) ; G91 Y5", "G21\tG90")    # a tab is no line break


def test_no_shipped_dialect_is_missing_data(tmp_path, monkeypatch):
    from gcodile import dialect

    assert config.MissingData is dialect.MissingData
    for empty in (tmp_path, tmp_path / "gone"):
        monkeypatch.setattr(dialect, "DIALECTS_DIR", empty)
        with pytest.raises(dialect.MissingData, match="no dialects found"):
            list_dialects()
        with pytest.raises(dialect.MissingData):
            dialect_toml("grbl")
    (tmp_path / "notes.txt").write_text("not a dialect", encoding="utf-8")
    (tmp_path / "old.toml").mkdir()                                   # a folder named like a file is none
    monkeypatch.setattr(dialect, "DIALECTS_DIR", tmp_path)
    with pytest.raises(dialect.MissingData):
        list_dialects()


def test_a_loaded_dialect_cannot_be_changed():
    d = load_dialect("grbl")
    assert isinstance(d.provenance, MappingProxyType)
    with pytest.raises(TypeError):
        d.provenance["spindle.spin_up_s"] = d.provenance["dwell.unit"]
    with pytest.raises(FrozenInstanceError):
        d.format.max_line = 80
    assert isinstance(parse_dialect_toml(GRBL_TOML).provenance, MappingProxyType)
    assert load_dialect("grbl").format.max_line == 70


def test_the_reader_takes_ascii_digits_only():
    """A Unicode decimal digit is no number (`float("١")` would read it): the word is not understood, as in the
    Rust reader (`test_native_parse_reads_only_ascii_digits_like_python`)."""
    prog = gcode.parse("G21 G90\nG0 Z5\nG0 X١\nG1 X1 Y３ F100\nM2\n", strict=True)
    assert prog.problems == ["line 3: not understood: 'G0 X١'", "line 4: not understood: 'G1 X1 Y３ F100'"]
    assert [s.end for s in prog.segments] == [(0.0, 0.0, 5.0), (1.0, 0.0, 5.0)]


# ---------------------------------------------------------------- a dialect other than Grbl

# ms dwells, semicolon comments, M30 at the end, a 64-character line limit, 4 decimals
OTHER_TOML = GRBL_TOML
for _old, _new in [('id = "grbl"', 'id = "test-other"'), ('title = "Grbl 1.1', 'title = "Test controller, not Grbl'),
                   ("decimals = 3", "decimals = 4"), ("max_line = 70", "max_line = 64"),
                   ('comment = "paren"', 'comment = "semicolon"'), ('unit = "s"', 'unit = "ms"'),
                   ('end = "M2"', 'end = "M30"'), ("m = [2, 3, 5]", "m = [2, 3, 5, 30]")]:
    OTHER_TOML = with_(_old, _new, OTHER_TOML)
OTHER = parse_dialect_toml(OTHER_TOML, expected_id="test-other")


@pytest.fixture
def other(monkeypatch):
    """`test-other` as if it were shipped, for the writer and the checker."""
    def load(name: str = "grbl") -> Dialect:
        return OTHER if name == "test-other" else load_dialect(name)
    monkeypatch.setattr(post, "load_dialect", load)
    monkeypatch.setattr(check, "load_dialect", load)
    monkeypatch.setattr(gcode, "load_dialect", load)
    return replace(MACHINE, mill=replace(MACHINE.as_mill(), dialect="test-other", spindle_control="gcode"))


def _toolpath() -> Toolpath:
    moves = [Move(10.12346, 10.0, 5.0), Move(10.12346, 10.0, -0.5, 50.0), Move(20.0, 10.0, -0.5, 180.0),
             Move(20.0, 10.0, 5.0)]
    return Toolpath("flat-4mm-2f", 18000, moves, label="a label " + "long " * 20)


def test_the_writer_uses_the_machines_dialect(other):
    job = resolved(Job(name="p", machine=other, stock=Stock(50, 50, 10), air_frame=True))
    text = post.to_gcode(job, [_toolpath()], arcs=False)
    lines = text.splitlines()
    assert lines[0] == "; Job: p" and not any(line.startswith("(") for line in lines)
    assert "G21 G90 G17 G94" in lines
    assert "M3 S18000" in lines and "G4 P3000" in lines        # spin-up 3 s and the frame wait in ms
    assert lines.count("G4 P3000") == 2
    assert "X10.1235" in text                                   # 4 decimals by default
    assert lines[-3:] == ["G0 X0 Y0", "M5", "M30"]
    assert max(len(line) for line in lines) <= 64              # the long label wrapped to the dialect's limit
    prog = gcode.parse(text, strict=True, dialect=OTHER)
    assert prog.problems == [], prog.problems
    # the same job on Grbl: today's words
    grbl_job = resolved(Job(name="p", machine=MACHINE, stock=Stock(50, 50, 10), air_frame=True))
    grbl = post.to_gcode(grbl_job, [_toolpath()], arcs=False)
    assert grbl.splitlines()[0] == "(Job: p)" and "G4 P3" in grbl.splitlines() and grbl.splitlines()[-1] == "M2"


def test_a_dialect_without_arcs_refuses_arc_output(monkeypatch):
    flat = parse_dialect_toml(with_('id = "test-other"', 'id = "test-flat"',
                                    with_("expressible = true", "expressible = false", OTHER_TOML)))
    monkeypatch.setattr(post, "load_dialect", lambda name="grbl": flat)
    job = resolved(Job(name="p", machine=replace(MACHINE, mill=replace(MACHINE.as_mill(), dialect="test-flat")),
              stock=Stock(50, 50, 10)))
    assert MACHINE.as_mill().arcs
    with pytest.raises(InputError, match="cannot write G2/G3"):
        post.to_gcode(job, [_toolpath()], arcs=True)
    assert not {"G2", "G3"} & gcode.parse(post.to_gcode(job, [_toolpath()], arcs=False)).seen


def test_the_writer_refuses_too_few_decimals_and_a_move_line_over_the_limit(monkeypatch):
    job = resolved(Job(name="p", machine=MACHINE, stock=Stock(50, 50, 10)))
    with pytest.raises(InputError, match="G-code precision: 0 decimals, at least 1 are needed"):
        post.to_gcode(job, [_toolpath()], precision=0, arcs=False)
    # comments wrap to the limit, a move line cannot: a dialect built by hand (a file could not go below 64) with a
    # 30-character limit, and a first move of 36 characters ("G0 X1234.12345678 Y2345.12345678 Z-1")
    narrow = replace(OTHER, format=replace(OTHER.format, max_line=30))
    monkeypatch.setattr(post, "load_dialect", lambda name="grbl": narrow)
    far = Toolpath("flat-4mm-2f", 18000, [Move(1234.12345678, 2345.12345678, -1.0)], label="far")
    with pytest.raises(InputError, match=r"G-code line \d+ is 36 characters long, the test-other dialect allows 30"):
        post.to_gcode(job, [far], precision=8, arcs=False)
    assert max(len(line) for line in post.to_gcode(job, [_toolpath()], arcs=False).splitlines()) <= 30


def test_no_dwell_after_spin_up_when_the_controller_waits_by_itself(monkeypatch):
    waits = parse_dialect_toml(with_("spin_up_s = 3", "spin_up_s = 0", OTHER_TOML))
    monkeypatch.setattr(post, "load_dialect", lambda name="grbl": waits)
    machine = replace(MACHINE, mill=replace(MACHINE.as_mill(), dialect="test-other", spindle_control="gcode"))
    job = resolved(Job(name="p", machine=machine, stock=Stock(50, 50, 10)))
    lines = post.to_gcode(job, [_toolpath()], arcs=False).splitlines()
    assert "M3 S18000" in lines and not [line for line in lines if line.startswith("G4")]   # no "G4 P0"
    half = parse_dialect_toml(with_("spin_up_s = 3", "spin_up_s = 0.5", OTHER_TOML))
    monkeypatch.setattr(post, "load_dialect", lambda name="grbl": half)
    lines = post.to_gcode(job, [_toolpath()], arcs=False).splitlines()
    assert lines[lines.index("M3 S18000") + 1] == "G4 P500"           # 0.5 s in the dialect's ms


def test_internal_readers_use_the_machines_dialect(other, monkeypatch, tmp_path):
    """The build (`job.build_job`) and `gcodile check` read the files with the dialect of the machine profile, not
    with Grbl's (`inlay._swept` and `inlay_package` do the same; their pair is planned in the slow tests)."""
    from shapely.geometry import box

    from gcodile import __main__ as cli
    from gcodile.job import build
    from gcodile.ops import Profile

    asked: list[object] = []
    real = gcode.parse

    def spy(text, strict=False, dialect=None):
        asked.append(dialect)
        return real(text, strict, dialect)

    monkeypatch.setattr(gcode, "parse", spy)
    job = resolved(Job(name="p", machine=other, stock=Stock(60, 60, 6),
              operations=[Profile(box(10, 10, 40, 40), tool="flat-4mm-2f", depth=1.0, side="outside")]))
    [out] = build(job, tmp_path)
    assert asked and set(asked) == {"test-other"}
    assert out.nc.read_text(encoding="ascii").splitlines()[-1] == "M30"
    assert not [f for f in out.findings if f.code == "check.gcode.unchecked"]

    asked.clear()
    monkeypatch.setattr(cli, "load_machine", lambda mid: other)
    cli.main(["check", str(out.nc), "--machine", "shapeoko-3-xxl", "--stock", "60x60x6", "--tool", "flat-4mm-2f"])
    assert asked == ["test-other"]


def test_the_checker_takes_the_line_limit_from_the_dialect(other):
    code = "G21 G90\nG0 Z5\n(" + "x" * 64 + ")\nG0 X10 Y10\nG1 Z-1 F300\nG1 X20 F500\nG0 Z5\n"
    prog = gcode.parse(code)
    assert max(prog.lengths) == 66
    tool = TOOLS["flat-4mm-2f"]
    stock = Stock(100, 100, 6)
    on_grbl = [f for f in check.check(prog, MACHINE, stock, tool) if f.code == "check.gcode.line_too_long"]
    assert on_grbl == []                                        # within Grbl's 70
    found = [f for f in check.check(prog, other, stock, tool) if f.code == "check.gcode.line_too_long"]
    assert [f.level for f in found] == ["ERROR"]
    assert "line 3 is 66 characters long (limit 64)" in found[0].text and OTHER.title in found[0].text


def test_the_inlay_pair_is_written_without_arcs(monkeypatch):
    """The V-inlay files must stay strict-readable (no G2/G3), whatever the job or the machine says about arcs."""
    from test_inlay_paths import ELL, pair

    asked: list[object] = []
    real = inlay.to_gcode

    def spy(*args, **kwargs):
        asked.append(kwargs.get("arcs"))
        return real(*args, **kwargs)

    monkeypatch.setattr(inlay, "to_gcode", spy)
    plan = inlay.plan_pair(pair([ELL]))
    assert asked and all(a is False for a in asked)
    for f in plan.files:
        assert gcode.parse(f.text, strict=True).problems == [], f.name


# ---------------------------------------------------------------- profiles and settings

@pytest.fixture
def local(tmp_path, monkeypatch):
    folder = tmp_path / "settings"
    monkeypatch.setenv("GCODILE_SETTINGS", str(folder))
    config._materials.cache_clear()
    yield folder
    config._materials.cache_clear()


def test_profiles_name_a_shipped_dialect(local):
    assert MACHINE.as_mill().dialect == "grbl"
    assert config.machine_provenance("shapeoko-3-xxl")["mill.dialect"].note
    (local / "machines").mkdir(parents=True)
    (local / "machines" / "shapeoko-3-xxl.toml").write_text('[mill]\ndialect = "fluidnc"\n', encoding="utf-8")
    with pytest.raises(UnknownName, match=r"unknown mill\.dialect 'fluidnc'"):
        load_machine("shapeoko-3-xxl")


def test_settings_refuse_an_unknown_dialect_and_write_nothing(local):
    with pytest.raises(settings.SettingsError, match="Controller dialect must be one of grbl; not 'fluidnc'"):
        settings.change("machine", "shapeoko-3-xxl", "mill.dialect", "fluidnc")
    assert not local.exists() or not list(local.rglob("*.toml"))
    settings.change("machine", "shapeoko-3-xxl", "mill.dialect", "grbl")    # the shipped value: nothing to keep
    assert not local.exists() or not list(local.rglob("*.toml"))
    assert load_machine("shapeoko-3-xxl").as_mill().dialect == "grbl"
