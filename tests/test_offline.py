"""Project editing without IlluGen: runs anywhere (used by CI)."""
import pytest

from illugen_mcp import codec
from illugen_mcp import server as S
from illugen_mcp.project import Project, ProjectError, node_types


def test_catalog_loaded():
    assert len(node_types()) >= 150
    assert "Node_Grayscale_Noise" in node_types()


def test_describe_node_type():
    d = S.describe_node_type("grayscale noise")
    assert d["type"] == "Node_Grayscale_Noise"
    assert d["pins"]["outputs"] == [["Output", "Grayscale"]]
    assert "Png" in S.describe_node_type("Export_Grayscale")["params"]["file_type"]["values"]


def test_build_graph(tmp_path):
    p = str(tmp_path / "graph.illugen")
    S.project_new(p)
    noise = S.node_add(p, "Grayscale_Noise", {"scale": 30, "seed": 7})["id"]
    ramp = S.node_add(p, "Color_Ramp")["id"]
    out = S.node_add(p, "Export_Color", {"filename": "fire"})["id"]
    S.link_add(p, noise, "Output", ramp, "Input")
    S.link_add(p, ramp, "Output", out, "Color")
    S.gradient_set(p, ramp, [[0, "#200000"], [1, "#ffff80"]])
    report = S.project_validate(p)[0]
    assert report["ok"], report
    summary = S.project_summary(p)
    assert summary["node_count"] == 3
    # the file stays a valid, lossless IlluGen project
    data = (tmp_path / "graph.illugen").read_bytes()
    assert codec.encode(codec.decode(data)) == data


def test_type_mismatch_refused(tmp_path):
    p = str(tmp_path / "bad.illugen")
    S.project_new(p)
    noise = S.node_add(p, "Grayscale_Noise")["id"]
    out = S.node_add(p, "Export_Color")["id"]
    with pytest.raises(ProjectError, match="type mismatch"):
        S.link_add(p, noise, "Output", out, "Color")


def test_unknown_enum_value_refused(tmp_path):
    p = str(tmp_path / "enum.illugen")
    S.project_new(p)
    with pytest.raises(ProjectError):
        S.node_add(p, "Export_Grayscale", {"file_type": "Gif"})


def test_relative_path_refused():
    with pytest.raises(ProjectError, match="absolute"):
        S.project_new("relative.illugen")


def test_blank_round_trip():
    prj = Project.blank()
    assert codec.decode(codec.encode(prj.data)) == prj.data


def test_bool3_round_trip():
    # IlluGen 2.x writes three-bool values (tag 0x03), e.g. physics lock_position
    data = bytes.fromhex("11") + b"\x0e\x0d\x00\x00\x00lock_position" + bytes.fromhex("03 00 01 00 12")
    value = codec.decode(data)
    assert value["lock_position"] == codec.Vec("b3", (False, True, False))
    assert codec.encode(value) == data


def test_prepare_config_sets_version_and_bindings():
    from illugen_mcp.runner import prepare_config

    text = "[General]\nversion = 2.0.2\nlast_update_available_version = 2.0.2\n[Shortcuts]\nF9 = toggle-x\nCtrl+S = project-save\nCtrl+Q = quit\n[UI]\na = 1\n"
    out = prepare_config(text, "2.1.2", {"export-all": "F9", "project-save": "Ctrl+S"})
    assert "version = 2.1.2\nlast_update_available_version = 2.0.2" in out
    shortcuts = out.split("[Shortcuts]\n", 1)[1].split("[UI]", 1)[0].split()
    assert "toggle-x" not in shortcuts  # its key now belongs to export-all
    assert out.count("= export-all") == 1 and out.count("= project-save") == 1 and "Ctrl+Q = quit" in out
    assert "[UI]\na = 1" in out


def test_prepare_config_adds_missing_sections():
    from illugen_mcp.runner import prepare_config

    out = prepare_config("[UI]\na = 1\n", "2.1.2", {"export-all": "F9"})
    assert "[General]\nversion = 2.1.2" in out and "[Shortcuts]\nF9 = export-all" in out


def test_preset_files_prefer_newest_folder(tmp_path):
    from illugen_mcp.paths import preset_dirs, preset_files

    for d, names in (("presets_1_0_0", ["a", "old_only"]), ("presets_2_0_0", ["a", "new_only"])):
        (tmp_path / d).mkdir()
        for n in names:
            (tmp_path / d / f"{n}.illugen").write_bytes(b"")
    assert [p.name for p in preset_dirs(tmp_path)] == ["presets_2_0_0", "presets_1_0_0"]
    files = preset_files(tmp_path)
    assert list(files) == ["a", "new_only", "old_only"]
    assert files["a"].parent.name == "presets_2_0_0"


@pytest.mark.parametrize("scale,origin", [(1.0, (400, 300)), (1.25, (742, 428)), (1.5, (100, 600))])
def test_find_dialog_any_position_and_scale(scale, origin):
    from PIL import Image, ImageDraw

    from illugen_mcp.runner import find_dialog

    img = Image.new("RGB", (1920, 1200), (20, 20, 20))
    assert find_dialog(img) is None
    d, (x, y) = ImageDraw.Draw(img), origin
    s = lambda v: int(v * scale)  # noqa: E731  (layout of IlluGen 2.1.2's modal at scale 1.0)
    d.rectangle((x, y, x + s(512), y + s(215)), fill=(36, 37, 40))
    d.rectangle((x + s(356), y + s(159), x + s(488), y + s(191)), fill=(119, 107, 247))  # primary button
    assert find_dialog(img) == "modal"
    d.polygon([(x + s(26), y + s(118)), (x + s(93), y + s(118)), (x + s(59), y + s(63))], fill=(242, 190, 80))
    assert find_dialog(img) == "warning"
    d.ellipse((x + s(26), y + s(63), x + s(93), y + s(130)), fill=(240, 60, 60))
    assert find_dialog(img) == "error"
