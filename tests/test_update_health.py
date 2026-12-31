import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import update_site as updater


class UpdateHealthTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.root = Path(self.folder.name)
        self.previous_data = updater.DATA
        updater.DATA = self.root
        self.snapshot = dict(items=[dict(id='x', title='test', date='2027-01-01',
                                        official_url='https://www.post.gov.tw/')])
        (self.root / 'stamps.json').write_text(json.dumps(self.snapshot), encoding='utf-8')

    def tearDown(self):
        updater.DATA = self.previous_data
        self.folder.cleanup()

    def test_invalid_result_retries_and_restores_original(self):
        def corrupt(*args, **kwargs):
            (self.root / 'stamps.json').write_text('{"items":[]}', encoding='utf-8')
        with patch.object(updater.subprocess, 'run', side_effect=corrupt), patch.object(updater.time, 'sleep'):
            result = updater.run_source('stamps', ['ignored'])
        self.assertEqual(result['status'], 'retained')
        self.assertEqual(result['attempts'], 2)
        self.assertEqual(updater.read('stamps'), self.snapshot)

    def test_transient_failure_recovers(self):
        import subprocess
        with patch.object(updater.subprocess, 'run', side_effect=[subprocess.TimeoutExpired('test', 1), None]), patch.object(updater.time, 'sleep'):
            result = updater.run_source('stamps', ['ignored'])
        self.assertEqual(result, dict(status='ok', attempts=2))

    def test_office_conflict_reaches_private_health_and_clears_on_recovery(self):
        office = '測試郵局'
        self.snapshot['items'][0]['date'] = '2020-01-01'
        updater.atomic_write('stamps', self.snapshot)
        updater.atomic_write('commemorative', dict(items=[]))
        updater.atomic_write('scenic', dict(items=[dict(id='scenic-1', title='測試風景戳',
            office=office, date='2020-01-01', image_url='https://www.post.gov.tw/image.jpg')]))
        state = {'conflict': True}
        def refresh(*args):
            failed = state['conflict']
            updater.atomic_write('offices',dict(offices={office:dict(address='100001 臺北市測試路1號',refresh_failed=failed)}))
            private = self.root / '.private'
            private.mkdir(exist_ok=True)
            (private/'office-source-checks.json').write_text(json.dumps([dict(name=office,
                status='conflict' if failed else 'verified',
                failures=[dict(url='https://www.post.gov.tw/address',kind='address-conflict',attempt=1)] if failed else [])]), encoding='utf-8')
            return dict(status='ok',attempts=1)
        with patch.multiple(updater,ROOT=self.root,SOURCES=[('offices',[])]), \
             patch.object(updater,'run_source',side_effect=refresh):
            updater.main()
            health=json.loads((self.root/'.private/health.json').read_text(encoding='utf-8'))
            self.assertTrue(health['requires_attention'])
            self.assertEqual(health['issues'][0]['kind'],'office-source-conflict')
            self.assertEqual(health['source_checks'][0]['status'],'conflict')
            self.assertNotIn('source_checks',updater.read('offices'))
            state['conflict']=False
            updater.main()
            health=json.loads((self.root/'.private/health.json').read_text(encoding='utf-8'))
            self.assertFalse(health['requires_attention'])
            self.assertEqual(health['source_checks'][0]['status'],'verified')

    def test_only_named_recipient_gets_official_address(self):
        self.snapshot['items'][0].update(recipient='阿里山郵局', address='')
        self.snapshot['items'].append(dict(id='unknown', recipient='', address='', venue_note='阿里山郵局'))
        updater.atomic_write('stamps', self.snapshot)
        updater.atomic_write('offices', dict(source_url='https://www.post.gov.tw/',
            offices={'阿里山郵局': {'address': '605001 嘉義縣阿里山鄉東阿里山53號'}}))
        updater.reconcile_addresses()
        self.assertTrue(updater.read('stamps')['items'][0]['address'].startswith('605001'))
        self.assertEqual(updater.read('stamps')['items'][1]['address'], '')

    def test_end_before_start_is_rejected(self):
        bad = dict(items=[dict(id='x', title='t', date='2027-01-02',
            end_date='2027-01-01', official_url='https://www.post.gov.tw/')])
        with self.assertRaises(ValueError):
            updater.validate('commemorative', bad)

    def test_mass_removal_is_rejected(self):
        previous = dict(items=[{'id': str(i)} for i in range(100)])
        current = dict(items=[dict(id=str(i), title='t', date='2027-01-01',
            official_url='https://www.post.gov.tw/', unlisted=i>10) for i in range(100)])
        with self.assertRaises(ValueError):
            updater.validate('scenic', current, previous)
