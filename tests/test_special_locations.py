import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from special_locations import parse_agencies, refresh_special_offices, verify_special_source, refresh_agencies, parse_agency_csv, AGENCIES, AGENCY_CSV, SourceConflict
from update_catalogs import scenic_relocation


class SpecialLocationsTest(unittest.TestCase):
    def test_agency_csv_and_targeted_html_are_independent_fallbacks(self):
        import csv,io
        data=io.StringIO(); writer=csv.writer(data)
        writer.writerow(['名稱','郵遞區號','營業地址','電話','指定請票郵局'])
        for name in AGENCIES: writer.writerow([name,'890007','測試路1號','123','901支局'])
        with patch('special_locations.get',return_value=data.getvalue()) as fetch:
            result=refresh_agencies({},'2026-12-10')
        self.assertEqual(fetch.call_count,1)
        self.assertEqual(len(result),6)  # five agencies, one additional alias
        self.assertNotIn('901',result['金門民俗村郵政代辦所']['address'])
        def website(url,params=None,**kwargs):
            if url==AGENCY_CSV: raise OSError('CSV temporarily offline')
            city=params['search_text']
            names=[name for name,(prefix,_) in AGENCIES.items() if prefix.startswith(city) and name!='金門大膽島郵政代辦所']
            return '<table>'+''.join('<tr>'+''.join('<td>'+v+'</td>' for v in [name,'890007','測試路1號','123','','','','',''])+'</tr>' for name in names)+'</table>'
        with patch('special_locations.get',side_effect=website):
            fallback=refresh_agencies(result,'2026-12-11')
        self.assertTrue(fallback['金門大膽島郵政代辦所']['refresh_failed'])
        self.assertNotIn('refresh_failed',fallback['金門民俗村郵政代辦所'])
        self.assertEqual(fallback['金門民俗村郵政代辦所']['checked_at'],'2026-12-11')

    def test_official_conflict_is_not_hidden_by_an_older_backup(self):
        source=dict(url='https://www.post.gov.tw/current',terms=['300027新竹市東門街51號6樓新竹郵局營業管理科'],
                    record_pattern=r'300027新竹市東門街51號\d+樓新竹郵局營業管理科')
        saved=dict(source_url=source['url'],verification_terms=source['terms'],primary_source=source,
            verification_sources=[dict(url='https://www.post.gov.tw/old',terms=['6樓'])])
        with patch('special_locations.get',return_value='300027新竹市東門街51號7樓新竹郵局營業管理科') as fetch:
            with self.assertRaises(SourceConflict): verify_special_source(saved)
            self.assertEqual(fetch.call_count,1)

    def test_agency_county_lookup_continues_to_later_pages(self):
        def website(url,params=None,**kwargs):
            if url==AGENCY_CSV: raise OSError('offline')
            city,page=params['search_text'],params['topage']
            names=[name for name,(prefix,_) in AGENCIES.items() if prefix.startswith(city)]
            if city=='高雄市' and page!=3: names=[]
            return '共40筆<table>'+''.join('<tr>'+''.join('<td>'+v+'</td>' for v in [name,'890007','測試路1號','123','','','','',''])+'</tr>' for name in names)+'</table>'
        with patch('special_locations.get',side_effect=website):
            records=refresh_agencies({},'2026-12-10')
        self.assertEqual(len(records),6)
        self.assertTrue(records['高雄南沙群島郵政代辦所']['source_url'].endswith('topage=3'))

    def test_airport_backup_requires_postal_station_evidence_too(self):
        saved=dict(source_url='https://admin.taiwan.net.tw/primary',verification_terms=['unavailable'],
            verification_sources=[dict(url='https://media.taiwan.net.tw/address',terms=['第一航廈','航站南路15號'],
                requires=[dict(url='https://www.post.gov.tw/station',terms=['第一航廈延伸郵務工作站'])])])
        def html(url,**kwargs): return '第一航廈航站南路15號' if 'media.' in url else '首頁'
        with patch('special_locations.get',side_effect=html):
            with self.assertRaises(ValueError): verify_special_source(saved)

    def test_official_backup_requires_same_row_name_and_full_postcode_address(self):
        saved=dict(source_url='https://south.npm.gov.tw/info',verification_terms=['郵局','故宮大道888號'],
            verification_sources=[dict(url='https://www.post.gov.tw/list.pdf',format='pdf',
                terms=['嘉義文化路郵局故宮南院延伸櫃臺','612008嘉義縣太保市故宮大道888號'],window=180)])
        response=SimpleNamespace(content=b'test-pdf',raise_for_status=lambda:None)
        def pages(text): return SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda:text)])
        with patch('special_locations.get',side_effect=OSError('temporary outage')), \
             patch('special_locations.SESSION.get',return_value=response), \
             patch('special_locations.PdfReader',return_value=pages('嘉義文化路郵局故宮 南院延伸櫃臺 612008 嘉義縣太保市故宮大道888號')):
            self.assertEqual(verify_special_source(saved),'https://www.post.gov.tw/list.pdf')
        for text in ['嘉義文化路郵局故宮南院延伸櫃臺 612009嘉義縣太保市故宮大道888號',
                     '嘉義文化路郵局故宮南院延伸櫃臺'+'無關資料'*100+'612008嘉義縣太保市故宮大道888號']:
            with patch('special_locations.get',return_value='<p>首頁</p>'), \
                 patch('special_locations.SESSION.get',return_value=response), \
                 patch('special_locations.PdfReader',return_value=pages(text)):
                with self.assertRaises(ValueError): verify_special_source(saved)

    def test_success_clears_previous_source_failure(self):
        previous={'故宮南部院區郵務櫃檯':dict(name='故宮南部院區郵務櫃檯',address='old',refresh_failed=True)}
        with patch('special_locations.get',side_effect=OSError('offline')), \
             patch('special_locations.verify_special_source',return_value='https://www.post.gov.tw/list.pdf'):
            record=refresh_special_offices(previous)['故宮南部院區郵務櫃檯']
        self.assertNotIn('refresh_failed',record)
        self.assertTrue(record['address'].startswith('612008 '))
        self.assertNotIn('verification_sources',record)

    def test_agency_address_prefix_alias_and_service_note(self):
        def row(name, code, address):
            return '<tr>' + ''.join('<td>' + c + '</td>' for c in [name, code, address, '123', '', '', '', '', '']) + '</tr>'
        html = '<table>' + row('多良火車站郵政代辦所', '963006', '太麻里鄉多良村56號') + row('金門大膽島郵政代辦所', '894021', '烈嶼鄉上崎村大膽1號(依船班交運)') + '</table>'
        result = parse_agencies(html, 'https://www.post.gov.tw/')
        self.assertEqual(result['臺東多良火車站郵政代辦所']['address'], '963006 臺東縣太麻里鄉多良村56號')
        self.assertEqual(result['金門大膽島郵政代辦所']['service_note'], '依船班交運')
        self.assertNotIn('lat', result['金門大膽島郵政代辦所'])

    def test_explicit_effective_relocation_only(self):
        def html(note):
            return '<table><tr><th>附註</th><td>' + note + '</td></tr></table>'
        with patch('update_catalogs.TODAY', date(2026, 11, 16)):
            self.assertEqual(scenic_relocation(html('115年5月18日起，民眾欲蓋用「高美濕地」風景郵戳請至臺中港郵局。'))['office'], '臺中港郵局')
            self.assertIsNone(scenic_relocation(html('116年1月1日起，請至其他郵局。')))
            self.assertIsNone(scenic_relocation(html('景點在臺中公園，附近有臺中郵局。')))

    def test_failure_preserves_verified_address_and_flags_background_recheck(self):
        previous = {'金門民俗村郵政代辦所': {'name': '金門民俗村郵政代辦所', 'address': '890007 金門縣金沙鎮山后民俗村59號', 'checked_at': '2026-11-16'}}
        with patch('special_locations.get', side_effect=OSError('offline')):
            result = refresh_special_offices(previous)
        self.assertEqual(result['金門民俗村郵政代辦所']['address'], previous['金門民俗村郵政代辦所']['address'])
        self.assertTrue(result['金門民俗村郵政代辦所']['refresh_failed'])
        self.assertEqual(result['郵政博物館']['address'], '100056 臺北市中正區重慶南路2段45號')


if __name__ == '__main__':
    unittest.main()
