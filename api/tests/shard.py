"""Split the suite across CI jobs: TEST_SHARD="<index>/<total>", index from 0.

Each test goes to the shard its id hashes to, so every test is in exactly one
shard, whatever the collection order. Unset or empty: run everything.
"""
import os
import zlib


def parse(value: str) -> tuple[int, int]:
    index, _, total = value.partition("/")
    if not (index.isdecimal() and total.isdecimal() and int(index) < int(total)):
        raise ValueError(f"TEST_SHARD must be <index>/<total>, index from 0, not {value!r}")
    return int(index), int(total)


def in_shard(nodeid: str, index: int, total: int) -> bool:
    return zlib.crc32(nodeid.encode()) % total == index


def deselect(config, items: list) -> None:
    value = os.environ.get("TEST_SHARD", "")
    if not value:
        return
    index, total = parse(value)
    others = [item for item in items if not in_shard(item.nodeid, index, total)]
    items[:] = [item for item in items if in_shard(item.nodeid, index, total)]
    config.hook.pytest_deselected(items=others)
