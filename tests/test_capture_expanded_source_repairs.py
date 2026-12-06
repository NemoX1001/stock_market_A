from pathlib import Path
import hashlib
import json
from tempfile import TemporaryDirectory
import unittest

import pandas as pd

from capture_expanded_source_repairs import UpstreamEmpty,capture_partitioned
from probe_limit_event_sources import ApiReader,KPL_TAGS,LIMIT_TYPES,REQUIRED_COLUMNS
from verify_expanded_repair_candidates import verify_manifest


class FakeProvider:
    def __init__(self,frames):
        self.frames = frames

    def kpl_list(self,trade_date,tag):
        return self.frames.get(tag,pd.DataFrame(columns=REQUIRED_COLUMNS['kpl_list']))

    def limit_list_d(self,trade_date,limit_type):
        return self.frames.get(limit_type,pd.DataFrame(columns=REQUIRED_COLUMNS['limit_list_d']))


class RepairCaptureTests(unittest.TestCase):
    day = '20260819'

    def row(self,endpoint,part,day=None):
        r = dict.fromkeys(REQUIRED_COLUMNS[endpoint])
        r.update(trade_date=day or self.day,ts_code='000001.SZ')
        r['tag' if endpoint=='kpl_list' else 'limit']=part
        return pd.DataFrame([r])

    def capture(self,endpoint,frames):
        with TemporaryDirectory() as directory:
            return capture_partitioned(FakeProvider(frames),ApiReader(0,1,max_requests=10),
                                       endpoint,self.day,Path(directory))

    def test_five_kpl_partitions_all_recorded(self):
        result = self.capture('kpl_list',{tag:self.row('kpl_list',tag) for tag in KPL_TAGS})
        self.assertEqual(len(result),5)
        self.assertEqual(set(result.tag),set(KPL_TAGS))

    def test_empty_partitions_never_become_complete_day(self):
        for endpoint in ['kpl_list','limit_list_d']:
            with self.assertRaises(UpstreamEmpty):
                self.capture(endpoint,{})

    def test_legitimate_empty_subpartition_is_retained(self):
        result = self.capture('limit_list_d',{'U':self.row('limit_list_d','U')})
        self.assertEqual(len(result),1)
        self.assertEqual(result['limit'].iloc[0],'U')

    def test_wrong_date_and_duplicate_keys_rejected(self):
        with self.assertRaises(RuntimeError):
            self.capture('kpl_list',{KPL_TAGS[0]:self.row('kpl_list',KPL_TAGS[0],'20260820')})
        duplicate = pd.concat([self.row('limit_list_d','U')]*2,ignore_index=True)
        with self.assertRaises(RuntimeError):
            self.capture('limit_list_d',{'U':duplicate})

    def test_partition_at_cap_is_not_accepted_as_full(self):
        frame = pd.concat([self.row('limit_list_d','U')]*2500,ignore_index=True)
        frame['ts_code']=[str(i).zfill(6)+'.SZ' for i in range(2500)]
        with self.assertRaisesRegex(ValueError,'capped'):
            self.capture('limit_list_d',{'U':frame})

    def test_staged_file_change_is_detected(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            p = folder/'data.json'
            p.write_text('[]')
            checks = {'data.json':hashlib.sha256(p.read_bytes()).hexdigest()}
            (folder/'checksums.json').write_text(json.dumps(checks))
            self.assertEqual(verify_manifest(folder),checks)
            p.write_text('[1]')
            with self.assertRaisesRegex(ValueError,'checksum'):
                verify_manifest(folder)

    def test_staged_manifest_cannot_escape_artifact_folder(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)/'inside'
            folder.mkdir()
            (folder/'checksums.json').write_text(json.dumps({'../outside.json':'invalid'}))
            with self.assertRaisesRegex(ValueError,'checksum'):
                verify_manifest(folder)


if __name__=='__main__':
    unittest.main()
