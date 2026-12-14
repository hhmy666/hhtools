import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from board_codec import content_digest, decode, encode, integer, message
from codec.wire import parse_fields

class CodecTests(unittest.TestCase):
    def test_source_tower_extension_survives_relayout_and_delivery(self):
        import tempfile
        import batch_store
        import engine

        original=engine.generate('C',None,dict(a=36,b=0,towerCount=3,towerTiles=8,symmetry='x'),0)
        marked=next(t for t in original['towers'] if t['x']==8)
        extension=message(17,b'opaque tower data')
        head=integer(1,marked['x'])+integer(2,marked['y'])+integer(3,marked['direction'])
        raw=encode(original,'original').replace(message(7,head),message(7,head+extension))
        source=decode(raw)
        protected=[t for t in source['towers'] if t.get('protected')]
        self.assertEqual(len(protected),1)
        wide={'a':{'mode':'random','min':0,'max':600}}
        with tempfile.TemporaryDirectory() as temp:
            store=batch_store.Store(Path(temp))
            try:
                sid=store.import_one(raw)['id']
                for params in (dict(towerCount=0),dict(towerTiles=0,rules=wide),dict(towerCount=0,rules=wide),
                               dict(towerRatio=0,rules=wide),dict(towerRatioMax=.01,rules=wide),
                               dict(towerRegions=['bottom'],rules=wide)):
                    request=dict(mode='B',sourceIds=[sid],count=1,params=params)
                    self.assertIn('扩展字段',' '.join(store.preflight(request)['rows'][0]['errors']))
                    with self.assertRaisesRegex(ValueError,'扩展字段'):
                        store.create_job(request)
                self.assertIsNone(store.reserve())
                for regional in ({},{'towerRegions':[]},{'towerRegions':['top'],'towerDirection':2}):
                    params=dict(towerCount=1,towerTiles=4,symmetry='x',**regional)
                    with self.subTest(params=params):
                        built,_,scores=batch_store.produce('B',raw,params,12,'result')
                        self.assertEqual(built['towers'],protected)
                        output,_=batch_store.verified_bytes('B',built,'result',source,raw,scores,params)
                        self.assertEqual([f.value for f in parse_fields(output) if f.number==7],[head+extension])
                more,_,_=batch_store.produce('B',raw,dict(towerCount=3,towerTiles=8,symmetry='x'),12,'more')
                self.assertIn(protected[0],more['towers'])
                self.assertNotEqual({(t['x'],t['y']) for t in more['towers']},{(t['x'],t['y']) for t in source['towers']})
                broken=dict(built,towers=[dict(protected[0],direction=(marked['direction']+1)%4)])
                with self.assertRaisesRegex(ValueError,'特殊属性|扩展字段'):
                    batch_store.verified_bytes('B',broken,'result',source,raw,manual=True)
                store.create_job(dict(mode='B',sourceIds=[sid],count=1,params=params,seed='guarded tower'))
                slot,args=store.reserve()
                store.finish(slot,args,batch_store.produce(*args),None)
                cid=store.state()['jobs'][0]['candidates'][0]['id']
                model=Path(store.export({'ids':[cid]})['files'][0]).read_bytes()
                self.assertEqual([f.value for f in parse_fields(model) if f.number==7],[head+extension])
            finally:
                store.db.close()

    def test_generated_and_edited_outputs_load_in_level_editor(self):
        import json
        import subprocess
        import batch_store
        import engine

        import os
        from codec.wire import int32

        editor=os.environ.get('LEVEL_EDITOR_BACKEND')
        fixture=Path(os.environ.get('BATCH_TEST_FIXTURES') or Path(__file__).with_name('fixtures'))/'hr0029_m.bytes'
        if not fixture.is_file():
            self.skipTest('本机未提供可选模板样本')
        source=fixture.read_bytes()
        for mode,params in [('A',{}),('B',{}),('C',dict(normalStyle='ring',baseArea=24,a=24,b=0,
                                                         layers=4,towerCount=0,towerTiles=0,symmetry='center'))]:
            with self.subTest(mode=mode):
                name='Editor'+mode
                raw=source if mode!='C' else None
                original=decode(raw) if raw else None
                board,_,scores=batch_store.produce(mode,raw,params,1,name)
                if mode=='C':
                    for tile in board['tiles'][:3]:
                        tile['tile_id']=engine.B
                data,_=batch_store.verified_bytes(mode,board,name,original,raw,scores,params,manual=mode=='C')
                # Read the editor's wire contract independently of board_codec.decode.
                fields=parse_fields(data)
                self.assertEqual([f.value for f in fields if f.number==2],[name.encode()])
                for tag,group,keys in [(6,'tiles',('x','y','z','tile_id')),(7,'towers',('x','y','direction'))]:
                    rows=[parse_fields(f.value) for f in fields if f.number==tag]
                    actual=[tuple(int32(row,n,required=n in (1,2,4),default=0)
                                  for n in range(1,len(keys)+1)) for row in rows]
                    self.assertCountEqual(actual,[tuple(t[k] for k in keys) for t in board[group]])
                if not editor:
                    continue
                # The editor owns a different module named codec. Use its normal
                # import path in a fresh interpreter, as its launcher does.
                run=subprocess.run([sys.executable,'-B','-c',
                    'import json,sys,store;print(json.dumps(store.decode(sys.stdin.buffer.read())))'],
                    cwd=editor,input=data,capture_output=True,check=True)
                loaded=json.loads(run.stdout)
                self.assertEqual(loaded['template_id'],name)
                self.assertTrue(batch_store.same_pieces(board,loaded))

    def test_exact_content_includes_extensions_absolute_position_type_and_tower_direction(self):
        tile = integer(1,8)+integer(2,7)+integer(3,0)+integer(4,-10)
        tower = integer(1,8)+integer(2,7)+integer(3,1)
        def raw(name=b'old', extra=b'A', tower_attr=b'X', direction=2, x=10, marker=-11, top=b'T',reverse=False):
            tile_rows = [message(6,tile+message(17,extra)),
                         message(6,integer(1,x)+integer(2,9)+integer(4,marker))]
            tower_rows = [message(7,tower+message(13,tower_attr)),
                          message(7,integer(1,x)+integer(2,9)+integer(3,direction))]
            if reverse:
                tile_rows.reverse()
                tower_rows.reverse()
            return message(2,name)+b''.join(tile_rows+tower_rows)+message(9,top)
        original = content_digest(raw())
        self.assertEqual(original,content_digest(raw(name=b'new',reverse=True)))
        for diff in [dict(extra=b'B'),dict(tower_attr=b'Y'),dict(direction=3),
                     dict(x=11),dict(marker=-10),dict(top=b'Z')]:
            with self.subTest(diff=diff):
                self.assertNotEqual(original,content_digest(raw(**diff)))

    def test_roundtrip_preserves_extension_fields(self):
        special = integer(1,8)+integer(2,7)+integer(3,0)+integer(4,-10)+message(17,b'opaque')
        raw = message(2,b'old')+integer(4,17)+integer(5,19)+message(6,special)+message(19,b'extra')
        board = decode(raw)
        self.assertTrue(board['tiles'][0]['protected'])
        renamed = encode(board,'new',raw)
        self.assertEqual(decode(renamed)['template_id'],'new')
        fields = parse_fields(renamed)
        self.assertIn(b'extra',[f.value for f in fields if f.number==19])
        self.assertIn(b'opaque',[s.value for f in fields if f.number==6 for s in parse_fields(f.value) if s.number==17])
        board['tiles'].clear()
        with self.assertRaises(ValueError):
            encode(board,'new',raw)

    def test_scratch_template_has_supported_dimensions_and_types(self):
        board={'tiles':[{'x':x,'y':9,'z':0,'tile_id':-10} for x in [6,8,10]], 'towers':[]}
        result=decode(encode(board,'scratch'))
        self.assertEqual((result['width'],result['height']),(17,19))
        self.assertEqual([t['tile_id'] for t in result['tiles']],[-10]*3)
