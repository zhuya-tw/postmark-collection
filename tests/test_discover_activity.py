import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
import requests
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from discover_activity import discover_activity, select_candidate, venue_identity
from activity_locations import activity_venue


def candidate(name='測試公園',city='臺中市',identity=1):
    return dict(name=name,lat='24.15',lon='120.66',osm_type='way',osm_id=identity,
                address=dict(city=city,country_code='tw'))


class DiscoveryTest(unittest.TestCase):
    def test_identity_uses_venue_not_recipient_and_rejects_ambiguous_region(self):
        item=dict(region='新竹',venue_note='未知公園（郵件請寄臺中郵局）')
        self.assertIsNone(venue_identity(item,activity_venue(item)))
        item.update(region='臺中')
        self.assertEqual(venue_identity(item,activity_venue(item)),('未知公園','臺中市'))
        self.assertEqual(venue_identity(dict(region='嘉義'),'嘉義縣阿里山鄉祝山觀日平台'),
                         ('嘉義縣阿里山鄉祝山觀日平台','嘉義縣'))

    def test_exact_identity_county_and_coordinates_are_required(self):
        self.assertEqual(select_candidate([candidate()], '測試公園','臺中市')[0],'verified')
        for row in [candidate(city='臺北市'),candidate(name='測試公園停車場'),
                    {**candidate(),'lat':'NaN'}, {**candidate(),'lat':'91'}]:
            self.assertEqual(select_candidate([row],'測試公園','臺中市'),('not_found',None))
        self.assertEqual(select_candidate([candidate(),candidate(identity=2)],'測試公園','臺中市'),('conflict',None))
        row=candidate();row['address'].update(house_number='9',road='公園路')
        self.assertEqual(select_candidate([row],'測試公園','臺中市','測試公園（公園路1號）'),('not_found',None))
        self.assertEqual(select_candidate([row],'測試公園','臺中市','測試公園（其他路9號）'),('not_found',None))

    def test_cache_retries_misses_and_retains_same_venue_on_outage(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            root=Path(folder);(root/'data').mkdir(); today=date(2026,12,10)
            item=dict(id='a',date='2027-02-01',region='臺中',venue_note='測試公園（郵件請寄別處）')
            calls=[]
            def lookup(name,county): calls.append((name,county)); return [candidate()]
            points={}; discover_activity([item],points,activity_venue,root,today,lookup)
            self.assertEqual(len(points),1)
            discover_activity([item],{},activity_venue,root,today,lookup)
            self.assertEqual(len(calls),1)
            def outage(*args): raise requests.Timeout()
            points={}; checks=discover_activity([item],points,activity_venue,root,today+timedelta(days=31),outage)
            self.assertEqual(checks['a'],'source_error');self.assertTrue(points['a']['refresh_failed'])
            changed={**item,'venue_note':'其他公園（郵件請寄別處）'}
            points={};discover_activity([changed],points,activity_venue,root,today,outage)
            self.assertEqual(points,{})

    def test_miss_has_retry_date_and_request_budget_is_persisted(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            root=Path(folder);(root/'data').mkdir(); today=date(2026,12,10)
            items=[dict(id=str(i),date='2027-01-01',region='臺中',venue_note=f'公園{i}') for i in range(6)]
            calls=[]; pauses=[]
            def lookup(*args): calls.append(args);return []
            checks=discover_activity(items,{},activity_venue,root,today,lookup,pauses.append)
            self.assertEqual(len(calls),4);self.assertEqual(pauses,[15.1]*3)
            self.assertEqual(checks['4'],'queued')
            discover_activity(items,{},activity_venue,root,today,lookup,pauses.append)
            self.assertEqual(len(calls),6)
            discover_activity(items,{},activity_venue,root,today+timedelta(days=1),lookup,pauses.append)
            self.assertEqual(len(calls),10)
