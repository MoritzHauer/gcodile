"""S1-full: a Job is plain data that reads no file, and `resolved(job)` is the one step that loads the libraries."""
import pytest

from gcodile.config import Stock, load_machine, load_materials, load_tools
from gcodile.job import Job, resolved
from gcodile.problems import InputError, UnknownName

MILL = load_machine("shapeoko-3-xxl")
LASER = load_machine("omtech-max1060")
STOCK = Stock(60, 50, 6, "multiplex")


def test_a_job_reads_no_file(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("Job() read a library")
    for name in ("load_machine", "load_tools", "load_materials"):
        monkeypatch.setattr(f"gcodile.job.{name}", refuse)
    job = Job("p", "no-such-machine", STOCK)
    assert job.machine == "no-such-machine" and job.tools is None and job.materials is None


@pytest.mark.parametrize("machine", ["shapeoko-3-xxl", MILL], ids=["id", "Machine"])
def test_an_unresolved_job_says_what_is_missing(machine):
    job = Job("p", machine, STOCK)
    with pytest.raises(InputError, match="cutters are not loaded"):
        job.tool("flat-4mm-2f")
    with pytest.raises(InputError, match="materials are not loaded"):
        _ = job.preset


def test_an_unresolved_laser_job_says_it_is_no_mill():
    with pytest.raises(InputError, match="not a mill"):
        Job("p", LASER, STOCK).tool("flat-4mm-2f")


def test_an_unknown_cutter_on_a_machine_id_is_unknown_name():
    job = Job("p", "shapeoko-3-xxl", STOCK, tools=load_tools("mill"))
    assert job.tool("flat-4mm-2f").id == "flat-4mm-2f"
    with pytest.raises(UnknownName, match="unknown tool 'nope'"):
        job.tool("nope")


def test_resolved_loads_the_libraries():
    job = resolved(Job("p", "shapeoko-3-xxl", STOCK))
    assert job.machine == MILL
    assert job.tools == load_tools(MILL.as_mill().tools)
    assert job.materials == load_materials()
    assert job.preset == STOCK.resolve_preset(load_materials())


def test_resolved_loads_no_cutters_for_a_laser():
    job = resolved(Job("p", "omtech-max1060", STOCK))
    assert job.machine == LASER and job.tools is None and job.materials is not None


def test_resolved_keeps_what_the_caller_passed():
    tools = {"flat-4mm-2f": load_tools("mill")["flat-4mm-2f"]}
    materials = {}
    job = resolved(Job("p", MILL, STOCK, tools=tools, materials=materials))
    assert job.tools is tools and job.materials is materials


def test_resolved_returns_a_resolved_job_as_it_is():
    job = resolved(Job("p", "shapeoko-3-xxl", STOCK))
    assert resolved(job) is job
