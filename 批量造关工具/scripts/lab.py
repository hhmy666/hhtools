"""Local simulation and parameter jobs. Only confirmed plans count towards coverage."""
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import ExitStack
from pathlib import Path
import base64
import hashlib
import json
import multiprocessing
import os
import re
import sqlite3
import subprocess
import threading
import time
import uuid

import board_codec
from engine import STRUCTURES
import experiment
import level_table
from batch_store import MAX_WORKERS


def digest(value):
    return hashlib.sha256(value).hexdigest()


def number(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{label}应为 {low}–{high} 的整数。')
    return value


def capacity():
    try:
        if hasattr(os, 'sysconf') and 'SC_PHYS_PAGES' in os.sysconf_names:
            memory = os.sysconf('SC_PHYS_PAGES') * os.sysconf('SC_PAGE_SIZE')
        else:
            memory = int(subprocess.check_output(['sysctl', '-n', 'hw.memsize'], timeout=2))
    except (OSError, ValueError, subprocess.SubprocessError):
        memory = 4 * 1024**3
    return max(1, min(MAX_WORKERS, int(memory / 1024**3)))


def snapshot(store, ident):
    if ident.startswith('s_'):
        with store.lock:
            row = store.db.execute('SELECT name,raw FROM sources WHERE id=?', (ident,)).fetchone()
        if not row:
            raise ValueError('导入记录已不存在，请重新导入。')
        return row['name'], row['raw'], row['raw']
    row = store.candidate_details(ident)
    raw = board_codec.encode(json.loads(row['board']), row['name'], row['raw'], crop=row['mode']=='D')
    return row['name'], raw, row['raw'] if row['source'] else None


def summary(board):
    ids = [t['tile_id'] for t in board['tiles']]
    a, b = ids.count(-10), ids.count(-11)
    result = dict(a=a, b=b, towers=len(board['towers']), other=len(ids)-a-b)
    if result['other']:
        result['structures'] = {letter:ids.count(k) for k,letter in STRUCTURES.items() if k in ids}
    return result


def official(store, ident):
    if not ident.startswith('s_'):
        raise ValueError('新候选请从验证导出页先导出对应版本。')
    name, raw, _ = snapshot(store, ident)
    root = store.get_settings()['repo']
    if not root or not re.fullmatch(r'[\w-][\w.-]{0,179}', name):
        raise ValueError('请核对模板库路径与模板 ID。')
    path = Path(root) / (name + '_m.bytes')
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 2*1024**2:
        raise ValueError(f'正式模板库缺少有效文件 {name}，请先同步。')
    current = path.read_bytes()
    if board_codec.decode_id(current) != name or board_codec.content_digest(current) != board_codec.content_digest(raw):
        raise ValueError(f'{name} 与正式模板库内容不一致，请核对版本。')
    return name, board_codec.decode(raw), digest(current)


def simulate_one(data, root, task):
    # The predictor has its own import tree. Load it only inside spawned workers.
    from predict import predict
    return predict(dict(raw=data, root=root, tasks=[task]))[0]


def model_signature():
    base = Path(__file__).parent
    h = hashlib.sha256()
    for path in sorted([base/'predict.py', *(base/'predictor').rglob('*.py'),
                        *(base/'predictor/resources').rglob('*.json')]):
        h.update(path.read_bytes())
    return h.hexdigest()


def settings_signature(root):
    h = hashlib.sha256()
    for key in ('game','level_fuuu_dup','tile','level_tile'):
        h.update((root/f'config_client_{key}.csv').read_bytes())
    return h.hexdigest()


def seed_range(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{1,2}(-\d{1,2})?', value):
        raise ValueError('种子填 0–31 的单个整数或范围，如 0-15。')
    parts = list(map(int, value.split('-')))
    if not 0 <= parts[0] <= parts[-1] <= 31:
        raise ValueError('种子范围应在 0–31 内且下限不大于上限。')
    return range(parts[0],parts[-1]+1)


def pair(code):
    a, _, _, b = map(int, code.split('|'))
    return a,b


def ordered(left, right, original, i, j):
    if left is None or right is None:
        return True
    for k in range(2):
        if left[k] < right[k] and not (original and left[k] == original[i][k] and right[k] == original[j][k]):
            return False
    return True


def options_for(row, counts):
    a, b = pair(row['code'])
    ranges = []
    for key, base, floor in [('a',a,4), ('b',b,3)]:
        cap = min(19,counts[key]//3)
        floor = min(cap,floor)
        if not counts[key]:
            ranges.append([0])
            continue
        span = row.get(key,1)
        if isinstance(span,list) and len(span)==2:
            lo = number(span[0],floor,2147483647,key.upper()+' 下限')
            hi = number(span[1],lo,2147483647,key.upper()+' 上限')
            lo,hi = min(lo,cap),min(hi,cap)
        else:
            radius = number(span,0,2,'允许调整范围')
            lo,hi = max(floor,base-radius),min(cap,base+radius)
        ranges.append(range(lo,hi+1))
    # Keep the original pair first, then vary one field before varying both.
    def priority(p):
        x,y = p[0]-a,p[1]-b
        return max(abs(x),abs(y)),abs(x)+abs(y),abs(y),-x,-y
    return sorted(((x,y) for x in ranges[0] for y in ranges[1]),key=priority)


def loss(result, row):
    target = row['goal']
    cost = result['mean_cost']
    lower = target * (1 - (0 if row['direction']=='up' else row['tolerance']/100))
    upper = target * (1 + (0 if row['direction']=='down' else row['tolerance']/100))
    distance = max(0,lower-cost,cost-upper)/max(1,target)
    for key,metric,scale in [('win','naked_win_rate',100),('time','mean_duration_seconds',1/60)]:
        if row.get(key):
            lo, hi = row[key]
            if result.get(metric) is None:
                distance += 1
            else:
                value = result[metric]*scale
                distance += max(0,lo-value,value-hi)/max(1,hi)
    return distance, abs(cost-target)


def original_pairs(records,obj,source,board):
    origin = obj.get('origin')
    if origin and origin in records and source:
        record = records[origin][0]
        if record['TemplateId'].strip()==board_codec.decode_id(source):
            try:
                return [pair(experiment.effective_code(board,record[k])) for k in level_table.PARAMS]
            except (ValueError,TypeError):
                return None
    return None


def feasible(rows, counts, original, fixed):
    """Prune against both confirmed neighbours and later search ranges before simulating."""
    allowed = {}
    for i in reversed(range(10)):
        if i in rows:
            pairs = options_for(rows[i],counts)
        elif fixed[i]:
            pairs = [pair(fixed[i])]
        else:
            continue
        if allowed:
            j = min(allowed)
            pairs = [p for p in pairs if any(ordered(p,q,original,i,j) for q in allowed[j])]
        if not pairs:
            raise ValueError(f'副本{i+1} 的 A/B 与牌量、范围或后续副本冲突，请检查基准或放宽范围。')
        allowed[i] = pairs
    prior = None
    for i in sorted(allowed):
        if prior is not None:
            allowed[i] = [p for p in allowed[i] if any(ordered(q,p,original,prior,i) for q in allowed[prior])]
        prior = i
    return allowed


class Lane:
    """One row. Advance A/B only after all seeds of the current pair have failed."""
    def __init__(self, batch, item, row, pairs, previous):
        self.batch, self.item, self.row = batch, item, row
        self.slot = row['slot']
        self.search = batch['summary']['kind']=='target'
        self.previous = previous
        self.best = None
        self.pending = set()
        self.pairs = iter(pairs)
        self.codes = deque()
        self.finished = False
        self.attempted = 0

    def next_codes(self):
        if self.codes or self.pending:
            return
        chosen = next(self.pairs,None)
        if chosen is None:
            self.complete(self.best)
            return
        if self.search:
            luck = self.row['code'].split('|')[2]
            self.codes.extend(f'{chosen[0]}|{seed}|{luck}|{chosen[1]}' for seed in seed_range(self.row['seeds']))
        else:
            self.codes.append(self.row['code'])

    def receive(self, result, cached):
        if self.finished:
            return
        self.attempted += 1
        self.batch['summary']['reused' if cached else 'computed'] += 1
        if not self.search:
            self.complete(result)
            return
        score = loss(result,self.row)
        if not self.best or score < loss(self.best,self.row):
            self.best = result
        if score[0] == 0:
            higher = self.previous is not None and result['mean_cost'] > self.previous
            if not (higher and self.row.get('avoidRise')):
                self.complete(result)

    def complete(self, result=None, error=None):
        self.finished = True
        out = dict(id=self.item['id'],levelId=self.item['levelId'],name=self.item['name'],
                   slot=self.slot,attempted=self.attempted)
        if error:
            out['error'] = error
        elif result:
            out.update(result)
            if self.search:
                out.update(goal=self.row['goal'],matched=loss(result,self.row)[0]==0,
                           rise=self.previous is not None and result['mean_cost'] > self.previous)
        self.batch['results'].append(out)
        self.batch['summary']['done'] += 1
        self.item['last'] = out
        self.batch['dirty'] = True


class Lab:
    def __init__(self, store):
        self.store = store
        self.limit = capacity()
        self.model = model_signature()
        self.lock = threading.RLock()
        self.db = sqlite3.connect(store.data/'simulation.sqlite3',check_same_thread=False)
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, codes TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, result TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, summary TEXT, request TEXT, results TEXT);
        """)
        for key, data in self.db.execute('SELECT id,summary FROM tasks').fetchall():
            meta = json.loads(data)
            if meta['status'] in ('running','queued','paused'):
                meta.update(status='stopped',message='服务重启，已保留完成的结果')
                self.db.execute('UPDATE tasks SET summary=? WHERE id=?',(json.dumps(meta),key))
        self.db.commit()
        self.jobs = deque()
        self.running = {}
        self.pool = None
        self.wake = threading.Event()
        self.stop = False
        self.thread = threading.Thread(target=self.loop,daemon=True,name='simulation-dispatch')
        self.thread.start()

    def close(self):
        self.stop = True
        self.wake.set()
        self.thread.join()
        if self.pool:
            self.pool.shutdown(wait=True,cancel_futures=True)
        self.db.close()

    @property
    def auto(self):
        # Leave one core for the interface when possible, and account for generation.
        return max(1,min(self.limit,MAX_WORKERS-1-len(self.store.live_units)))

    def plan(self, ident, level):
        with self.lock:
            row = self.db.execute('SELECT codes FROM plans WHERE id=?',(json.dumps([ident,level]),)).fetchone()
        return json.loads(row[0]) if row else [None]*10

    def checked_plan(self, obj, records):
        ident, level = obj['id'], obj.get('levelId','')
        board = self.store.board(ident)
        codes = obj['codes']
        if not isinstance(codes,list) or len(codes)!=10 or not any(codes):
            raise ValueError('请核对保存的副本数量。')
        saved = self.plan(ident,level)
        if obj.get('expected',saved)!=saved:
            raise ValueError('另一处已更新此方案，请重新载入后再保存，避免覆盖已有副本。')
        source = snapshot(self.store,ident)[2] if obj.get('origin') else None
        original = original_pairs(records,obj,source,board)
        checked, errors = list(saved), []
        for i,code in enumerate(codes):
            if code is None:
                continue
            try:
                checked[i] = experiment.effective_code(board,code)
            except ValueError as exc:
                errors.append(f'副本{i+1} · {exc}')
        # Restore rejected edits before checking their neighbours again.
        while True:
            prior = None
            for i,code in enumerate(checked):
                if code is None:
                    continue
                if prior is not None and not ordered(pair(checked[prior]),pair(code),original,prior,i):
                    reject = i if checked[i]!=saved[i] else prior
                    reason = f'副本{prior+1} 与副本{i+1} 的 A/B 顺序冲突'
                    if checked[reject]==saved[reject]:
                        raise ValueError(reason)
                    errors.append(f'副本{reject+1} · {reason}')
                    checked[reject] = saved[reject]
                    break
                prior = i
            else:
                return checked, errors

    def save(self, body):
        items = body.get('items')
        if not isinstance(items,list) or not 1<=len(items)<=500:
            raise ValueError('请选择要保存的模板。')
        records, source_error = {}, None
        if any(obj.get('origin') for obj in items):
            try:
                with ExitStack() as stack:
                    records = level_table.table(self.store,stack)[-1]
            except (ValueError,OSError) as exc:
                source_error = str(exc)
        accepted, errors = [], []
        for i,obj in enumerate(items):
            try:
                if obj.get('origin') and source_error:
                    raise ValueError(source_error)
                codes, issues = self.checked_plan(obj,records)
                errors.extend(dict(index=i,reason=reason) for reason in issues)
                if any(codes) and (not issues or codes!=obj.get('expected')):
                    accepted.append(dict(index=i,codes=codes))
            except (ValueError,OSError) as exc:
                errors.append(dict(index=i,reason=str(exc)))
        if body.get('preview'):
            return dict(accepted=accepted,errors=errors)
        if errors:
            raise ValueError(errors[0]['reason'])
        with self.lock, self.db:
            changes = []
            for entry in accepted:
                obj = items[entry['index']]
                ident, level = obj['id'], obj.get('levelId','')
                if 'expected' in obj and obj['expected'] != self.plan(ident,level):
                    raise ValueError('另一处已更新此方案，请重新载入后再保存，避免覆盖已有副本。')
                changes.append((json.dumps([ident,level]),json.dumps(entry['codes'])))
            self.db.executemany('INSERT OR REPLACE INTO plans VALUES(?,?)',changes)
        return dict(saved=len(changes))

    def inputs(self, body):
        records, errors, merged = {}, [], []
        warning = ''
        try:
            with ExitStack() as stack:
                records = level_table.table(self.store,stack)[-1]
        except (ValueError,OSError) as exc:
            warning = str(exc)
        by_name = {}
        for level,(r,_,_) in records.items():
            by_name.setdefault(r['TemplateId'].strip(),[]).append(level)
        refs = []
        if 'levels' in body:
            levels = body['levels']
            if not isinstance(levels,list) or not 1<=len(levels)<=500:
                raise ValueError('请输入 1–500 个关卡 ID。')
            if warning:
                raise ValueError(warning)
            resolved = {}
            for key in levels:
                try:
                    if key not in records:
                        raise ValueError('未找到关卡 ID。')
                    name = records[key][0]['TemplateId'].strip()
                    if name not in resolved:
                        obj = self.store.import_sources(dict(ids=[name]))['sources'][0]
                        if obj['name'] != name:
                            raise ValueError('模板内部 ID 与关卡表不符。')
                        resolved[name] = obj['id']
                    refs.append((resolved[name],key))
                except (ValueError,OSError) as exc:
                    errors.append(dict(name=key,error=str(exc)))
        elif 'candidates' in body:
            refs = [(r['id'],r.get('levelId','')) for r in body['candidates']]
        else:
            # Distinct template IDs carry different parameters even for identical layouts.
            for field in ('files','ids'):
                if not isinstance(body.get(field,[]),list) or len(body.get(field,[]))>500:
                    raise ValueError('一次最多导入 500 份模板。')
                for value in body.get(field,[]):
                    try:
                        obj = self.store.import_sources({field:[value]})['sources'][0]
                        refs.append((obj['id'],''))
                    except (ValueError,OSError) as exc:
                        errors.append(dict(name=value if field=='ids' else value['name'],error=str(exc)))
        seen, items = set(), []
        for ident, level in refs:
            if (ident,level) in seen:
                merged.append(level or self.store.board(ident)['template_id'])
                continue
            seen.add((ident,level))
            try:
                name,raw,source = snapshot(self.store,ident)
                counts = summary(board_codec.decode(raw))
                source_name = board_codec.decode_id(source) if source else ''
                choices = by_name.get(source_name,[])
                origin = level if level in choices else (choices[0] if len(choices)==1 else '')
                codes = [records[origin][0][k] for k in level_table.PARAMS] if origin in choices else None
                items.append(dict(id=ident,name=name,levelId=level,counts=counts,sourceName=source_name,
                                  sourceCounts=summary(board_codec.decode(source)) if source else None,
                                  levels=choices,origin=origin,original=codes,saved=self.plan(ident,level)))
            except (ValueError,OSError) as exc:
                errors.append(dict(name=level or ident,error=str(exc)))
        return dict(items=items,errors=errors,merged=merged,warning=warning,limit=self.limit,auto=self.auto)

    def prepare(self, obj, kind, records):
        name, raw, source = snapshot(self.store,obj['id'])
        board = board_codec.decode(raw)
        counts = summary(board)
        rows, errors, seen = {}, [], set()
        for r in obj['rows']:
            if r.get('previous') is not None and type(r['previous']) not in (int,float):
                raise ValueError('请核对上一副本消耗。')
            i = number(r['slot'],1,10,'副本编号')-1
            if i in seen:
                raise ValueError('同一副本重复。')
            seen.add(i)
            try:
                r['code'] = experiment.effective_code(board,r['code'])
            except ValueError as exc:
                if kind!='simulation':
                    raise ValueError(f'副本{i+1} · {exc}') from exc
                errors.append(dict(id=obj['id'],levelId=obj.get('levelId',''),name=name,slot=i+1,error=str(exc)))
                continue
            if kind=='target':
                number(r['goal'],1,2147483647,'目标消耗')
                if type(r['tolerance']) not in (int,float) or not 0<=r['tolerance']<=100 or r['direction'] not in ('both','up','down'):
                    raise ValueError('请核对允许偏差与方向。')
                seed_range(r['seeds'])
                for key,cap in [('win',100),('time',10000)]:
                    if r.get(key):
                        lo,hi = r[key]
                        if not 0<=lo<=hi<=cap:
                            raise ValueError('目标范围无效。')
            rows[i] = r
        if not seen:
            raise ValueError('请至少选择一个副本。')
        original = original_pairs(records,obj,source,board)
        fixed = obj.get('fixed',[None]*10)
        if not isinstance(fixed,list) or len(fixed)!=10:
            raise ValueError('请核对基准副本。')
        if kind!='simulation':
            for i,code in enumerate(fixed):
                if code and i not in rows:
                    fixed[i] = experiment.effective_code(board,code)
        if kind=='rule':
            fixed = [rows[i]['code'] if i in rows else fixed[i] for i in range(10)]
            feasible({},counts,original,fixed)
        allowed = feasible(rows,counts,original,fixed) if kind=='target' else {}
        return dict(id=obj['id'],levelId=obj.get('levelId',''),name=name,rows=rows,errors=errors,waiting=deque(sorted(rows)),
                    raw=base64.b64encode(raw).decode(),signature=digest(raw),
                    allowed=allowed,original=original,fixed=fixed,last=None)

    def start(self, body):
        kind = body['kind']
        if kind not in ('simulation','target','rule') or not isinstance(body['items'],list) or not 1<=len(body['items'])<=500:
            raise ValueError('请选择 1–500 个模板。')
        workers = number(body.get('workers',0),0,self.limit,'进程数') or self.auto
        root = experiment.configuration(self.store)
        config = ''
        if kind!='rule':
            number(body['level'],200,10000,'关位')
            number(body['trials'],1,10000,'模拟局数')
            if body['strategy'] not in experiment.options(self.store)['strategies']:
                raise ValueError('幸运值策略无效。')
            config = settings_signature(root)
        records = {}
        if kind!='simulation' and any(r.get('origin') for r in body['items']):
            with ExitStack() as stack:
                records = level_table.table(self.store,stack)[-1]
        meta = dict(id='sim_'+uuid.uuid4().hex,kind=kind,status='queued',created=time.time(),
                    target=0,done=0,computed=0,reused=0,workers=workers,message='排队中',
                    name=body['items'][0]['id'],templates=len(body['items']))
        batch = dict(summary=meta,request=body,root=str(root),config=config,results=[],lanes=deque(),dirty=True)
        for obj in body['items']:
            try:
                item = self.prepare(obj,kind,records)
            except ValueError as exc:
                if len(body['items'])==1:
                    raise
                batch['results'].append(dict(id=obj['id'],levelId=obj.get('levelId',''),name=obj.get('name',''),error=str(exc)))
                meta['done']+=1
                meta['target']+=1
                continue
            if meta['name']==body['items'][0]['id']:
                meta['name']=item['name']
            batch['results'].extend(item['errors'])
            meta['done']+=len(item['errors'])
            meta['target']+=len(item['rows'])+len(item['errors'])
            if kind=='rule':
                for i,r in item['rows'].items():
                    batch['results'].append(dict(id=item['id'],levelId=item['levelId'],name=item['name'],slot=i+1,code=r['code']))
                    meta['done']+=1
            elif kind=='simulation':
                for row in item['rows'].values():
                    batch['lanes'].append(Lane(batch,item,row,[pair(row['code'])],None))
            else:
                self.follow(batch,item)
        with self.lock:
            self.finish_if_done(batch)
            with self.db:
                self.db.execute('INSERT INTO tasks VALUES(?,?,?,?)',(meta['id'],json.dumps(meta),json.dumps(body),json.dumps(batch['results'])))
            if batch['lanes']:
                self.jobs.append(batch)
                self.wake.set()
            return dict(meta)

    def follow(self, batch, item):
        if not item['waiting']:
            return
        i = item['waiting'].popleft()
        values = item['allowed'][i]
        last = item['last']
        before = None
        if last:
            if last.get('error'):
                for j in item['waiting']:
                    Lane(batch,item,item['rows'][j],[],None).complete(error='前序副本计算失败')
                item['waiting'].clear()
                Lane(batch,item,item['rows'][i],[],None).complete(error='前序副本计算失败')
                return
            j = last['slot']-1
            item['allowed'][j] = [pair(last['code'])]
            before = last['mean_cost']
        prior = max((k for k in item['allowed'] if k<i),default=None)
        if prior is not None:
            values = [p for p in values if ordered(item['allowed'][prior][0],p,item['original'],prior,i)]
        batch['lanes'].append(Lane(batch,item,item['rows'][i],values,item['rows'][i].get('previous',before)))

    def finish_if_done(self,batch):
        meta = batch['summary']
        if not batch['lanes']:
            errors = sum('error' in r for r in batch['results'])
            meta.update(status=('failed' if errors==meta['target'] else 'partial') if errors else 'completed',
                        message=f'完成 {meta["done"]-errors} 项，失败 {errors} 项' if errors else '已完成')

    def active_count(self):
        with self.lock:
            return sum(b['summary']['status'] in ('queued','running') for b in self.jobs)

    def request(self, body):
        with self.lock:
            if not body.get('id'):
                return dict(jobs=[json.loads(r[0]) for r in self.db.execute('SELECT summary FROM tasks ORDER BY rowid DESC')])
            key = body['id']
            batch = next((b for b in self.jobs if b['summary']['id']==key),None)
            if batch and body.get('action') and batch['summary']['status']!='stopped':
                status = {'pause':'paused','resume':'queued','stop':'stopped'}[body['action']]
                batch['summary'].update(status=status,message={'paused':'已暂停','queued':'排队中','stopped':'已停止'}[status])
                self.persist(batch)
                self.wake.set()
            # Results are appended once per completed lane. Snapshot under the scheduler lock.
            if batch and 'after' in body and not body.get('detail'):
                after = number(body['after'],0,len(batch['results']),'已读取结果数')
                return dict(summary=dict(batch['summary']),request=None,results=batch['results'][after:])
            row = self.db.execute('SELECT summary,request,results FROM tasks WHERE id=?',(key,)).fetchone()
            if not row:
                raise ValueError('未找到任务。')
            meta = json.loads(row[0])
            detail = body.get('detail')
            results = json.loads(row[2]) if detail or 'after' in body or meta['status'] in ('completed','stopped','partial','failed') else []
            after = 0 if detail else number(body.get('after',0),0,len(results),'已读取结果数')
            return dict(summary=meta,request=json.loads(row[1]) if detail else None,results=results[after:])

    def persist(self,batch):
        m = batch['summary']
        with self.db:
            self.db.execute('UPDATE tasks SET summary=?,results=? WHERE id=?',
                            (json.dumps(m),json.dumps(batch['results']),m['id']))
        batch['dirty']=False

    def send(self,lane):
        batch, row = lane.batch, lane.row
        req,meta = batch['request'],batch['summary']
        lane.next_codes()
        if not lane.codes:
            return False
        code = lane.codes.popleft()
        task = dict(slot=lane.slot,level=req['level'],strategy=req['strategy'],trials=req['trials'],
                    values=list(map(int,code.split('|'))),entropy=76879)
        key = digest(json.dumps([self.model,batch['config'],lane.item['signature'],task],sort_keys=True).encode())
        cached = self.db.execute('SELECT result FROM cache WHERE key=?',(key,)).fetchone()
        if cached:
            lane.receive(json.loads(cached[0]),True)
        else:
            if key not in self.running:
                if self.pool is None:
                    self.pool = ProcessPoolExecutor(max_workers=self.limit,mp_context=multiprocessing.get_context('spawn'))
                future = self.pool.submit(simulate_one,lane.item['raw'],batch['root'],task)
                future.add_done_callback(lambda _:self.wake.set())
                self.running[key] = (future,[])
            self.running[key][1].append(lane)
            lane.pending.add(key)
        meta.update(status='running',message=f'{lane.item["name"]} · 副本{lane.slot} · {code}')
        batch['dirty']=True
        return True

    def collect(self):
        for key,(future,lanes) in list(self.running.items()):
            if not future.done():
                continue
            del self.running[key]
            try:
                result = future.result()
                if settings_signature(Path(lanes[0].batch['root']))!=lanes[0].batch['config']:
                    raise ValueError('模拟配置已变化，请重新提交。')
                self.db.execute('INSERT OR REPLACE INTO cache VALUES(?,?)',(key,json.dumps(result,allow_nan=False)))
            except Exception as exc:
                if isinstance(exc,BrokenProcessPool) and self.pool:
                    self.pool.shutdown(wait=False,cancel_futures=True)
                    self.pool=None
                for lane in lanes:
                    if not lane.finished:
                        lane.complete(error=str(exc))
            else:
                for i,lane in enumerate(lanes):
                    lane.pending.discard(key)
                    if lane.batch['summary']['status']!='stopped':
                        lane.receive(result,i>0)
                        lane.batch['dirty']=True
        self.db.commit()

    def loop(self):
        while not self.stop:
            self.wake.wait(.15)
            self.wake.clear()
            with self.lock:
                self.collect()
                # Submit only when a worker is available. Round-robin across jobs and boards.
                for _ in range(self.limit*2):
                    advanced = False
                    for _ in range(len(self.jobs)):
                        b = self.jobs.popleft()
                        m, lanes = b['summary'], b['lanes']
                        if m['status']=='stopped':
                            continue
                        for _ in range(len(lanes)):
                            lane = lanes.popleft()
                            if lane.finished:
                                if lane.search:
                                    self.follow(b,lane.item)
                                advanced=True
                            else:
                                lanes.append(lane)
                        self.finish_if_done(b)
                        if not lanes:
                            self.persist(b)
                            continue
                        self.jobs.append(b)
                        if m['status']=='paused' or len(self.running)>=max(1,self.limit-len(self.store.live_units)):
                            continue
                        if sum(len(l.pending) for l in lanes)>=m['workers']:
                            continue
                        for _ in range(len(lanes)):
                            lane=lanes[0]
                            lanes.rotate(-1)
                            try:
                                if self.send(lane) or lane.finished:
                                    advanced=True
                                    break
                            except Exception as exc:
                                lane.complete(error=str(exc))
                                advanced=True
                                break
                        if advanced:
                            break
                    if not advanced:
                        break
                for b in self.jobs:
                    if b['dirty']:
                        self.persist(b)
                if advanced and len(self.running)<self.limit:
                    self.wake.set()
