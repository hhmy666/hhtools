"""Visual comparison is advisory. Never change the delivery registry."""
from contextlib import closing
from pathlib import Path
import json
import logging
import sqlite3
import threading
import time
import zlib

import board_codec
import engine

LOCK = threading.Lock()
IDENTITY = (1,0,0,1)
WEIGHTS = (30,25,20,15,10)


def features(board, matrix=IDENTITY):
    def xy(x,y):
        return engine._transform(x,y,matrix)
    points=[xy(t['x'],t['y']) for t in board['tiles']]
    left,top=map(min,zip(*points))
    def pos(x,y):
        u,v=xy(x,y)
        return u-left,v-top
    waves=engine._waves(board)
    cells={(x-left+i,y-top+j) for x,y in points for i,j in engine.SQUARE}
    visible={pos(x,y) for x,y,z in waves[1]}
    towers=set()
    for x,y,h,d in engine._parts(board)[1]:
        towers.add((*pos(x,y),h,*xy(*engine.VECTORS[d])))
    layers={(*pos(t['x'],t['y']),t['z']) for t in board['tiles']}
    reveal={(*pos(x,y),n) for n,tiles in waves.items() for x,y,z in tiles}
    return (cells,visible,towers,layers,reveal),(left,top)


def dice(a,b):
    return 2*len(a&b)/(len(a)+len(b)) if a or b else 1


def score(a,b):
    values=[dice(x,y) for x,y in zip(a,b)]
    weights=list(WEIGHTS)
    if not a[2] and not b[2]:
        weights[2]=0
    return sum(v*w for v,w in zip(values,weights))/sum(weights),values


def quality(board):
    f,_=features(board)
    cells,visible,towers,layers,reveal=f
    mirrors=[features(board,m)[0] for m in ((-1,0,0,1),(1,0,0,-1),(-1,0,0,-1))]
    outline=max(dice(cells,g[0]) for g in mirrors)
    pairs=max(dice(towers,g[2]) for g in mirrors)
    w,h=[max(axis)+1 for axis in zip(*cells)]
    balance=1-sum(abs(sum(axis)/len(cells)-(span-1)/2)/span for axis,span in zip(zip(*cells),(w,h)))
    normal,_,_,_,_,joint,separate=engine._profile(board)
    floating=sum(z>0 and not any((x+i,y+j,z-1) in normal for i,j in engine.NEIGHBORS) for x,y,z in normal)
    structure=1-min(1,(joint+separate+2*floating)/max(1,len(normal)))
    wave_counts=list(map(len,engine._waves(board).values()))
    pace=1-sum(abs(a-b) for a,b in zip(wave_counts,wave_counts[1:]))/(2*len(layers))
    values=[.5*(balance+outline),pairs,structure,pace,min(1,len(cells)/(w*h*.75))]
    weights=[30,20 if towers else 0,20,15,15]
    return dict(total=round(sum(x*y for x,y in zip(weights,values))*100/sum(weights)),
                parts=[round(100*v) if w else None for v,w in zip(values,weights)])


def bitmap(points):
    return sum(1<<(y*32+x) for x,y in points if x<32 and y<32)


class Catalog:
    def __init__(self):
        self.stamp=None
        self.rows=[]
        self.skipped=0

    def refresh(self,store,root):
        stamp=(root,root.stat().st_mtime_ns)
        if stamp==self.stamp and time.monotonic()-self.last<60:
            return
        with closing(sqlite3.connect(store.data/'visual-v1.sqlite3')) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS shapes(path TEXT PRIMARY KEY,stamp TEXT,name TEXT,bits TEXT,shape BLOB)')
            known=dict(db.execute('SELECT path,stamp FROM shapes'))
            skipped=0
            for path in root.glob('*_m.bytes'):
                if path.is_symlink() or not path.is_file():
                    continue
                stat=path.stat()
                key=f'{stat.st_size}/{stat.st_mtime_ns}/{stat.st_ctime_ns}'
                if known.pop(str(path),None)==key:
                    continue
                try:
                    if stat.st_size>2097152:
                        raise ValueError('模板过大')
                    board=board_codec.decode(path.read_bytes())
                    f,_=features(board)
                    packed=zlib.compress(json.dumps(f,default=list).encode(),1)
                    db.execute('INSERT OR REPLACE INTO shapes VALUES(?,?,?,?,?)',
                               (str(path),key,board['template_id'],hex(bitmap(f[0])),packed))
                except (OSError,ValueError,TypeError,IndexError,KeyError):
                    logging.exception('跳过无法索引的模板 %s',path)
                    db.execute('DELETE FROM shapes WHERE path=?',(str(path),))
                    skipped+=1
            db.executemany('DELETE FROM shapes WHERE path=?',[(p,) for p in known])
            self.rows=[(path,name,int(bits,16),shape) for path,name,bits,shape in db.execute('SELECT path,name,bits,shape FROM shapes')]
            self.last=time.monotonic()
            self.stamp=stamp
            self.skipped=skipped

    def closest(self,board,exclude):
        variants=[(m,*features(board,m)) for m in engine.MATRICES]
        masks=[(bitmap(f[0]),len(f[0])) for _,f,_ in variants]
        def coarse(row):
            bits=row[2]
            n=bits.bit_count()
            return max((bits&mask).bit_count()/(n+k) for mask,k in masks)
        from heapq import nlargest
        shortlist=nlargest(80,(row for row in self.rows if row[1].casefold()!=exclude.casefold()),key=coarse)
        matches=[]
        for path,name,_,shape in shortlist:
            target=[set(map(tuple,part)) for part in json.loads(zlib.decompress(shape))]
            (similarity,parts),m,origin=max(((score(f,target),m,o) for m,f,o in variants),key=lambda v:v[0][0])
            if similarity>=.8:
                matches.append((similarity,name,path,parts,m,origin))
        result=[]
        for value,name,path,parts,m,(ox,oy) in sorted(matches,reverse=True)[:3]:
            other=board_codec.decode(Path(path).read_bytes())
            _,(x0,y0)=features(other)
            a,b,c,d=m
            for t in other['tiles']+other['towers']:
                t['x'],t['y']=engine._transform(t['x']-x0+ox,t['y']-y0+oy,(a,c,b,d))
                if 'direction' in t:
                    t['direction']=engine.VECTORS.index(engine._transform(*engine.VECTORS[t['direction']],(a,c,b,d)))
            result.append(dict(name=name,board=other,percent=int(value*100+1e-8),parts=[round(v*100) for v in parts],
                               noTowers=not other['towers'] and not board['towers']))
        return result


def assess(store,body):
    ids=body.get('ids')
    if not isinstance(ids,list) or not 1<=len(ids)<=50 or not all(isinstance(i,str) for i in ids):
        raise ValueError('请一次检查 1 至 50 份候选')
    rows={}
    for cid in ids:
        row=store.candidate_details(cid)
        board=json.loads(row['board'])
        rows[cid]=dict(quality=quality(board),matches=[],status='未检查')
    repo=store.get_settings().get('repo')
    if repo and Path(repo).is_dir():
        with LOCK:
            if not hasattr(store,'catalog'):
                store.catalog=Catalog()
            catalog=store.catalog
            catalog.refresh(store,Path(repo))
            for cid,item in rows.items():
                row=store.candidate_details(cid)
                item.update(matches=catalog.closest(json.loads(row['board']),row['source_name'] or ''),
                            status=f'跳过 {catalog.skipped} 份' if catalog.skipped else '' if catalog.rows else '未检查')
    return rows
