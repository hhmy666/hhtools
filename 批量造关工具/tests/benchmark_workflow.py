"""Reproducible worker, queue and history measurements using disposable profiles."""
import argparse
import json
from math import ceil
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import batch_store
import board_codec
import engine
from server import Scheduler


def measure(call, *args):
    start = time.perf_counter()
    result = call(*args)
    return result, round((time.perf_counter() - start) * 1000, 3)


def workers(source_raw, samples):
    plain = dict(a=36, b=0, layers=4, towerCount=0, towerTiles=0)
    cases = [
        ('A-source', 'A', {}), ('B-source', 'B', {}), ('C-default', 'C', {}),
        ('C-groups', 'C', dict(plain, normalStyle='groups', groupLayout='row', groupCount=3,
                               groupTiles=[8, 20, 8], symmetry='x')),
        ('C-ring', 'C', dict(plain, normalStyle='ring', symmetry='x')),
        ('C-five-towers', 'C', dict(towerRegions=['top','left','center','right','bottom'],
                                    towerCount=5, towerTiles=18, centerTowerDirection=1)),
    ]
    results = {}
    for name, mode, params in cases:
        raw = None if mode == 'C' else source_raw
        timings, errors, fingerprints, metrics = [], [], set(), []
        start = time.perf_counter()
        for seed in range(samples):
            try:
                value, elapsed = measure(batch_store.produce, mode, raw, params, seed, 'verify')
            except ValueError as exc:
                errors.append([seed, str(exc)])
                continue
            _, fingerprint, metric = value
            timings.append(elapsed)
            fingerprints.add(fingerprint)
            metrics.append(metric)
        stats = dict(count=len(timings), unique=len(fingerprints), errors=errors,
                     total_ms=round((time.perf_counter()-start)*1000, 2))
        if timings:
            stats.update(median_ms=round(statistics.median(timings), 2),
                         p95_ms=sorted(timings)[ceil(.95 * len(timings)) - 1])
            for key in ('count', 'layers', 'towerTiles', 'outlineDelta', 'revealDelta'):
                stats[key+'_range'] = [min(m[key] for m in metrics), max(m[key] for m in metrics)]
        results[name] = stats
    return results


def queued(profile, processes, count, params=None):
    store = batch_store.Store(profile)
    scheduler = None
    try:
        job_id = store.create_job(dict(mode='C', count=count, seed='queue-replay', workers=processes, params=params or {}))['id']
        start = time.perf_counter()
        scheduler = Scheduler(store)
        while True:
            state = store.state()
            job = next(j for j in state['jobs'] if j['id'] == job_id)
            if job['status'] in {'partial','completed','stopped','failed'}:
                break
            if time.perf_counter()-start > 120 or state['schedulerError']:
                raise RuntimeError(f"Queue {job['status']}, {job['done']}/{count}, {state['schedulerError']}")
            time.sleep(.025)
        wall = time.perf_counter()-start
        attempts = sum(row['attempts'] for row in job['progress'])
        hashes = sorted(engine.fingerprint(store.board(c['id'])) for c in job['candidates'])
        return dict(done=job['done'], status=job['status'], attempts=attempts,
                    wall_s=round(wall,3), candidates_per_s=round(job['done']/wall,2),
                    rejections=job['rejections']), hashes
    finally:
        if scheduler:
            scheduler.close()
        store.db.close()


def inventory(profile, source_raw):
    store = batch_store.Store(profile)
    archive = profile / 'history'
    archive.mkdir()
    try:
        files = 64
        source = board_codec.decode(source_raw)
        for i in range(files):
            (archive / f'{i}.bytes').write_bytes(board_codec.encode(source, f'bench{i}', source_raw))
        body = {'paths':[str(archive)]}
        cold, cold_ms = measure(store.import_history, body)
        warm, warm_ms = measure(store.import_history, body)
        assert cold['scanned'] == warm['scanned'] == files and cold['added'] == 1
        assert warm['added'] == cold['errorCount'] == warm['errorCount'] == 0
        sources = [store.import_one((archive / f'{i}.bytes').read_bytes())['id'] for i in range(10)]
        request = dict(mode='B', sourceIds=sources, count=500, seed=3)
        plan, preflight_ms = measure(store.preflight, request)
        assert plan['target'] == 5000 and plan['valid']
        job, insert_ms = measure(store.create_job, request)
        snapshot, state_ms = measure(store.state)
        delta, delta_ms = measure(store.state, snapshot['cursor'])
        assert delta['unchanged'] and snapshot['jobs'][0]['id'] == job['id']
        return dict(history_files=files, history_cold_ms=cold_ms, history_warm_ms=warm_ms,
                    preflight_5000_ms=preflight_ms, enqueue_5000_ms=insert_ms,
                    state_5000_ms=state_ms, unchanged_ms=delta_ms)
    finally:
        store.db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=5)
    parser.add_argument('--queue-size', type=int, default=12)
    parser.add_argument('--source', type=Path, default=ROOT.parent / 'ai减少塔占比/塔占比修改工具/scripts/tests/fixtures/hr0029_m.bytes')
    args = parser.parse_args()
    if args.samples < 1 or not 1 <= args.queue_size <= 500:
        parser.error('samples >= 1 and queue-size in [1, 500] required')
    raw = args.source.read_bytes()
    result = dict(platform=platform.platform(), python=platform.python_version(), available_workers=batch_store.MAX_WORKERS,
                  source=board_codec.decode(raw)['template_id'], source_sha256=batch_store.digest(raw), samples=args.samples,
                  queue_size=args.queue_size, workers=workers(raw, args.samples))
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        result['inventory'] = inventory(folder / 'inventory', raw)
        result['queues'] = {}
        hashes = []
        for processes in sorted({1, min(4,batch_store.MAX_WORKERS)}):
            row, shapes = queued(folder / f'queue{processes}', processes, args.queue_size)
            result['queues'][processes] = row
            hashes.append(shapes)
        result['same_queue_geometry'] = all(shapes == hashes[0] for shapes in hashes)
        ring = dict(a=36, b=0, layers=4, towerCount=0, towerTiles=0, normalStyle='ring', symmetry='x')
        result['ring_12'], _ = queued(folder / 'ring', 1, 12, ring)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    healthy_workers = all(row['count'] == args.samples for row in result['workers'].values())
    healthy_queues = all(row['status'] == 'completed' and row['done'] == args.queue_size
                         for row in result['queues'].values())
    ring_queue = result['ring_12']
    if not (healthy_workers and healthy_queues and result['same_queue_geometry']
            and ring_queue['status'] == 'completed' and ring_queue['done'] == 12):
        sys.exit(1)


if __name__ == '__main__':
    main()
