"""Resolve agencies and non-branch counters from additional official sources."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
import csv
import json
import re
import time
from urllib.parse import quote
from zoneinfo import ZoneInfo
from pypdf import PdfReader
from requests.exceptions import ChunkedEncodingError, ConnectionError, HTTPError, SSLError, Timeout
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

def fetch_source(source, failures, deadline):
    for attempt in range(1, 4):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            failures.append(dict(url=source['url'], kind='retry-budget-exhausted', attempt=attempt))
            raise Timeout('Source verification time budget exhausted')
        try:
            if source.get('format') == 'pdf':
                response = SESSION.get(source['url'], timeout=min(15, remaining))
                response.raise_for_status()
                return response
            return get(source['url'], timeout=min(15, remaining))
        except (Timeout, ConnectionError, ChunkedEncodingError, HTTPError) as error:
            status = error.response.status_code if error.response is not None else None
            kind = ('http-error' if status is not None else
                    'tls-error' if isinstance(error, SSLError) else
                    'timeout' if isinstance(error, Timeout) else 'connection-error')
            failure = dict(url=source['url'], kind=kind, attempt=attempt)
            if status is not None:
                failure['http_status'] = status
            failures.append(failure)
            temporary = (isinstance(error, (Timeout, ConnectionError, ChunkedEncodingError)) and not isinstance(error, SSLError)
                         or status in (408, 429, 500, 502, 503, 504))
            if not temporary or attempt == 3:
                raise
            time.sleep(min(attempt, max(0, deadline - time.monotonic())))


def verify_special_source(saved, failures=None, deadline=None):
    if failures is None:
        failures = []
    if deadline is None:
        deadline = time.monotonic() + 45
    sources = [saved.get('primary_source') or dict(url=saved['source_url'], terms=saved['verification_terms']),
               *saved.get('verification_sources', [])]
    for index, source in enumerate(sources):
        # Reserve time for official fallbacks, including their required evidence.
        source_deadline = time.monotonic() + max(0, deadline - time.monotonic()) / (len(sources) - index)
        try:
            if source.get('format') == 'pdf':
                response = fetch_source(source, failures, source_deadline)
                if len(response.content) > 10_000_000:
                    raise ValueError('官方名錄過大')
                text = normalize('\n'.join(page.extract_text() or ''
                    for page in PdfReader(BytesIO(response.content)).pages))
            else:
                text = normalize(BeautifulSoup(fetch_source(source, failures, source_deadline), 'html.parser').get_text(' ', strip=True))
            terms = [normalize(term) for term in source['terms']]
            if source.get('record_pattern'):
                blocks = re.findall(source['record_pattern'],text)
                if blocks and not any(all(term in block for term in terms) for block in blocks):
                    raise SourceConflict('官方指定收件紀錄與已核對地址不一致')
            if not terms or not all(term and term in text for term in terms):
                failures.append(dict(url=source['url'], kind='content-mismatch', attempt=1))
                continue
            if source.get('window') and not any(all(term in text[pos:pos+source['window']] for term in terms)
                    for pos in (m.start() for m in re.finditer(re.escape(terms[0]), text))):
                failures.append(dict(url=source['url'], kind='record-mismatch', attempt=1))
                continue
            for required in source.get('requires',[]):
                verify_special_source(dict(source_url=required['url'],verification_terms=required['terms'],
                    verification_sources=[], primary_source=required), failures, source_deadline)
            return source['url']
        except SourceConflict:
            failures.append(dict(url=source['url'], kind='address-conflict', attempt=1))
            raise
        except (Timeout, ConnectionError, ChunkedEncodingError, HTTPError):
            continue
        except Exception as error:
            failures.append(dict(url=source['url'], kind='parse-or-validation-error', attempt=1,
                                 error_type=type(error).__name__))
            continue
    raise ValueError('特殊設置地址的官方來源均未通過核對')


def refresh_special_offices(previous, diagnostics=None):
    result = {}
    checked = datetime.now(ZoneInfo('Asia/Taipei')).date().isoformat()
    config = json.loads((ROOT / 'data' / 'special_offices.json').read_text(encoding='utf8'))
    result.update(refresh_agencies(previous,checked))
    def refresh_config(pair):
        name, saved = pair
        record = {key: value for key, value in saved.items() if key not in ('verification_terms','verification_sources','primary_source')}
        check = dict(name=name, status='verified', failures=[])
        try:
            record['source_url'] = verify_special_source(saved, check['failures'])
            record['checked_at'] = checked
        except SourceConflict:
            check['status'] = 'conflict'
            record = {**previous.get(normalize(name), record), 'refresh_failed': True}
        except Exception:
            check['status'] = 'failed'
            record = {**previous.get(normalize(name), record), 'refresh_failed': True}
        return normalize(name),record,check
    with ThreadPoolExecutor(max_workers=3) as pool:
        for name, record, check in pool.map(refresh_config, config.items()):
            result[name] = record
            if diagnostics is not None:
                diagnostics.append(check)
    return result
