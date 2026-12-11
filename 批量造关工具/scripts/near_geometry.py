"""Prefix-filtered Jaccard verification for one registered source family.

For Jaccard >= .95, each set shares at least .95 of its own tokens with the
other set. Their first common token must therefore occur within the first
floor(size / 20) + 1 tokens of BOTH sorted sets. SQLite indexes these prefixes;
only actual prefix matches in the feasible size range need exact comparison.
"""
from functools import lru_cache
import struct

CUTOFF = 95
MATRICES = tuple((a,0,0,b) if not swap else (0,a,b,0)
                 for swap in (False,True) for a in (-1,1) for b in (-1,1))
IDENTITY = (1,0,0,1)

DDL = """
CREATE TABLE IF NOT EXISTS near_shapes(
    geometry TEXT PRIMARY KEY, family TEXT NOT NULL, size INTEGER NOT NULL, tokens BLOB NOT NULL, sketch BLOB);
CREATE TABLE IF NOT EXISTS near_prefix(
    family TEXT NOT NULL, token INTEGER NOT NULL, size INTEGER NOT NULL, geometry TEXT NOT NULL,
    PRIMARY KEY(family,token,size,geometry)) WITHOUT ROWID;
"""

def shape(board):
    towers = {(t['x'],t['y']) for t in board['towers']}
    x = [t['x'] for t in board['tiles']]
    y = [t['y'] for t in board['tiles']]
    axis_x,axis_y = min(x)+max(x),min(y)+max(y)
    return [(2*t['x']-axis_x,2*t['y']-axis_y,t['z'],int((t['x'],t['y']) in towers))
            for t in board['tiles']]

def tokens(points, matrix):
    a,b,c,d = matrix
    # Fixed-width fields are bijective on validated geometry. A reversible
    # multiplicative permutation spreads frequent central anchors over the index.
    values = []
    for x,y,z,k in points:
        xx,yy = a*x+b*y+4096,c*x+d*y+4096
        value = (((xx<<14) + yy)<<12) + (z<<1) + k
        values.append((value * 11400714819323198485) & ((1<<62)-1))
    return sorted(set(values))

def prefix(values):
    return values[:len(values)//20 + 1]

@lru_cache(maxsize=256)
def unpack(blob):
    return frozenset(v[0] for v in struct.iter_unpack('>Q',blob))

def sketch(values):
    # A true match cannot change more bucket counts than changed occupied cells.
    # Unary counters turn that lower bound into one native integer popcount.
    counts = [0]*32
    for value in values:
        counts[value>>57] += 1
    bits = 0
    for count in counts:
        bits = (bits<<8) | ((1<<min(count,8))-1)
    return bits

def register(db, family, geometry, points):
    prior = db.execute('SELECT tokens FROM near_shapes WHERE geometry=?',(geometry,)).fetchone()
    if prior:
        # A manual version can share a shape across source families. Index the
        # orientation actually stored, even when this version is rotated.
        values = sorted(unpack(prior[0]))
    else:
        values = tokens(points,IDENTITY)
        blob = struct.pack(f'>{len(values)}Q',*values)
        db.execute('INSERT INTO near_shapes(geometry,family,size,tokens,sketch) VALUES(?,?,?,?,?)',
                   (geometry,family,len(values),blob,sketch(values).to_bytes(32,'big')))
    db.executemany('INSERT OR IGNORE INTO near_prefix VALUES(?,?,?,?)',
                   ((family,key,len(values),geometry) for key in prefix(values)))

def duplicate(db, family, points):
    variants = set()
    for matrix in (IDENTITY, *(m for m in MATRICES if m != IDENTITY)):
        values = tuple(tokens(points,matrix))
        if values in variants:
            continue
        variants.add(values)
        keys = prefix(values)
        n = len(values)
        low,high = (CUTOFF*n+99)//100,100*n//CUTOFF
        placeholders = ','.join('?'*len(keys))
        rows = db.execute(f"""SELECT size,sketch,geometry FROM near_shapes WHERE geometry IN
            (SELECT geometry FROM near_prefix WHERE family=? AND token IN ({placeholders})
             AND size BETWEEN ? AND ?)""", (family,*keys,low,high))
        current = frozenset(values)
        stamp = sketch(values)
        for size,other_stamp,geometry in rows:
            if other_stamp is not None:
                changed = (stamp ^ int.from_bytes(other_stamp,'big')).bit_count()
                if (100+CUTOFF)*changed > (100-CUTOFF)*(size+n):
                    continue
            blob = db.execute('SELECT tokens FROM near_shapes WHERE geometry=?',(geometry,)).fetchone()[0]
            overlap = len(current & unpack(blob))
            if 100*overlap >= CUTOFF*(n+size-overlap):
                return True
    return False
