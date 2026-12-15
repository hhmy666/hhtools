import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_batch_service import accept, board, batch_store, board_codec


class ExportVersionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = batch_store.Store(self.root)
        self.addCleanup(lambda: self.store.db.close())
        self.store.create_job({'mode':'C','count':2})
        for ys in [(9,), (8,10)]:
            b = board([(x,y) for x in (7,9) for y in ys])
            b['tiles'].extend(dict(x=8,y=y,z=1,tile_id=-10) for y in ys)
            accept(self.store,b)
        self.old,self.new = [c['id'] for c in self.store.state()['jobs'][0]['candidates']]
        self.query = dict(ids=[self.old,self.new],namingRule='level')
        self.target,self.v2 = map(Path,self.store.export(self.query)['files'])
        self.sidecar = self.target.parent/'manifest/level.manifest.json'
        self.before = self.target.read_bytes(), self.sidecar.read_bytes()

    def preview(self, method='replace', **extra):
        token = self.store.preview_export(self.query)['previewToken']
        req = dict(self.query,previewToken=token,itemId=self.new,method=method,**extra)
        result = self.store.preview_version(req)
        return dict(req,versionToken=result['versionToken']),result

    def test_promote_and_reopen(self):
        raw = self.v2.read_bytes()
        self.store.import_history({'paths':[str(self.target.parent)]})
        req,plan = self.preview()
        self.assertEqual(len(plan['previous']['tiles']),3)
        self.assertEqual(len(plan['current']['tiles']),6)
        result = self.store.export_version(req)
        backup = Path(result['backup'])
        self.assertEqual(((backup/self.target.name).read_bytes(),(backup/self.sidecar.name).read_bytes()),self.before)
        self.assertEqual(self.v2.read_bytes(),raw)
        self.assertEqual(board_codec.decode_id(self.target.read_bytes()),'level')
        self.assertEqual(board_codec.content_digest(raw),board_codec.content_digest(self.target.read_bytes()))
        meta = json.loads(self.sidecar.read_bytes())
        self.assertEqual((meta['candidateId'],meta['sha256']),(self.new,hashlib.sha256(self.target.read_bytes()).hexdigest()))
        with self.assertRaises(ValueError):
            self.store.export_version(req)
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        self.assertEqual(self.store.name_owner('level')[0],self.new)
        retry = dict(ids=[self.new],namingRule='level')
        self.assertEqual(self.store.export(retry)['files'],[str(self.target)])
        with self.store.download(retry)[0] as stream:
            self.assertEqual(stream.read(),self.target.read_bytes())

    def test_stale_and_rollback(self):
        req,_ = self.preview()
        with self.assertRaises(ValueError):
            self.store.export_version(dict(req,versionToken=''))
        with patch.object(self.store,'record_delivery_content',side_effect=ValueError('模拟登记中断')):
            with self.assertRaisesRegex(ValueError,'登记中断'):
                self.store.export_version(req)
        self.assertEqual((self.target.read_bytes(),self.sidecar.read_bytes()),self.before)
        self.assertEqual(self.store.name_owner('level')[0],self.old)
        self.target.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            self.store.export_version(req)
        self.assertEqual(self.target.read_bytes(),b'changed')

    def test_custom_and_conflict(self):
        for name in ['level','../other','','a'*181]:
            with self.assertRaises(ValueError):
                self.preview('custom',customName=name)
        req,plan = self.preview('custom',customName='chosen42')
        path = Path(self.store.export_version(req)['files'][0])
        self.assertEqual(path.name,'chosen42_m.bytes')
        self.assertEqual(board_codec.decode_id(path.read_bytes()),'chosen42')
        self.assertEqual(self.target.read_bytes(),self.before[0])

    def test_removed_local_file(self):
        self.target.unlink()
        req,plan = self.preview()
        self.assertTrue(plan['missing'])
        result = self.store.export_version(req)
        self.assertEqual((Path(result['backup'])/self.target.name).read_bytes(),self.before[0])

    def test_crop_history_retry(self):
        from test_crop_store import source_bytes
        raw = source_bytes('crop',[(x,5,0,-10) for x in (4,8,12)])
        source = self.store.import_one(raw)['id']
        self.store.create_job(dict(mode='D',sourceIds=[source],count=1))
        while reserved := self.store.reserve():
            slot,args = reserved
            self.store.finish(slot,args,batch_store.produce(*args),None)
        self.new = self.store.state()['jobs'][0]['candidates'][0]['id']
        self.query = dict(ids=[self.new],namingRule='level')
        issued = Path(self.store.export(self.query)['files'][0])
        self.store.import_history({'paths':[str(self.target.parent)]})
        req,_ = self.preview()
        self.store.export_version(req)
        self.assertTrue(issued.exists())
        self.store.import_history({'paths':[str(self.target.parent)]})
        self.assertEqual(self.store.export(self.query)['files'],[str(self.target)])
        with self.assertRaisesRegex(ValueError,'历史模板'):
            self.preview('custom',customName='different')

    def test_preview_bound_to_selection_and_manifest(self):
        req,_ = self.preview()
        for change in (dict(itemId='unknown'),dict(method='custom',customName='elsewhere'),
                       dict(ids=[self.new]),dict(output=str(self.root/'other'))):
            with self.assertRaises(ValueError):
                self.store.export_version(dict(req,**change))
        self.sidecar.write_bytes(self.before[1]+b' ')
        with self.assertRaisesRegex(ValueError,'重新预览'):
            self.store.export_version(req)
        self.assertEqual(self.target.read_bytes(),self.before[0])

    def test_auto_and_multiple_directories(self):
        req,_ = self.preview('auto')
        self.assertEqual(self.store.export_version(req)['files'],[str(self.v2)])
        self.store.export(dict(ids=[self.old],namingRule='level',output=str(self.root/'other')))
        with self.assertRaisesRegex(ValueError,'其他目录'):
            self.preview()
        self.assertEqual(self.target.read_bytes(),self.before[0])
