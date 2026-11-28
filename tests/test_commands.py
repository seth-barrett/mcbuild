import pytest

from mcbuild.commands import (
    MAX_FILL_VOLUME, CommandError, clear_commands, forceload_command, grid_to_commands,
    in_dimension, mesh_boxes,
)


def apply_commands(commands):
    """Replay fill/setblock commands into a {pos: block} world."""
    world = {}
    for command in commands:
        parts = command.split(" ")
        if parts[0] == "setblock":
            world[tuple(int(v) for v in parts[1:4])] = parts[4]
            continue
        assert parts[0] == "fill"
        x0, y0, z0, x1, y1, z1 = (int(v) for v in parts[1:7])
        assert (x1 - x0 + 1) * (y1 - y0 + 1) * (z1 - z0 + 1) <= MAX_FILL_VOLUME
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                for z in range(z0, z1 + 1):
                    world[(x, y, z)] = parts[7]
    return world


def box_grid(size, block="minecraft:stone"):
    return {(x, y, z): block for x in range(size[0]) for y in range(size[1]) for z in range(size[2])}


def test_solid_box_becomes_one_fill_at_the_origin():
    commands = grid_to_commands(box_grid((3, 2, 4)), (100, 64, -20))
    assert commands == ["fill 100 64 -20 102 65 -17 minecraft:stone"]


def test_single_block_becomes_setblock():
    assert grid_to_commands({(0, 0, 0): "glass"}, (1, 2, 3)) == ["setblock 1 2 3 minecraft:glass"]


def test_commands_reproduce_an_irregular_grid_exactly():
    grid = {**box_grid((5, 3, 5)), (2, 1, 2): "minecraft:glass", (0, 3, 0): "minecraft:oak_planks"}
    del grid[(4, 2, 4)]
    world = apply_commands(grid_to_commands(grid, (0, 0, 0)))
    assert world == grid


def test_large_boxes_are_split_under_the_fill_limit():
    grid = box_grid((40, 40, 40))
    commands = grid_to_commands(grid, (0, 0, 0))
    assert len(commands) > 1
    assert apply_commands(commands) == grid


def test_mesh_boxes_cover_each_position_once():
    positions = [(0, 0, 0), (1, 0, 0), (0, 0, 1), (5, 5, 5)]
    covered = [
        (x, y, z)
        for lo, hi in mesh_boxes(positions)
        for x in range(lo[0], hi[0] + 1) for y in range(lo[1], hi[1] + 1) for z in range(lo[2], hi[2] + 1)
    ]
    assert sorted(covered) == sorted(positions)


def test_air_is_placed_first_and_attached_blocks_last():
    grid = {
        (0, 0, 0): "minecraft:oak_door[half=lower]",
        (0, 5, 0): "minecraft:stone",
        (1, 0, 0): "minecraft:air",
        (1, 1, 0): "minecraft:wall_torch",
    }
    commands = grid_to_commands(grid, (0, 0, 0))
    assert commands[0].endswith("minecraft:air")
    assert commands[1].endswith("minecraft:stone")
    assert {c.rsplit(" ", 1)[1] for c in commands[2:]} == {"minecraft:oak_door[half=lower]", "minecraft:wall_torch"}


def test_lower_solid_blocks_come_before_higher_ones():
    commands = grid_to_commands({(0, 3, 0): "sand", (0, 0, 0): "stone"}, (0, 0, 0))
    assert commands == ["setblock 0 0 0 minecraft:stone", "setblock 0 3 0 minecraft:sand"]


def test_clear_commands_cover_the_box_in_chunks():
    commands = clear_commands((0, 0, 0), (39, 9, 39))
    assert len(commands) == 4
    world = apply_commands(commands)
    assert len(world) == 40 * 10 * 40
    assert set(world.values()) == {"minecraft:air"}


def test_forceload_command_uses_x_and_z_and_checks_size():
    assert forceload_command("add", (10, 64, -5), (20, 70, 5)) == "forceload add 10 -5 20 5"
    with pytest.raises(CommandError):
        forceload_command("add", (0, 0, 0), (5000, 0, 5000))
    with pytest.raises(CommandError):
        forceload_command("query", (0, 0, 0), (1, 1, 1))


def test_in_dimension_prefixes_every_command():
    assert in_dimension(["setblock 0 0 0 minecraft:stone"], "minecraft:the_nether") == [
        "execute in minecraft:the_nether run setblock 0 0 0 minecraft:stone"
    ]


@pytest.mark.parametrize("dimension", ["overworld", "minecraft:overworld run op x", "", "a:b\nstop"])
def test_in_dimension_rejects_anything_but_a_resource_location(dimension):
    with pytest.raises(CommandError):
        in_dimension(["say hi"], dimension)
