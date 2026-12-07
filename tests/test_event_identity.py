import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import update_stamps as sync
import update_site


def event(ident, region, recipient=''):
    return dict(id=ident, date='2026-12-01', region=region,
        title='新年郵票(115年版)發行首日', recipient=recipient,
        address='', address_status='待確認', image_url='',
        official_url='https://www.post.gov.tw/post/internet/Philately/sz_stampmark_dtl.jsp?ID=507&temp_sn='+ident.removeprefix('post-'),
        venue_note='官方會場說明')


def lookup(item, saved):
    return sync.previous_record(item, {x['id']: x for x in saved},
                                {sync.stamp_key(x): x for x in saved})


class EventIdentityTest(unittest.TestCase):
    def test_mixed_recipient_and_address_cannot_publish(self):
        item = dict(event('post-13368', '花蓮'), address='花蓮國安郵局集郵服務中心(花蓮市中山路408號')
        with self.assertRaisesRegex(ValueError, '未拆分'):
            update_site.validate('stamps', dict(items=[item]))

    def test_source_coverage_checks_identity_not_only_count(self):
        first = event('post-13357', '桃園')
        unrelated = event('post-13360', '臺北')
        with self.assertRaisesRegex(ValueError, '合併後遺漏'):
            update_site.validate('stamps', dict(items=[first, unrelated], source_ids=['post-13357', 'post-13362']))

    def test_legacy_alias_cannot_duplicate_official_event(self):
        first = event('post-13357', '桃園')
        legacy = dict(first, id='legacy-link')
        with self.assertRaisesRegex(ValueError, '多個編號'):
            update_site.validate('stamps', dict(items=[first, legacy]))

    def test_history_cannot_disappear(self):
        first = event('post-13357', '桃園')
        with self.assertRaisesRegex(ValueError, '歷史紀錄'):
            update_site.validate('stamps', dict(items=[first]), dict(items=[event('post-13000', '臺南')]))

    def test_source_coverage_accepts_preserved_legacy_link(self):
        first = dict(event('post-13357', '桃園'), id='legacy-link')
        update_site.validate('stamps', dict(items=[first], source_ids=['post-13357']))

    def test_same_name_same_day_different_regions_do_not_merge(self):
        taoyuan = event('post-13357', '桃園', '桃園郵局集郵服務中心')
        taoyuan.update(address='桃園地址', image_url='images/taoyuan.jpg')
        tainan = event('post-13362', '臺南', '集郵中心')
        self.assertIsNone(lookup(tainan, [taoyuan]))
        result = sync.merge_record(tainan, lookup(tainan, [taoyuan]), {'post-13357': taoyuan})
        self.assertEqual(result['id'], 'post-13362')
        self.assertNotEqual(result['recipient'], taoyuan['recipient'])
        self.assertNotEqual(result['image_url'], taoyuan['image_url'])

    def test_different_official_ids_do_not_merge_even_with_same_region(self):
        one = event('post-100', '臺南')
        two = event('post-101', '臺南')
        self.assertIsNone(lookup(two, [one]))

    def test_previous_corrupted_id_and_url_are_not_reused(self):
        bad = event('post-13362', '臺南', '桃園郵局集郵服務中心')
        bad.update(id='post-13357', address='桃園地址', image_url='images/wrong.jpg')
        for item in [event('post-13357', '桃園'), event('post-13362', '臺南')]:
            self.assertIsNone(lookup(item, [bad]))

    def test_valid_legacy_link_survives_only_for_same_official_event(self):
        old = event('post-13355', '花蓮')
        old['id'] = '2026-11-14-5'
        new = event('post-13355', '花蓮')
        result = sync.merge_record(new, lookup(new, [old]), {})
        self.assertEqual(result['id'], old['id'])

    def test_changed_recipient_does_not_inherit_old_address(self):
        old = event('post-13357', '桃園', '原收件單位')
        old['address'] = '原單位地址'
        new = event('post-13357', '桃園', '新收件單位')
        result = sync.merge_record(new, lookup(new, [old]), {})
        self.assertEqual(result['recipient'], '新收件單位')
        self.assertEqual(result['address'], '')

    def test_validator_rejects_numeric_id_pointing_to_another_official_event(self):
        bad = event('post-13362', '臺南')
        bad['id'] = 'post-13357'
        with self.assertRaises(ValueError):
            update_site.validate('stamps', dict(items=[bad]))

    def test_full_sync_restores_both_events_and_their_own_images(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root = Path(folder)
            output, verified = root/'stamps.json', root/'verified.json'
            bad = event('post-13362', '臺南', '桃園郵局集郵服務中心')
            bad.update(id='post-13357', address='桃園錯誤地址', image_url='images/wrong.jpg')
            history = event('post-13000', '臺北')
            history['date'] = '2020-01-01'
            output.write_text(json.dumps(dict(items=[bad, history])), encoding='utf8')
            verified.write_text(json.dumps({
                'post-13357': dict(recipient='桃園郵局集郵服務中心', address='330005 桃園地址'),
                'post-13362': dict(recipient='臺南集郵中心', address='704401 臺南地址')
            }), encoding='utf8')
            fresh = [event('post-13357', '桃園', '桃園郵局集郵服務中心'),
                     event('post-13362', '臺南', '集郵中心')]
            seen_images = {}
            def detail(url):
                name = 'tainan' if '13362' in url else 'taoyuan'
                return '<img src="/post/FileCenter/post_ww2/stampmark/picture/'+name+'.jpg">'
            def cache(item):
                seen_images[item['id']] = item['image_url']
                return 'images/'+item['id']+'.jpg'
            with patch.multiple(sync, ROOT=root, OUT=output, VERIFIED=verified), \
                 patch.object(sync, 'date_ranges', return_value=[(date(2026,12,1),date(2026,12,1))]), \
                 patch.object(sync, 'request_window', return_value=fresh), \
                 patch.object(sync, 'get', side_effect=detail), \
                 patch.object(sync, 'image_cache', side_effect=cache):
                sync.main()
            records = {i['id']:i for i in json.loads(output.read_text(encoding='utf8'))['items']}
            self.assertEqual(set(records), {'post-13000', 'post-13357', 'post-13362'})
            self.assertEqual(records['post-13357']['region'], '桃園')
            self.assertEqual(records['post-13362']['region'], '臺南')
            self.assertEqual(records['post-13362']['recipient'], '臺南集郵中心')
            self.assertIn('/tainan.jpg', seen_images['post-13362'])
            self.assertIn('/taoyuan.jpg', seen_images['post-13357'])


if __name__ == '__main__':
    unittest.main()
