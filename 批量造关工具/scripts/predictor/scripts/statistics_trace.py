"""Per-run observations from primary first-play rollouts only."""
from collections import Counter

bins = []
dead = []
failed = []


def reset():
    bins[:] = [Counter() for _ in range(5)]
    dead.clear()
    failed.clear()


def add(timeline, first, won):
    if first is not None:
        dead.append(first)
        if not won:
            failed.append(first)
    seen = set()
    tools = 0
    for progress, size, capacity, used in timeline:
        i = min(4, progress // 20)
        row = bins[i]
        row.update(reached=int(i not in seen), clicks=1, occupied=size,
                   high=int(size == capacity-1), full=int(size >= capacity), props=used-tools,
                   expanded=int(capacity == 8))
        seen.add(i)
        tools = used
