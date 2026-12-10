import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from discover_mailing import DIRECTORY, discover, centres, explicit_addresses, unique_records, allowed
from update_offices import matched_mailing_address

ROOT_URL = 'https://www.post.gov.tw/post/internet/Q_localpost/default.jsp?ID=1199'
NEWS = 'https://www.post.gov.tw/post/internet/Q_localpost/index.jsp?news_no=90001'
DIRECTORY_HTML = '<a href="'+ROOT_URL+'">新城郵局</a><table>'+''.join(
    f'<tr><td>測試{i}郵局</td><td>電話</td><td>10000{i} 臺北市中正區測試路{i}號3樓</td></tr>'
    for i in range(1, 7))+'</table>'
NEWS_HTML = '<p>臨時郵局索戳請寄達「971001花蓮縣新城鄉新路1號6樓 新城郵局營業管理科」。</p>'


class DiscoveryTest(unittest.TestCase):
    def test_unseen_recipient_is_discovered_from_official_home_and_news(self):
        pages = {DIRECTORY: DIRECTORY_HTML, ROOT_URL: '<a href="'+NEWS+'">臨時郵局索戳說明</a>', NEWS: NEWS_HTML}
        calls = []
        def getter(url, **kwargs):
            calls.append(url)
            return pages[url]
        found, report = discover({}, [dict(recipient='新城郵局營業管理科', region='新城', address='')], {}, getter)
        self.assertEqual(found['新城郵局營業管理科']['address'], '971001 花蓮縣新城鄉新路1號6樓')
        self.assertEqual(found['新城郵局營業管理科']['source_url'], NEWS)
        self.assertIn(NEWS, report['checked_sources'])
        self.assertEqual(len(calls), 3)

    def test_new_address_only_can_use_explicitly_discovered_recipient(self):
        records = unique_records(explicit_addresses(NEWS_HTML, NEWS))
        matched = matched_mailing_address(records, '花蓮縣新城鄉新路1號6樓')
        self.assertEqual(matched['mailing_recipient'], '新城郵局營業管理科')
        self.assertIsNone(matched_mailing_address(records, '花蓮縣新城鄉新路1號7樓'))

    def test_new_centre_is_derived_from_live_directory_not_event_ids(self):
        records = unique_records(centres(DIRECTORY_HTML, DIRECTORY))
        self.assertEqual(records['測試1郵局集郵服務中心']['address'], '100001 臺北市中正區測試路1號3樓')

    def test_official_article_container_and_deadline_are_supported(self):
        html = '<div id="NewsInnerContainer"><div class="article">一、服務公告。<br>二、如欲委託蓋銷郵戳，請於3月16日前寄達「300027新竹市東門街51號6樓 新竹郵局營業管理科」，逾期無法服務。</div></div>'
        records = explicit_addresses(html, NEWS)
        self.assertEqual(records[0]['name'], '新竹郵局營業管理科')
        self.assertEqual(records[0]['address'], '300027 新竹市東門街51號6樓')

    def test_conflicting_department_addresses_are_rejected(self):
        entries = explicit_addresses(NEWS_HTML, NEWS)
        self.assertEqual(unique_records(entries+[dict(entries[0], address='971002 花蓮縣新城鄉新路2號')]), {})

    def test_shared_address_does_not_choose_one_of_two_departments(self):
        entries = explicit_addresses(NEWS_HTML, NEWS)
        second = dict(entries[0], name='新城郵局營業行銷科')
        records = unique_records(entries+[second])
        matched = matched_mailing_address(records, '花蓮縣新城鄉新路1號6樓')
        self.assertNotIn('mailing_recipient', matched)

    def test_venue_footer_and_recruitment_do_not_supply_postmark_recipient(self):
        html = '<p>招募人員請寄達「971001花蓮縣新城鄉新路1號6樓 新城郵局營業管理科」。</p><footer>集郵業務</footer>'
        self.assertEqual(explicit_addresses(html, NEWS), [])

    def test_failed_source_retains_previously_verified_record_with_flag(self):
        old = unique_records(explicit_addresses(NEWS_HTML, NEWS))
        def getter(url, **kwargs):
            if url == DIRECTORY:
                return DIRECTORY_HTML
            raise TimeoutError('source down')
        found, report = discover({}, [dict(recipient='新城郵局營業管理科', region='新城', address='')], old, getter)
        self.assertTrue(found['新城郵局營業管理科']['refresh_failed'])
        self.assertIn(NEWS, report['failed_sources'])

    def test_nonofficial_links_and_request_budget(self):
        self.assertFalse(allowed('https://post.gov.tw.evil.example/'))
        self.assertFalse(allowed('http://www.post.gov.tw/'))
        calls = []
        def getter(url, **kwargs):
            calls.append(url)
            return DIRECTORY_HTML
        _, report = discover({}, [dict(recipient='新城郵局營業管理科', region='新城', address='')], {}, getter, max_pages=1)
        self.assertEqual(calls, [DIRECTORY])
        self.assertEqual(len(report['checked_sources']), 1)


if __name__ == '__main__':
    unittest.main()
