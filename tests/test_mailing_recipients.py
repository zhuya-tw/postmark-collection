import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from update_offices import normalize, required_office_names, add_mailing_counter_aliases, matched_mailing_address
import update_site


class MailingRecipientTest(unittest.TestCase):
    def test_verified_hsinchu_mailing_address_fills_recipient_and_postcode(self):
        config = json.loads((ROOT / 'data/special_offices.json').read_text(encoding='utf8'))
        entry = config['新竹郵局營業管理科']
        matched = matched_mailing_address({'新竹郵局營業管理科': entry}, '新竹市東門街51號6樓')
        self.assertEqual(matched['mailing_recipient'], '新竹郵局營業管理科')
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch.object(update_site, 'DATA', Path(folder)):
            update_site.atomic_write('stamps', dict(items=[dict(id='new', recipient='', address='新竹市東門街51號6樓')]))
            update_site.atomic_write('offices', dict(source_url='https://www.post.gov.tw/official.csv',
                offices={}, mailing_addresses={'new': matched}))
            update_site.reconcile_addresses()
            item = update_site.read('stamps')['items'][0]
            self.assertEqual(item['recipient'], '新竹郵局營業管理科')
            self.assertEqual(item['address'], '300027 新竹市東區東門街51號6樓')
            self.assertEqual(item['recipient_source_url'], entry['source_url'])
            self.assertEqual(item['address_source_url'], entry['source_url'])

    def test_hsinchu_other_floor_never_uses_sixth_floor_recipient(self):
        config = json.loads((ROOT / 'data/special_offices.json').read_text(encoding='utf8'))
        self.assertIsNone(matched_mailing_address({'新竹郵局營業管理科': config['新竹郵局營業管理科']},
                                                 '新竹市東門街51號7樓'))

    def test_verified_address_mapping_cannot_replace_explicit_recipient(self):
        config = json.loads((ROOT / 'data/special_offices.json').read_text(encoding='utf8'))
        matched = matched_mailing_address({'新竹郵局營業管理科': config['新竹郵局營業管理科']}, '新竹市東門街51號6樓')
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch.object(update_site, 'DATA', Path(folder)):
            update_site.atomic_write('stamps', dict(items=[dict(id='new', recipient='公告另指定單位', address='新竹市東門街51號6樓')]))
            update_site.atomic_write('offices', dict(source_url='https://www.post.gov.tw/official.csv',
                offices={}, mailing_addresses={'new': matched}))
            update_site.reconcile_addresses()
            self.assertEqual(update_site.read('stamps')['items'][0]['recipient'], '公告另指定單位')

    def test_named_counter_resolves_branch_and_keeps_original_recipient(self):
        stamps = [dict(recipient='屏東民生路郵局 集郵檯', address=''),
                  dict(recipient='不存在郵局 集郵檯', address=''),
                  dict(recipient='屏東民生路郵局 營業管理科', address='')]
        offices = {'屏東民生路郵局': dict(name='屏東民生路郵局', address='900006 屏東縣屏東市民生路250號')}
        add_mailing_counter_aliases(offices, stamps)
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch.object(update_site, 'DATA', Path(folder)):
            needed = required_office_names([], [], stamps)
            update_site.atomic_write('offices', dict(source_url='https://www.post.gov.tw/official.csv',
                offices={k: v for k, v in offices.items() if k in needed}))
            update_site.atomic_write('stamps', dict(items=stamps))
            update_site.reconcile_addresses()
            items = update_site.read('stamps')['items']
            self.assertEqual(items[0]['address'], '900006 屏東縣屏東市民生路250號')
            self.assertEqual(items[0]['recipient'], '屏東民生路郵局 集郵檯')
            self.assertFalse(items[1]['address'])
            self.assertFalse(items[2]['address'])

    def test_postcode_requires_exact_announced_address_without_inventing_recipient(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch.object(update_site, 'DATA', Path(folder)):
            update_site.atomic_write('stamps', dict(items=[
                dict(recipient='花蓮國安郵局集郵服務中心', address='花蓮市中山路408號'),
                dict(recipient='花蓮國安郵局集郵服務中心', address='花蓮市中山路999號'),
                dict(recipient='', address='花蓮市中山路408號')]))
            update_site.atomic_write('offices', dict(source_url='https://www.post.gov.tw/official.csv', offices={
                '花蓮國安郵局': dict(name='花蓮國安郵局', address='970013 花蓮縣花蓮市中山路408號')}))
            update_site.reconcile_addresses()
            items = update_site.read('stamps')['items']
            self.assertEqual(items[0]['address'], '970013 花蓮縣花蓮市中山路408號')
            self.assertEqual(items[0]['recipient'], '花蓮國安郵局集郵服務中心')
            self.assertEqual(items[1]['address'], '花蓮市中山路999號')
            self.assertEqual(items[2]['address'], '970013 花蓮縣花蓮市中山路408號')
            self.assertEqual(items[2]['recipient'], '')

    def test_wrong_postcode_and_ambiguous_address_stay_unmodified(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch.object(update_site, 'DATA', Path(folder)):
            update_site.atomic_write('stamps', dict(items=[
                dict(id='wrong', recipient='甲郵局', address='999999花蓮市中山路408號'),
                dict(id='ambiguous', recipient='', address='甲市中山路1號'),
                dict(id='floor', recipient='甲郵局', address='花蓮市中山路408號6樓')]))
            update_site.atomic_write('offices', dict(source_url='https://www.post.gov.tw/official.csv', offices={
                '甲郵局': dict(address='970013 花蓮縣花蓮市中山路408號'),
                '乙郵局': dict(address='100001 甲市中山路1號'),
                '丙郵局': dict(address='100002 甲市中山路1號')}))
            update_site.reconcile_addresses()
            items = update_site.read('stamps')['items']
            self.assertEqual(items[0]['address'], '999999花蓮市中山路408號')
            self.assertEqual(items[0]['mailing_check'], 'postcode-conflict')
            self.assertEqual(items[1]['mailing_check'], 'ambiguous-postcode')
            self.assertEqual(items[2]['address'], '花蓮市中山路408號6樓')

    def test_counter_variant_and_existing_special_unit(self):
        offices = {'甲郵局': dict(address='100001 甲市中山路1號'),
                   '甲郵局集郵檯': dict(address='100002 甲市中山路2號5樓')}
        add_mailing_counter_aliases(offices, [dict(recipient='甲郵局 集郵台'), dict(recipient='甲郵局 集郵檯')])
        self.assertEqual(offices['甲郵局集郵臺']['address'], '100001 甲市中山路1號')
        self.assertEqual(offices['甲郵局集郵檯']['address'], '100002 甲市中山路2號5樓')

    def test_keep_mailing_units_without_using_venue_or_organizer(self):
        stamps = [
            dict(recipient='台南集郵中心'),
            dict(recipient='新興郵局集郵服務中心'),
            dict(recipient='臺中郵局營業管理科'),
            dict(recipient='', venue_note='阿里山郵局', organizer='其他郵局'),
        ]
        result = required_office_names(
            [dict(office='風景戳郵局')],
            [dict(offices=[dict(name='紀念戳郵局')])], stamps)
        for name in ['臺南集郵中心', '新興郵局集郵服務中心', '臺中郵局營業管理科',
                     '風景戳郵局', '紀念戳郵局']:
            self.assertIn(name, result)
        self.assertNotIn('阿里山郵局', result)
        self.assertNotIn('其他郵局', result)

    def test_named_units_fill_new_events_with_unit_source_and_floor(self):
        config = json.loads((ROOT / 'data/special_offices.json').read_text(encoding='utf8'))
        names = ['臺中郵局營業管理科', '台南集郵中心', '新興郵局集郵服務中心']
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch.object(update_site, 'DATA', Path(folder)):
            update_site.atomic_write('stamps', dict(items=[
                dict(id=str(i), recipient=name, address='') for i, name in enumerate(names)]))
            update_site.atomic_write('offices', dict(source_url='https://www.post.gov.tw/general.csv',
                offices={normalize(name): config[normalize(name)] for name in names}))
            update_site.reconcile_addresses()
            items = update_site.read('stamps')['items']
            self.assertEqual(items[0]['address'], '400700 臺中市中區民權路86號7樓')
            self.assertEqual(items[1]['address'], '704401 臺南市北區成功路6號2樓')
            self.assertEqual(items[2]['address'], '800012 高雄市新興區中正三路179號1樓')
            for item in items:
                self.assertEqual(item['address_source_url'], config[normalize(item['recipient'])]['source_url'])
                self.assertEqual(item['address_checked_at'], config[normalize(item['recipient'])]['checked_at'])
                self.assertEqual(item['recipient'], names[int(item['id'])])

    def test_unknown_recipient_stays_unfilled_and_explicit_address_wins(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch.object(update_site, 'DATA', Path(folder)):
            update_site.atomic_write('stamps', dict(items=[
                dict(id='unknown', recipient='', address='', venue_note='新興郵局集郵服務中心'),
                dict(id='explicit', recipient='臺中郵局營業管理科', address='本場公告另列的收件地址')]))
            update_site.atomic_write('offices', dict(source_url='https://www.post.gov.tw/',
                offices={'臺中郵局營業管理科': dict(address='400700 臺中市中區民權路86號7樓')}))
            update_site.reconcile_addresses()
            items = update_site.read('stamps')['items']
            self.assertEqual(items[0]['address'], '')
            self.assertEqual(items[1]['address'], '本場公告另列的收件地址')


if __name__ == '__main__':
    unittest.main()
