from datetime import datetime

import pytest

from mcbuild.buildlog import (
    BuildLogError, latest_log, mark_undone, new_record, read_log, write_log,
)
from mcbuild.config import ConfigError, RconConfig, load_config


def write_env(tmp_path, text):
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def test_config_is_read_from_the_env_file(tmp_path):
    path = write_env(tmp_path, "MC_RCON_HOST=10.0.0.5\nMC_RCON_PORT=25590\nMC_RCON_PASSWORD=pw\n")
    assert load_config(path, environ={}) == RconConfig("10.0.0.5", 25590, "pw")


def test_environment_overrides_the_file_and_port_has_a_default(tmp_path):
    path = write_env(tmp_path, "MC_RCON_HOST=10.0.0.5\nMC_RCON_PASSWORD=pw\n")
    config = load_config(path, environ={"MC_RCON_HOST": "example.test"})
    assert config == RconConfig("example.test", 25575, "pw")


def test_password_is_kept_out_of_the_config_repr():
    assert "hunter2" not in repr(RconConfig("h", 25575, "hunter2"))


def test_log_with_inverted_or_huge_bounds_is_refused(tmp_path):
    path = write_log(record_at("ok", 10), tmp_path)
    for bad_max in ("[99, 70, -12]", "[5000, 70, -12]"):
        broken = tmp_path / "broken.json"
        broken.write_text(path.read_text(encoding="utf-8").replace("[\n    106,\n    70,\n    -12\n  ]", bad_max),
                          encoding="utf-8")
        with pytest.raises(BuildLogError, match="not a valid build area"):
            read_log(broken)


def test_long_build_names_give_a_bounded_file_name(tmp_path):
    assert len(write_log(record_at("x" * 500, 10), tmp_path).name) < 80


def test_missing_settings_are_named(tmp_path):
    with pytest.raises(ConfigError, match="MC_RCON_HOST, MC_RCON_PASSWORD"):
        load_config(tmp_path / "absent.env", environ={})


@pytest.mark.parametrize("port", ["abc", "0", "70000"])
def test_bad_port_is_rejected(tmp_path, port):
    path = write_env(tmp_path, f"MC_RCON_HOST=h\nMC_RCON_PASSWORD=pw\nMC_RCON_PORT={port}\n")
    with pytest.raises(ConfigError, match="MC_RCON_PORT"):
        load_config(path, environ={})


def record_at(name, hour):
    return new_record(name, "minecraft:overworld", (100, 64, -20), (7, 7, 9), 42,
                      now=datetime(2026, 11, 26, hour, 3, 22))


def test_new_record_computes_the_bounding_box():
    record = record_at("Stone Cottage", 14)
    assert record.placed_at == "2026-11-26T14:03:22"
    assert (record.min, record.max) == ((100, 64, -20), (106, 70, -12))


def test_log_round_trips_and_file_name_is_a_safe_slug(tmp_path):
    record = record_at("Stone Cottage!", 14)
    path = write_log(record, tmp_path)
    assert path.name == "20261126T140322-stone-cottage.json"
    assert read_log(path) == record


def test_latest_log_skips_builds_already_undone(tmp_path):
    older = write_log(record_at("first", 9), tmp_path)
    newer = write_log(record_at("second", 15), tmp_path)
    assert latest_log(tmp_path) == newer
    assert mark_undone(newer).undone
    assert latest_log(tmp_path) == older


def test_latest_log_steps_over_a_corrupt_log_and_tool_state(tmp_path, capsys):
    good = write_log(record_at("first", 9), tmp_path)
    (tmp_path / "20991231T000000-broken.json").write_text("{not json", encoding="utf-8")
    (tmp_path / ".camera-return.json").write_text("{}", encoding="utf-8")
    assert latest_log(tmp_path) == good
    assert "skipping" in capsys.readouterr().err


def test_latest_log_fails_when_there_is_nothing_to_undo(tmp_path):
    with pytest.raises(BuildLogError, match="no build to undo"):
        latest_log(tmp_path)


def test_unreadable_log_is_reported(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"name": "x", "origin": [1, 2]}', encoding="utf-8")
    with pytest.raises(BuildLogError, match="cannot read build log"):
        read_log(bad)
    with pytest.raises(BuildLogError):
        read_log(tmp_path / "absent.json")
