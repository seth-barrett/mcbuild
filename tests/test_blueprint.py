import json

import pytest

from mcbuild.blueprint import (
    BlueprintError, block_counts, build_grid, load_blueprint, parse_blueprint,
)


def test_later_parts_overwrite_earlier_ones():
    grid = build_grid([
        {"type": "box", "from": [0, 0, 0], "to": [1, 0, 0], "block": "stone"},
        {"type": "blocks", "block": "glass", "at": [[1, 0, 0]]},
    ])
    assert grid == {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:glass"}


def test_grid_is_shifted_so_its_minimum_corner_is_the_origin():
    grid = build_grid([{"type": "box", "from": [5, -3, 7], "to": [6, -3, 7], "block": "stone"}])
    assert set(grid) == {(0, 0, 0), (1, 0, 0)}


def test_unknown_part_type_names_the_part_index():
    with pytest.raises(BlueprintError, match="part 1: unknown type 'dome'"):
        build_grid([{"type": "box", "from": [0, 0, 0], "to": [0, 0, 0], "block": "stone"}, {"type": "dome"}])


def test_part_errors_are_reported_with_their_index_and_type():
    with pytest.raises(BlueprintError, match=r"part 0 \(box\)"):
        build_grid([{"type": "box", "from": [0, 0, 0], "to": [0, 0, 0], "block": "Not A Block"}])


@pytest.mark.parametrize("parts", [None, [], "box", ["box"]])
def test_parts_must_be_a_non_empty_list_of_objects(parts):
    with pytest.raises(BlueprintError):
        build_grid(parts)


def test_oversized_blueprint_is_rejected():
    with pytest.raises(BlueprintError, match="larger than"):
        build_grid([
            {"type": "blocks", "block": "stone", "at": [[0, 0, 0]]},
            {"type": "blocks", "block": "stone", "at": [[300, 0, 0]]},
        ])


def test_a_single_oversized_part_is_rejected_before_expansion():
    with pytest.raises(BlueprintError, match="part spans 301x1x1"):
        build_grid([{"type": "box", "from": [0, 0, 0], "to": [300, 0, 0], "block": "stone"}])


def test_block_counts_ignore_air_and_sort_by_count():
    grid = build_grid([
        {"type": "box", "from": [0, 0, 0], "to": [2, 0, 0], "block": "stone"},
        {"type": "clear", "from": [0, 0, 0], "to": [0, 0, 0]},
        {"type": "blocks", "block": "glass", "at": [[0, 1, 0]]},
    ])
    assert list(block_counts(grid).items()) == [("minecraft:stone", 2), ("minecraft:glass", 1)]


def test_load_blueprint_uses_file_name_when_name_is_missing(tmp_path):
    path = tmp_path / "tower.json"
    path.write_text(json.dumps({"parts": [{"type": "box", "from": [0, 0, 0], "to": [0, 2, 0],
                                           "block": "stone"}]}), encoding="utf-8")
    blueprint = load_blueprint(path)
    assert blueprint.name == "tower"
    assert blueprint.size == (1, 3, 1)


def test_load_blueprint_reports_missing_and_invalid_files(tmp_path):
    with pytest.raises(BlueprintError, match="cannot read"):
        load_blueprint(tmp_path / "absent.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(BlueprintError, match="not valid JSON"):
        load_blueprint(bad)


@pytest.mark.parametrize("data", [[], {"name": "", "parts": []}, {"name": 3, "parts": []}])
def test_parse_blueprint_rejects_bad_top_level(data):
    with pytest.raises(BlueprintError):
        parse_blueprint(data)
