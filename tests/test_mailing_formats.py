import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from mailing import recipient_from_notes, mailing_issues, postal_parts
from update_stamps import merge_record


class MailingFormatsTest(unittest.TestCase):
    def test_format_matrix(self):
        cases = [
            ('屏東民生路郵局 集郵檯', '屏東民生路郵局 集郵檯', ''),
            ('花蓮國安郵局集郵服務中心(花蓮市中山路408號)', '花蓮國安郵局集郵服務中心', '花蓮市中山路408號'),
            ('花蓮國安郵局集郵服務中心（花蓮市中山路４０８號）', '花蓮國安郵局集郵服務中心', '花蓮市中山路408號'),
            ('330005桃園市桃園區成功路一段51號桃園郵局集郵服務中心', '桃園郵局集郵服務中心', '330005桃園市桃園區成功路一段51號'),
            ('330005桃園市桃園區成功路一段51號(桃園郵局集郵服務中心)', '桃園郵局集郵服務中心', '330005桃園市桃園區成功路一段51號'),
            ('桃園郵局集郵服務中心 330005桃園市桃園區成功路一段51號', '桃園郵局集郵服務中心', '330005桃園市桃園區成功路一段51號'),
            ('三重郵局營業管理科 地址:新北市三重區新北大道1段17號5樓', '三重郵局營業管理科', '新北市三重區新北大道1段17號5樓'),
            ('地址:新北市三重區新北大道1段17號5樓 收件人:三重郵局營業管理科', '三重郵局營業管理科', '新北市三重區新北大道1段17號5樓'),
            ('新北市三重區新北大道1段17號5樓 三重郵局營業管理科', '三重郵局營業管理科', '新北市三重區新北大道1段17號5樓'),
            ('新竹市東門街51號6樓', '', '新竹市東門街51號6樓'),
            ('集郵中心', '集郵中心', ''),
        ]
        for instruction, recipient, address in cases:
            with self.subTest(instruction=instruction):
                note = f'活動地點(場館(二樓))（郵件請寄：{instruction}）(主辦局:其他郵局)(局贈封:小封)(10時至12時)'
                self.assertEqual(recipient_from_notes(note)[:2], (recipient, address))

    def test_missing_outer_bracket_stops_at_next_label(self):
        result = recipient_from_notes('郵件請寄:花蓮國安郵局(花蓮市中山路408號)(主辦局:花蓮郵局)')
        self.assertEqual(result[:2], ('花蓮國安郵局', '花蓮市中山路408號'))

    def test_venue_and_organizer_do_not_become_mailing_info(self):
        self.assertEqual(recipient_from_notes('場館地址:臺北市某路1號(主辦局:臺北郵局)')[:2], ('', ''))

    def test_multiple_instructions_never_choose_one(self):
        result = recipient_from_notes('(郵件請寄甲郵局)(郵件請寄乙郵局)')
        self.assertEqual(result[:2], ('', ''))
        self.assertIn('多個', result[2])

    def test_changed_address_only_does_not_inherit_old_recipient(self):
        fresh = dict(id='post-1', date='2027-01-01', title='活動', region='臺北', recipient='',
                     address='臺北市新路2號', address_status='僅列收件地址，局名待確認', image_url='',
                     official_url='https://www.post.gov.tw/?temp_sn=1', venue_note='(郵件請寄臺北市新路2號)')
        previous = dict(fresh, recipient='原郵局', address='臺北市舊路1號')
        result = merge_record(fresh, previous, {})
        self.assertEqual(result['recipient'], '')
        self.assertEqual(result['address'], '臺北市新路2號')

    def test_old_manual_override_cannot_replace_new_announced_address(self):
        fresh = dict(id='post-1', recipient='甲郵局', address='臺北市新路2號', image_url='',
                     official_url='https://www.post.gov.tw/?temp_sn=1', venue_note='(郵件請寄甲郵局 地址:臺北市新路2號)')
        result = merge_record(fresh, None, {'post-1': dict(recipient='甲郵局', address='臺北市舊路1號')})
        self.assertEqual(result['address'], '臺北市新路2號')

    def test_verified_correction_requires_exact_recipient_and_original_address(self):
        fresh = dict(id='post-1', recipient='甲郵局', address='臺北市舊路1號',
                     image_url='', official_url='https://www.post.gov.tw/?temp_sn=1',
                     venue_note='(郵件請寄甲郵局 地址:臺北市舊路1號)')
        overrides = {'post-1': dict(recipient='甲郵局', address='100003 臺北市正路1號',
                                    corrects_announced_address='臺北市舊路1號')}
        result = merge_record(fresh, None, overrides)
        self.assertEqual(result['address'], '100003 臺北市正路1號')
        self.assertEqual(result['announced_address'], '臺北市舊路1號')
        moved = dict(fresh, address='臺北市新路2號')
        self.assertEqual(merge_record(moved, None, overrides)['address'], moved['address'])

    def test_unsupported_format_is_reported(self):
        recipient, address, status = recipient_from_notes('(郵件請寄甲郵局(請先聯繫)乙郵局(某市某路1號))')
        self.assertEqual((recipient, address), ('', ''))
        self.assertIn('mailing-format-unrecognized', mailing_issues(dict(address_status=status)))

    def test_attached_fullwidth_postcode(self):
        self.assertEqual(postal_parts('９７００１３花蓮縣花蓮市中山路４０８號'), ('970013', '花蓮縣花蓮市中山路408號'))

    def test_unrecognized_instruction_does_not_inherit_old_fields(self):
        fresh = dict(id='post-1', recipient='', address='', address_status='收件指示格式無法解析，待核對',
                     image_url='', official_url='https://www.post.gov.tw/?temp_sn=1',
                     venue_note='(郵件請寄甲郵局(請先聯繫)乙郵局(某市某路1號))')
        previous = dict(fresh, recipient='原郵局', address='某市舊路1號')
        result = merge_record(fresh, previous, {'post-1': dict(recipient='原郵局', address='某市舊路1號')})
        self.assertEqual((result['recipient'], result['address']), ('', ''))

    def test_diagnostic_reaches_owner_audit(self):
        import tempfile
        from unittest.mock import patch
        import update_site as site
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder, \
             patch.object(site, 'DATA', Path(folder)), patch.object(site, 'ROOT', Path(folder)):
            site.atomic_write('stamps', dict(items=[dict(id='x', title='活動', date='2999-01-01',
                recipient='', address='', image_url='', address_status='公告列多個收件指示，待核對')]))
            for name in ('commemorative', 'scenic'):
                site.atomic_write(name, dict(items=[]))
            site.atomic_write('offices', dict(offices={}))
            kinds = {issue['kind'] for issue in site.audit()}
            self.assertIn('mailing-format-unrecognized', kinds)
            self.assertTrue(kinds & site.CRITICAL_MAILING_ISSUES)


if __name__ == '__main__':
    unittest.main()
