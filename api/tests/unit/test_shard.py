"""CI runs the suite in shards; together they must run every test once."""
import pytest

from tests.shard import in_shard, parse

IDS = [f"tests/unit/test_x.py::test_{n}[é-{n}]" for n in range(500)]


@pytest.mark.parametrize("total", [1, 2, 3, 7])
def test_every_test_is_in_exactly_one_shard(total):
    for nodeid in IDS:
        assert sum(in_shard(nodeid, index, total) for index in range(total)) == 1


def test_three_shards_are_balanced():
    sizes = [sum(in_shard(nodeid, index, 3) for nodeid in IDS) for index in range(3)]
    assert min(sizes) > 0.7 * max(sizes)


def test_parse():
    assert parse("0/3") == (0, 3)


@pytest.mark.parametrize("value", ["3/3", "1", "/3", "a/3", "-1/3", "0/0", "1/3/5"])
def test_a_bad_value_stops_the_run(value):
    with pytest.raises(ValueError):
        parse(value)
