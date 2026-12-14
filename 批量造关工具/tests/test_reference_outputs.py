"""Frozen encoded results from f1489e1, with no user profile or template library."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import batch_store
import board_codec
from crop_plan_fixtures import xkd061


class ReferenceOutputs(unittest.TestCase):
    def test_seed_17_bytes(self):
        expected = {
            'C': '20075377f4aaf72795f0d2310a717a692837da4a6582a35e16fd7e976ea6666c',
            'A': 'fc48a07ee43dc668dac0a5258e8f025efeb5b38244f79f5f22bebcc9c60445b1',
            'B': 'a94d8f83e5e8b624fc8966eccb2aa3e516a6201e7fb26cb3737f882a7fda63f4',
            'D': 'bcf77098e9db68ebc70a339d3e5bbcb4be6ea5e50662ea0b8c8c9bd74dd1810b',
        }
        original = None
        for mode, sha in expected.items():
            source = xkd061() if mode=='D' else original
            board,_,_ = batch_store.produce(mode,source,{},17,'fixture')
            raw = board_codec.encode(board,'fixture',source,crop=mode=='D')
            self.assertEqual(batch_store.digest(raw),sha,mode)
            if mode=='C':
                original = raw
