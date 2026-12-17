"""Shared settings and limits for play, forecasting and delivery."""
import base64
import csv
import json
import subprocess
import sys
import threading
import board_codec
from pathlib import Path

DEFAULTS = Path(__file__).parent / 'predictor' / 'defaults'


def configuration(store):
    path = store.get_settings().get('csv')
    return Path(path) if path else DEFAULTS


def options(store):
    root = configuration(store)

    def rows(name):
        with (root / ('config_client_' + name + '.csv')).open(encoding='utf-8-sig', newline='') as stream:
            return list(csv.DictReader(stream))[2:]

    def values(text):
        return [int(x) for x in text.split('|') if x]

    try:
        game = {r['Key']: r['Value'] for r in rows('game')}
        strategies = {}
        for r in rows('level_fuuu_dup'):
            key = int(r['LevelFuuuDup'])
            if key<1 or key in strategies:
                raise ValueError('策略 ID 无效或重复')
            strategies[key] = dict(progress=values(r['TowerHelpGameProgressParam']),
                                   bag=values(r['TowerHelpBagTileParam']))
        pools = sorted([dict(start=int(r['StartLevel']), list1=values(r['TileList1']), list2=values(r['TileList2']))
                        for r in rows('level_tile')], key=lambda r: r['start'])
        if not pools or not strategies or any(not 1 <= len(s['progress']) < 100 or len(s['bag']) < 7 for s in strategies.values()):
            raise ValueError('策略或图案池为空')
        return dict(strategies=strategies, pools=pools, enabled=game['tower_help_random_switch']=='T',
                    hidden=int(game['hide_tile_help_type']), builtin=root==DEFAULTS)
    except (OSError, KeyError, ValueError, AttributeError) as error:
        raise ValueError(f'请检查设置中的 CSV 配置目录。{error}') from error


def validate(board, code):
    fields = code.split('|') if isinstance(code,str) else []
    if len(fields)!=4 or any(not x.isascii() or not x.isdigit() or int(x)>2147483647 for x in fields):
        raise ValueError('副本参数请填写 A|Seed|幸运值|B 四个非负整数。')
    a, seed, luck, b = map(int, fields)
    effective = []
    for name, kind, value in [('A',-10,a), ('B',-11,b)]:
        count = sum(t['tile_id']==kind for t in board['tiles'])
        limit = min(19, count//3)
        if count%3:
            raise ValueError(f'{name} 有 {count} 张，无法三张成组，请检查模板。')
        if count and value==0:
            raise ValueError(f'{name} 有 {count} 张，请填写 1–{limit} 种。')
        effective.append(min(value,limit))
    return effective[0], seed, luck, effective[1]


def effective_code(board, code):
    return '|'.join(map(str,validate(board,code)))


WORKERS = threading.BoundedSemaphore(2)


def simulate(store,body):
    row = store.candidate_details(body['id'])
    board = json.loads(row['board'])
    raw = board_codec.encode(board,row['name'],row['raw'],crop=row['mode']=='D')
    tasks = body['tasks']
    if not isinstance(tasks,list) or not 1<=len(tasks)<=20:
        raise ValueError('单次请求请选 1–20 组参数。')
    with store.lock:
        root = configuration(store)
        rules = options(store)['strategies']
    checked = []
    for task in tasks:
        for field,low,high in [('slot',1,10),('level',200,10000),('trials',1,10000),
                               ('entropy',0,2**31-1),('strategy',1,2**31-1)]:
            if type(task[field]) is not int or not low<=task[field]<=high:
                raise ValueError(f'{field} 应为 {low}–{high} 的整数。')
        if task['strategy'] not in rules:
            raise ValueError('幸运值策略不存在。')
        checked.append(dict(task,values=validate(board,task['code'])))
    if sum(t['trials'] for t in checked)>10000:
        raise ValueError('单次模拟总局数超过 10000。')
    request = dict(root=str(root),raw=base64.b64encode(raw).decode(),tasks=checked)
    try:
        with WORKERS:
            run = subprocess.run([sys.executable,'-I','-B','-S',str(Path(__file__).with_name('predict.py'))],
                                 input=json.dumps(request),text=True,capture_output=True,timeout=900)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('模拟超过 15 分钟，请减少局数。') from exc
    if run.returncode:
        print(run.stderr,file=sys.stderr,flush=True)
        raise ValueError('模型执行失败，请检查服务日志。')
    result = json.loads(run.stdout)
    if isinstance(result,dict):
        raise ValueError(result['error'])
    return result
