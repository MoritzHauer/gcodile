"""The web app's JSON API and the workflow CLI: both run the same workflow functions on the same project folder."""
import http.client
import json
import re
import threading
import urllib.error
import urllib.request

import pytest
from test_workflow import picture

from gcodile import workflow as wf
from gcodile.__main__ import main
from gcodile.app import serve


@pytest.fixture
def server(tmp_path):
    srv = serve(0, root=tmp_path)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", tmp_path
    srv.shutdown()
    srv.server_close()


def call(url, path, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url + path, data=data, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_app_page_is_self_contained(server):
    url, _ = server
    page = urllib.request.urlopen(url + "/").read().decode()
    assert "<title>gcodile workflow</title>" in page and "/api/run" in page
    assert not re.search(r"""(src|href)=["'](https?:)?//""", page)  # local only: nothing from the network
    assert "<script src" not in page


def test_api_runs_the_workflow_and_shares_the_project_with_an_agent(server, tmp_path):
    url, root = server
    status, r = call(url, "/api/new", {"folder": "projects/pic", "width": 150})
    assert status == 200 and r["view"]["trace"] is None and r["view"]["folder"] == "projects/pic"
    image = picture(tmp_path / "in.png").read_bytes()
    status, r = call(url, "/api/image?project=projects/pic&name=my%20picture.png", raw=image)
    assert status == 200, r
    v = r["view"]
    assert v["trace"]["levels"] == 3 and len(v["layers"]) == 4 and (root / "projects/pic/image.png").exists()
    assert v["state"]["history"][-1]["change"] == "image my picture.png" and v["state"]["history"][-1]["by"] == "app"

    status, r = call(url, "/api/run", {"project": "projects/pic", "op": "suggest", "args": {"step": "layers", "count": 3}})
    assert [l["name"] for l in r["view"]["layers"]] == ["back", "level 1", "levels 2-3"]
    status, r = call(url, "/api/run", {"project": "projects/pic", "op": "layer",
                                       "args": {"layer": 1, "thickness": 4, "machine": "shapeoko-3-xxl"}})
    assert status == 200 and r["view"]["layers"][1]["kind"] == "mill"

    # an agent changes the same project with the workflow functions; the app shows it on the next view
    p = wf.load(root / "projects/pic")
    assert p.layers[1].thickness == 4.0
    wf.set_layer(p, 0, name="board", by="agent")
    status, v = call(url, "/api/view?project=projects/pic")
    assert v["layers"][0]["name"] == "board" and v["state"]["history"][-1]["by"] == "agent"

    status, r = call(url, "/api/run", {"project": "projects/pic", "op": "simulate"})
    assert status == 200 and r["result"]["report"]["errors"] == 0, r.get("error") or r["result"]["report"]
    preview = r["view"]["report"]["layers"][2]["previews"][0]["path"]
    with urllib.request.urlopen(f"{url}/files/projects/pic/{preview}") as f:
        assert f.headers["Content-Type"] == "image/png" and f.read(4) == b"\x89PNG"
    assert call(url, "/api/projects")[1]["projects"] == [{"folder": "projects/pic", "name": "pic", "private": False,
                                                          "kind": "image"}]


def test_api_refuses_what_it_should(server, tmp_path):
    url, root = server
    call(url, "/api/new", {"folder": "projects/pic"})
    (root / "secret.txt").write_text("no")
    assert call(url, "/api/run", {"project": "projects/pic", "op": "rm"})[0] == 400
    run = lambda op, args: call(url, "/api/run", {"project": "projects/pic", "op": op, "args": args})
    assert run("trace", {"levels": 2}) == (400, {"error": "no image yet: add one first (step 1)"})
    assert run("add_layer", {"name": "a"})[0] == 200
    assert "unknown keys colour" in run("layer", {"layer": 0, "colour": "#fff"})[1]["error"]
    assert run("suggest", {"step": "layers", "bogus": 1})[0] == 400
    for bad in ("../x", "projects/../x", "projects", "elsewhere/pic", "projects/a/b"):
        assert call(url, "/api/new", {"folder": bad})[0] == 400, bad
    assert call(url, "/api/image?project=projects/pic&name=x.exe", raw=b"MZ")[0] == 400
    assert call(url, "/api/image?project=projects/pic&name=x.png", raw=b"not an image")[0] == 400
    host, port = url.removeprefix("http://").split(":")
    for path in ("/files/projects/pic/../../secret.txt", "/files/projects/pic/%2e%2e/%2e%2e/secret.txt",
                 "/files/projects/nope/project.json", "/files/secret.txt"):
        c = http.client.HTTPConnection(host, int(port))
        c.request("GET", path)  # sent as is, not normalised by a client
        assert c.getresponse().status == 404, path
    c = http.client.HTTPConnection(host, int(port))
    c.request("GET", "/files/projects/pic/project.json")
    assert c.getresponse().status == 200


def test_cli_drives_the_same_workflow(tmp_path, capsys):
    folder = tmp_path / "projects" / "pic"
    assert main(["workflow", "new", str(folder), "--image", str(picture(tmp_path / "in.png")), "--width", "150"]) == 0
    assert main(["workflow", "suggest", str(folder), "layers", "--count", "3"]) == 0
    assert main(["workflow", "layer", str(folder), "levels 2-3", "--pocket-depth", "2", "--top", "3"]) == 0
    assert main(["workflow", "assign", str(folder), "1", "none"]) == 0
    assert main(["workflow", "settings", str(folder), "--mill", "feed=700", "--laser", "power=0.4"]) == 0
    p = wf.load(folder)
    assert (p.layers[2].pocket_depth, p.layers[2].levels, p.mill.feed, p.laser.power) == (2.0, {"sheet": [2], "top": [3]},
                                                                                          700.0, 0.4)
    assert p.shapes["1"]["layer"] is None and {h["by"] for h in p.history} == {"cli"}
    assert main(["workflow", "layer", str(folder), "nope", "--name", "x"]) == 2
    assert "no layer 'nope'" in capsys.readouterr().err
    assert main(["build", str(folder)]) == 0  # a workflow project builds like any other
    assert (folder / "out" / "PROJECT.md").exists() and (folder / "out" / "pic-files.zip").exists()


def test_api_moves_and_redraws_image_layers(server, tmp_path):
    url, _root = server
    call(url, "/api/new", {"folder": "projects/pic", "width": 150})
    call(url, "/api/image?project=projects/pic&name=p.png", raw=picture(tmp_path / "in.png").read_bytes())
    run = lambda op, args: call(url, "/api/run", {"project": "projects/pic", "op": op, "args": args})
    status, r = run("layer", {"layer": 1, "offset": [0, 6]})
    assert status == 200 and r["view"]["layers"][1]["offset"] == [0, 6]
    with urllib.request.urlopen(f"{url}/api/object?project=projects/pic&name=1") as f:
        assert 'filename="level-1.svg"' in f.headers["Content-Disposition"]
        svg = f.read()
    status, r = call(url, "/api/object?project=projects/pic&name=1&file=level1.svg", raw=svg)
    assert status == 200 and r["view"]["layers"][1]["drawn"] and r["view"]["layers"][1]["offset"] == [0, 0]
    assert r["view"]["state"]["history"][-1] == {**r["view"]["state"]["history"][-1], "step": "redraw", "by": "app"}
    status, r = run("revert_layer", {"layer": 1})
    assert status == 200 and not r["view"]["layers"][1]["drawn"]
    for path in ("/api/object?project=projects/pic&name=9", "/api/object?project=projects/pic&name=nope",
                 "/api/object?project=projects/../pic&name=1"):
        assert call(url, path)[0] == 400, path
    assert call(url, "/api/object?project=projects/pic&name=1", raw=b"no svg")[0] == 400
    assert run("layer", {"layer": 1, "offset": "up"})[0] == 400


def test_cli_moves_and_redraws_image_layers(tmp_path):
    folder = tmp_path / "projects" / "pic"
    assert main(["workflow", "new", str(folder), "--image", str(picture(tmp_path / "in.png")), "--width", "150"]) == 0
    assert main(["workflow", "layer", str(folder), "1", "--offset", "2,-4"]) == 0
    assert wf.load(folder).layers[1].offset == [2.0, -4.0]
    out = tmp_path / "l.svg"
    assert main(["workflow", "export-layer", str(folder), "1", "-o", str(out)]) == 0 and out.exists()
    assert main(["workflow", "import-layer", str(folder), "1", str(out)]) == 0
    assert wf.load(folder).layers[1].drawn and wf.load(folder).layers[1].offset == [0.0, 0.0]
    assert main(["workflow", "revert-layer", str(folder), "1"]) == 0 and not wf.load(folder).layers[1].drawn
    assert main(["workflow", "revert-layer", str(folder), "1"]) == 2


def test_api_places_objects_and_adds_motifs(server, tmp_path, monkeypatch):
    import shutil

    from gcodile import motifs
    home = tmp_path / "home"
    shutil.copytree(motifs.library_dir("shared"), home / "tools" / "motifs")
    monkeypatch.setattr(motifs, "HOME", home)
    monkeypatch.setattr(motifs, "SHIPPED", home)
    url, _root = server
    call(url, "/api/new", {"folder": "projects/pic", "width": 150})
    status, r = call(url, "/api/image?project=projects/pic&name=p.png", raw=picture(tmp_path / "in.png").read_bytes())
    assert {"shared/cloud", "shared/star"} <= {m["id"] for m in r["view"]["motifs"]} and r["view"]["motifs"][0]["d"]
    run = lambda op, args: call(url, "/api/run", {"project": "projects/pic", "op": op, "args": args})
    status, r = run("add_object", {"source": "shared/cloud", "layer": "back", "sheet": "", "face": ["engrave"]})
    assert status == 200 and r["view"]["objects"][0]["id"] == "cloud" and r["view"]["objects"][0]["d"]
    status, r = run("set_object", {"oid": "cloud", "x": 50, "y": 70, "face": ["engrave", "outline"]})
    assert r["view"]["objects"][0]["face"] == ["engrave", "outline"] and r["view"]["state"]["history"][-1]["by"] == "app"
    assert run("set_object", {"oid": "cloud", "sheet": "cut"})[1]["error"].endswith("choose add or none")
    assert run("set_object", {"oid": "nope", "x": 1})[0] == 400
    disc = max((s for s in r["view"]["shapes"] if s["level"] and s["area"] < 1000), key=lambda s: s["area"])
    status, r = run("detach_shape", {"shape": disc["id"]})
    assert status == 200 and r["view"]["objects"][1]["source"] == f"file:objects/shape-{disc['id']}.svg"
    svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="20mm" viewBox="0 0 20 20">'
           b'<circle cx="10" cy="10" r="9"/></svg>')
    status, r = call(url, "/api/motif?project=projects/pic&library=private&name=dot", raw=svg)
    assert status == 200 and r["result"]["id"] == "private/dot" and (home / "private/motifs/dot.svg").exists()
    assert any(m["id"] == "private/dot" for m in r["view"]["motifs"])
    for path, body in (("/api/motif?project=projects/pic&library=public&name=x", svg),
                       ("/api/motif?project=projects/pic&library=private&name=../../x", svg),
                       ("/api/motif?project=projects/pic&library=private&name=x", b"<svg/>"),
                       ("/api/motif?project=projects/../pic&library=private&name=x", svg)):
        assert call(url, path, raw=body)[0] == 400, path
    assert not (home / "x.svg").exists() and not list(home.rglob("x.svg"))
    status, r = run("remove_object", {"oid": "cloud"})
    assert [o["id"] for o in r["view"]["objects"]] == [f"shape-{disc['id']}"]


def test_cli_places_objects(tmp_path, capsys):
    folder = tmp_path / "projects" / "pic"
    assert main(["workflow", "new", str(folder), "--image", str(picture(tmp_path / "in.png")), "--width", "150"]) == 0
    assert main(["workflow", "object-add", str(folder), "shared/star", "back", "--x", "30", "--y", "60", "--scale", "0.5",
                 "--sheet", "none", "--face", "engrave+outline"]) == 0
    o = wf.load(folder).objects[0]
    assert (o.id, o.x, o.scale, o.sheet, o.face) == ("star", 30.0, 0.5, "", ["engrave", "outline"])
    assert main(["workflow", "object", str(folder), "star", "--rotate", "15", "--mirror", "--layer", "1"]) == 0
    o = wf.load(folder).objects[0]
    assert (o.rotate, o.mirror, o.layer) == (15.0, True, wf.load(folder).layers[1].name)
    assert main(["workflow", "object", str(folder), "star", "--sheet", "cut"]) == 2
    assert "cut-out has no face" in capsys.readouterr().err
    assert main(["workflow", "motifs"]) == 0 and "shared/cloud" in capsys.readouterr().out
    assert main(["workflow", "object-remove", str(folder), "star"]) == 0 and wf.load(folder).objects == []
