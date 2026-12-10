"""Conservative, cached venue lookup. Never query recipients or mailing addresses.

Nominatim scheduled-use policy: single thread, at most four queries/minute,
identifying User-Agent, cached successes and misses, no client autocomplete.
"""
from datetime import date, timedelta
import json
import math
import re
import time
import unicodedata
import requests

ENDPOINT = 'https://nominatim.openstreetmap.org/search'
AGENT = 'PostmarkCollection/1.0 (+https://github.com/zhuya-tw/postmark-collection)'
COUNTIES = ['臺北市','新北市','桃園市','臺中市','臺南市','高雄市','基隆市','新竹市',
            '新竹縣','苗栗縣','彰化縣','南投縣','雲林縣','嘉義市','嘉義縣','屏東縣',
            '宜蘭縣','花蓮縣','臺東縣','澎湖縣','金門縣','連江縣']


def norm(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', value).replace('台','臺'))


def venue_identity(item, venue):
    # Only the already isolated activity venue may identify the destination.
    name = re.split(r'[（(]', venue)[0].strip()
    text = norm(venue)
    explicit = [city for city in COUNTIES if city in text]
    if len(explicit) == 1:
        counties = explicit
    elif explicit:
        return None
    else:
        region = norm(item.get('region',''))
        counties = [city for city in COUNTIES if city.startswith(region)] if region else []
        if region == '三重': counties = ['新北市']
    if not name or len(counties) != 1:
        return None  # e.g. 新竹 / 嘉義 without a county or city remains ambiguous.
    return name, counties[0]


def select_candidate(rows, name, county, venue=''):
    candidates = {}
    for row in rows:
        address = row.get('address', {})
        if address.get('country_code') != 'tw': continue
        cities = {norm(address.get(k,'')) for k in ('city','county','state')}
        if county not in cities: continue
        names = [row.get('name',''), *row.get('namedetails',{}).values()]
        if norm(name) not in {norm(v) for v in names if isinstance(v,str)}: continue
        announced_number = re.search(r'(\d+(?:之\d+)?)號',norm(venue))
        number = norm(str(address.get('house_number','')))
        if announced_number and number and announced_number[1] != number: continue
        road = norm(address.get('road',''))
        if road and re.search(r'[路街]',venue) and road not in norm(venue): continue
        try:
            lat, lon = float(row['lat']), float(row['lon'])
        except (ValueError, TypeError, KeyError): continue
        if not (math.isfinite(lat) and math.isfinite(lon) and 20 <= lat <= 27 and 118 <= lon <= 123): continue
        kind, identity = row.get('osm_type'), row.get('osm_id')
        if kind not in ('node','way','relation') or not str(identity).isdigit(): continue
        candidates[(kind, identity)] = dict(name=name, county=county, lat=lat, lon=lon,
            source_url=f'https://www.openstreetmap.org/{kind}/{identity}',
            precision='場地參考點，非臨局攤位精確位置')
    if len(candidates) == 1: return 'verified', next(iter(candidates.values()))
    return ('conflict' if candidates else 'not_found'), None


def discover_activity(records, locations, venue_of, root, today=None, lookup=None, pause=time.sleep):
    today = today or date.today()
    cache_file = root/'data'/'activity_lookup.json'
    cache = json.loads(cache_file.read_text(encoding='utf8')) if cache_file.exists() else {'entries':{}}
    entries = cache['entries']
    checks, requests_used = {}, 0
    def lookup_default(name, county):
        response = requests.get(ENDPOINT, params=dict(q=county+' '+name, format='jsonv2',
            addressdetails=1,namedetails=1,countrycodes='tw',limit=10),
            headers={'User-Agent':AGENT},timeout=15)
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows,list): raise ValueError('座標服務格式錯誤')
        return rows
    lookup = lookup or lookup_default
    for item in sorted(records, key=lambda i:(i['date'],i['id'])):
        if item['date'] < today.isoformat() or item['id'] in locations: continue
        venue = venue_of(item)
        identity = venue_identity(item,venue)
        if identity is None:
            checks[item['id']] = 'insufficient_identity'
            continue
        name, county = identity
        key = norm(county+'|'+venue)
        old = entries.get(key,{})
        due = old.get('retry_after','') <= today.isoformat()
        entry = old
        if due and requests_used < 4:
            if requests_used: pause(15.1)
            requests_used += 1
            try:
                status, point = select_candidate(lookup(name,county),name,county,venue)
                entry = dict(status=status,checked_at=today.isoformat(),
                    retry_after=(today+timedelta(days=30 if point else 1)).isoformat())
                if point: entry['point'] = dict(point,venue=venue)
            except (requests.RequestException, ValueError, TypeError, KeyError):
                entry = dict(old,status='source_error',retry_after=(today+timedelta(days=1)).isoformat())
            entries[key] = entry
        point = entry.get('point')
        # Stale successes survive an outage only for the identical venue query.
        if point and point.get('venue') == venue:
            locations[item['id']] = dict(point,refresh_failed=entry.get('status')=='source_error')
        checks[item['id']] = entry.get('status','queued')
    temp = cache_file.with_suffix('.tmp')
    temp.write_text(json.dumps(cache,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    temp.replace(cache_file)
    return checks
