import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import update_site as site


class AlertClassificationTest(unittest.TestCase):
    def health(self, **fields):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root = Path(folder)
            with patch.multiple(site, DATA=root, ROOT=root, SOURCES=[]):
                item = dict(id='post-1', title='測試活動', date='2999-01-01',
                            official_url='https://www.post.gov.tw/?temp_sn=1',
                            image_url='https://www.post.gov.tw/image.jpg',
                            recipient='甲郵局', address='100001 臺北市測試路1號')
                item.update(fields)
                site.atomic_write('stamps', dict(items=[item]))
                site.atomic_write('offices', dict(offices={}))
                for name in ('commemorative', 'scenic'):
                    site.atomic_write(name, dict(items=[]))
                site.main()
                return json.loads((root / '.private/health.json').read_text(encoding='utf8'))

    def test_both_recipient_and_address_missing_raise_email_failure_flag(self):
        health = self.health(recipient='', address='')
        self.assertTrue(health['requires_attention'])
        self.assertIn('missing-mailing-information', {issue['kind'] for issue in health['issues']})

    def test_missing_postcode_raises_email_failure_flag(self):
        health = self.health(address='臺北市測試路1號')
        self.assertTrue(health['requires_attention'])
        self.assertIn('missing-postcode', {issue['kind'] for issue in health['issues']})

    def test_missing_activity_location_also_requires_attention(self):
        health = self.health()
        self.assertTrue(health['requires_attention'])
        self.assertIn('missing-activity-location', {issue['kind'] for issue in health['issues']})

    def test_expired_missing_mailing_info_does_not_send_daily_alert(self):
        health = self.health(date='2020-01-01', recipient='', address='')
        self.assertFalse(health['requires_attention'])


if __name__ == '__main__':
    unittest.main()
