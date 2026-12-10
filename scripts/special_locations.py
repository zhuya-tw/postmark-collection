"""Resolve agencies and non-branch counters from additional official sources."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
import csv
import json
import re
from urllib.parse import quote
from zoneinfo import ZoneInfo
from pypdf import PdfReader
from update_stamps import get, BeautifulSoup, ROOT, SESSION

AGENCY_URL = 'https://www.post.gov.tw/post/internet/I_location/index.jsp'
AGENCY_CSV = 'https://www.post.gov.tw/post/internet/Templates/getOpenDataFile.jsp?vkey=07951161-84E5-44FA-8702-4612C9DEEE06'
AGENCIES = {
    '金門大膽島郵政代辦所': ('金門縣', ['金門大膽島郵政代辦所']),
    '金門民俗村郵政代辦所': ('金門縣', ['金門民俗村郵政代辦所']),
    '多良火車站郵政代辦所': ('臺東縣', ['臺東多良火車站郵政代辦所', '多良火車站郵政代辦所']),
    '高雄南沙群島郵政代辦所': ('高雄市旗津區', ['高雄南沙群島郵政代辦所']),
    '高雄東沙群島郵政代辦所': ('高雄市旗津區', ['高雄東沙群島郵政代辦所']),
}

def normalize(value):
    return re.sub(r'\s+', '', value).replace('台', '臺')

def agency_record(name, code, address, phone, source_url):
    if not re.fullmatch(r'\d{6}', code) or not address:
        raise ValueError('代辦所地址格式異常')
    prefix, aliases = AGENCIES[name]
    street, _, note = address.partition('(')
    if not street.startswith(prefix):
        street = prefix + street
    record = dict(name=name, address=code + ' ' + street, phone=phone, source_url=source_url)
    extension = re.fullmatch(r'(\(0\d{1,2}\)\d{3,4}-\d{4})-(\d+)', phone)
    if extension:
        record.update(phone=extension[1], phone_extension=extension[2])
    if note:
        record['service_note'] = note.rstrip(')')
    if name.startswith('高雄'):
        record['service_note'] = '官方列示為島上指揮部地址。郵件交運及索戳受理方式請先電洽代辦所，請勿直接套用一般郵局寄法。'
    return {normalize(alias):dict(record) for alias in aliases}


def parse_agencies(html, source_url):
    records = {}
    for row in BeautifulSoup(html, 'html.parser').select('tr'):
        cells = row.find_all('td', recursive=False)
        if len(cells) != 9:
            continue
        name, code, address, phone = [c.get_text(' ', strip=True) for c in cells[:4]]
        if name not in AGENCIES:
            continue
        for alias, record in agency_record(name,code,address,phone,source_url).items():
            if alias in records and records[alias]['address'] != record['address']:
                raise SourceConflict('同一代辦所出現多個地址')
            records[alias] = record
    return records


class SourceConflict(ValueError):
    pass


def parse_agency_csv(text):
    rows = list(csv.DictReader(text.lstrip('\ufeff').splitlines()))
    if not rows or not {'名稱','郵遞區號','營業地址','電話'}.issubset(rows[0]):
        raise ValueError('代辦所CSV欄位變更')
    records = {}
    for row in rows:
        name = row['名稱'].strip()
        if name not in AGENCIES: continue
        for alias, record in agency_record(name,row['郵遞區號'].strip(),row['營業地址'].strip(),row['電話'].strip(),AGENCY_CSV).items():
            if alias in records and records[alias]['address'] != record['address']:
                raise SourceConflict('官方CSV同一代辦所出現多個地址')
            records[alias] = record
    return records


def refresh_agencies(previous, checked):
    result, conflicts = {}, set()
    try:
        result = parse_agency_csv(get(AGENCY_CSV,timeout=15))
    except SourceConflict:
        conflicts = set(AGENCIES)
    except Exception:
        pass
    counties = {re.match(r'^.+?[縣市]',prefix)[0] for name,(prefix,aliases) in AGENCIES.items()
                if name not in conflicts and not all(normalize(alias) in result for alias in aliases)}
    for county in sorted(counties):
        wanted = {normalize(alias) for name,(prefix,aliases) in AGENCIES.items()
                  if prefix.startswith(county) and name not in conflicts for alias in aliases}
        pages = 1
        for number in range(1,9):
            if number > pages or wanted.issubset(result): break
            try:
                params = {'ID':'1906','PreRowDatas':10,'search_text':county,'topage':number}
                html = get(AGENCY_URL,params,timeout=15)
                count = re.search(r'共\s*(\d+)\s*筆',BeautifulSoup(html,'html.parser').get_text(' ',strip=True))
                if count and 0 <= int(count[1]) <= 800: pages = (int(count[1])+9)//10
                records = parse_agencies(html,AGENCY_URL+'?ID=1906&search_text='+quote(county)+'&topage='+str(number))
                result.update({key:value for key,value in records.items() if key in wanted and key not in result})
            except Exception:
                continue
    for name, (_,aliases) in AGENCIES.items():
        keys = [normalize(alias) for alias in aliases]
        for key in keys:
            if key in result and name not in conflicts:
                result[key]['checked_at'] = checked
            elif key in previous:
                result[key] = {**previous[key],'refresh_failed':True}
    return result

def verify_special_source(saved):
    sources = [saved.get('primary_source') or dict(url=saved['source_url'], terms=saved['verification_terms']),
               *saved.get('verification_sources', [])]
    for source in sources:
        try:
            if source.get('format') == 'pdf':
                response = SESSION.get(source['url'], timeout=15)
                response.raise_for_status()
                if len(response.content) > 10_000_000:
                    raise ValueError('官方名錄過大')
                text = normalize('\n'.join(page.extract_text() or ''
                    for page in PdfReader(BytesIO(response.content)).pages))
            else:
                text = normalize(BeautifulSoup(get(source['url'], timeout=15), 'html.parser').get_text(' ', strip=True))
            terms = [normalize(term) for term in source['terms']]
            if source.get('record_pattern'):
                blocks = re.findall(source['record_pattern'],text)
                if blocks and not any(all(term in block for term in terms) for block in blocks):
                    raise SourceConflict('官方指定收件紀錄與已核對地址不一致')
            if not terms or not all(term and term in text for term in terms):
                continue
            if source.get('window') and not any(all(term in text[pos:pos+source['window']] for term in terms)
                    for pos in (m.start() for m in re.finditer(re.escape(terms[0]), text))):
                continue
            for required in source.get('requires',[]):
                verify_special_source(dict(source_url=required['url'],verification_terms=required['terms'],
                    verification_sources=[], primary_source=required))
            return source['url']
        except SourceConflict:
            raise
        except Exception:
            continue
    raise ValueError('特殊設置地址的官方來源均未通過核對')


def refresh_special_offices(previous):
    result = {}
    checked = datetime.now(ZoneInfo('Asia/Taipei')).date().isoformat()
    config = json.loads((ROOT / 'data' / 'special_offices.json').read_text(encoding='utf8'))
    result.update(refresh_agencies(previous,checked))
    def refresh_config(pair):
        name, saved = pair
        record = {key: value for key, value in saved.items() if key not in ('verification_terms','verification_sources','primary_source')}
        try:
            record['source_url'] = verify_special_source(saved)
            record['checked_at'] = checked
        except Exception:
            record = {**previous.get(normalize(name), record), 'refresh_failed': True}
        return normalize(name),record
    with ThreadPoolExecutor(max_workers=3) as pool:
        result.update(pool.map(refresh_config,config.items()))
    return result
