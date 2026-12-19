"""Moving the project between machines and operating systems."""
from pathlib import Path

import pytest

from mcbuild.buildlog import BuildRecord
from mcbuild.cli import _logged_blueprint_path, _mod_folder


def _record(blueprint: str) -> BuildRecord:
    return BuildRecord(name="house", placed_at="2026-12-01T12:00:00", dimension="minecraft:overworld",
                       origin=(0, 0, 0), min=(0, 0, 0), max=(1, 1, 1), commands=1, blueprint=blueprint)


def test_logged_windows_path_falls_back_to_the_projects_blueprints(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "blueprints").mkdir()
    (tmp_path / "blueprints" / "house-stage2.json").write_text("{}")
    record = _record("D:\\coding\\minecraft\\blueprints\\house-stage2.json")
    assert _logged_blueprint_path(record) == Path("blueprints") / "house-stage2.json"


def test_logged_posix_path_falls_back_too(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "blueprints").mkdir()
    (tmp_path / "blueprints" / "house.json").write_text("{}")
    assert _logged_blueprint_path(_record("/home/old/minecraft/blueprints/house.json")) == Path("blueprints") / "house.json"


def test_logged_path_that_exists_is_used_as_is(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    placed = tmp_path / "elsewhere" / "house.json"
    placed.parent.mkdir()
    placed.write_text("{}")
    (tmp_path / "blueprints").mkdir()
    (tmp_path / "blueprints" / "house.json").write_text("{}")
    assert _logged_blueprint_path(_record(str(placed))) == placed


def test_missing_everywhere_keeps_the_logged_path_for_the_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    logged = "D:\\gone\\house.json"
    assert _logged_blueprint_path(_record(logged)) == Path(logged)


def test_no_logged_path_uses_the_build_name(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert _logged_blueprint_path(_record("")) == Path("blueprints") / "house.json"


def test_mod_folder_finds_a_prism_instance(tmp_path):
    prism = tmp_path / "PrismLauncher" / "instances"
    mods = prism / "All the Mons 1.4" / "minecraft" / "mods"
    mods.mkdir(parents=True)
    (prism / "Vanilla 1.21").mkdir()
    roots = [(tmp_path / "curseforge" / "Instances", ("mods",)), (prism, ("minecraft/mods", ".minecraft/mods"))]
    assert _mod_folder("all the mons", roots) == mods


def test_mod_folder_finds_an_older_prism_layout_and_curseforge(tmp_path):
    prism = tmp_path / "prism"
    old = prism / "ATM" / ".minecraft" / "mods"
    old.mkdir(parents=True)
    forge = tmp_path / "cf"
    (forge / "Cobble Pack" / "mods").mkdir(parents=True)
    roots = [(forge, ("mods",)), (prism, ("minecraft/mods", ".minecraft/mods"))]
    assert _mod_folder("atm", roots) == old
    assert _mod_folder("cobble", roots) == forge / "Cobble Pack" / "mods"


def test_mod_folder_refuses_an_ambiguous_name(tmp_path):
    prism = tmp_path / "instances"
    for name in ("All the Mons A", "All the Mons B"):
        (prism / name / "minecraft" / "mods").mkdir(parents=True)
    with pytest.raises(ValueError, match="matches 2 launcher instances"):
        _mod_folder("all the mons", [(prism, ("minecraft/mods",))])
