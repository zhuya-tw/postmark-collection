"""Retry independent sources, validate snapshots, and retain usable data."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from zoneinfo import ZoneInfo
from activity_locations import is_current_location
from update_map import validate as validate_map
from update_stamps import official_id
from mailing import postal_parts, mailing_issues

CRITICAL_MAILING_ISSUES = {'mailing-format-unrecognized', 'mailing-field-contamination',
                          'recipient-contains-address', 'postcode-conflict', 'ambiguous-postcode',
                          'unresolved-mailing-recipient', 'missing-mailing-information', 'missing-postcode',
                          'missing-activity-location', 'ambiguous-activity-location', 'activity-location-source-recheck',
                          'office-source-recheck', 'office-source-conflict', 'missing-office-address'}

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
SOURCES = [
    ('stamps', ['scripts/update_stamps.py']),
    ('commemorative', ['scripts/update_catalogs.py', 'commemorative']),
    ('scenic', ['scripts/update_catalogs.py', 'scenic']),
    ('offices', ['scripts/update_offices.py']),
    *[('map_'+kind, ['scripts/update_map.py', kind]) for kind in ('offices','mailboxes','lockers')],
]


def read(name):
    return json.loads((DATA / (name + '.json')).read_text(encoding='utf-8'))


def validate(name, value, previous=None):
    if name.startswith('map_'):
        validate_map(value, previous)
        return
    if name == 'offices':
        if not value.get('offices') or not isinstance(value.get('commemorative'), dict):
            raise ValueError('局所資料不完整')
        for office in value['offices'].values():
            if not re.match(r'^\d{3,6}\s+.+[縣市].+', office.get('address', '')):
                raise ValueError('局所地址缺少郵遞區號或縣市')
        return
    items = value.get('items')
    if not isinstance(items, list) or not items:
        raise ValueError('清單為空或格式不符')
    if len({item['id'] for item in items}) != len(items):
        raise ValueError('戳圖編號重複')
    canonical = [(official_id(item) or item['id']) if name == 'stamps' else item['id'] for item in items]
    if len(set(canonical)) != len(canonical):
        raise ValueError('同一官方公告被收錄為多個編號')
    expected = value.get('source_ids')
    if expected is not None:
        if not isinstance(expected, list) or not expected or len(set(expected)) != len(expected):
            raise ValueError('官方清單編號格式不完整')
        if not set(expected).issubset(canonical):
            raise ValueError('官方清單有資料在合併後遺漏，保留前次資料待重查')
    if previous and not {item['id'] for item in previous.get('items', [])}.issubset({item['id'] for item in items}):
        raise ValueError('歷史紀錄在更新後遺漏，保留前次資料待重查')
    for item in items:
        if name == 'stamps' and set(mailing_issues(item)) & {'mailing-field-contamination', 'recipient-contains-address'}:
            raise ValueError('收件資料未拆分或欄位混用，停止發布並保留前次資料')
        if name == 'stamps' and not item.get('recipient') and re.search(r'(?:郵局|集郵服務中心)\s*[（(]', item.get('address', '')):
            raise ValueError('收件單位與括號地址未拆分，保留前次資料待重查')
        if not item.get('title') or not item.get('official_url', '').startswith('https://'):
            raise ValueError('名稱或官方來源缺漏')
        if name == 'stamps' and re.fullmatch(r'post-\d+', item['id']) and official_id(item) not in (None, item['id']):
            raise ValueError('活動編號與官方公告不一致，停止發布以免混用戳圖及收件資訊')
        start = date.fromisoformat(item['date'])
        if name == 'commemorative' and date.fromisoformat(item['end_date']) < start:
            raise ValueError('使用迄日早於起日')
    if previous and name == 'scenic':
        before = sum(not item.get('unlisted') for item in previous.get('items', []))
        after = sum(not item.get('unlisted') for item in items)
        if before >= 50 and after < before * 0.8:
            raise ValueError('官方風景戳筆數突降超過兩成，保留前次資料待重查')


def normalize(value):
    return re.sub(r'\s+', '', value).replace('台', '臺')


def reconcile_addresses():
    stamps = read('stamps')
    office_data = read('offices')
    offices = office_data['offices']
    for item in stamps['items']:
        # Only fill an explicitly named recipient, never use the event venue.
        recipient = item.get('recipient', '').strip()
        verified_address = office_data.get('mailing_addresses', {}).get(item.get('id'), {})
        if not recipient and verified_address.get('mailing_recipient'):
            _, current_street = postal_parts(item.get('address', ''))
            aliases = {postal_parts(value)[1] for value in verified_address.get('mailing_address_aliases', [])}
            if current_street in aliases:
                recipient = item['recipient'] = verified_address['mailing_recipient']
                item['recipient_source_url'] = verified_address['source_url']
                item['address_note'] = verified_address.get('mailing_note', '')
        office = offices.get(normalize(recipient)) if recipient else None
        announced_address = item.get('address', '').strip()
        item.pop('mailing_check', None)
        code, street = postal_parts(announced_address)
        if street and re.search(r'[縣市區鄉鎮]', street):
            candidates = list(offices.values())
            matched_address = office_data.get('mailing_addresses', {}).get(item.get('id'))
            if matched_address:
                candidates.append(matched_address)
            matches = {entry['address']: entry for entry in candidates
                       if postal_parts(entry['address'])[1].endswith(street)
                       or street in {postal_parts(value)[1] for value in entry.get('mailing_address_aliases', [])}}
            if len(matches) == 1:
                entry = next(iter(matches.values()))
                official_code, _ = postal_parts(entry['address'])
                if code and code != official_code and not (len(code) == 3 and official_code.startswith(code)):
                    item['mailing_check'] = 'postcode-conflict'
                    item['address_status'] = '公告郵遞區號與官方資料不一致，待核對'
                elif len(code) != 6:
                    item['announced_address'] = item.get('announced_address') or announced_address
                    item['address'] = entry['address']
                    item['address_source_url'] = entry.get('source_url') or office_data['source_url']
                    item['address_checked_at'] = datetime.now(ZoneInfo('Asia/Taipei')).date().isoformat()
                    item['address_status'] = '公告地址已核對官方郵遞區號'
            elif len(matches) > 1:
                item['mailing_check'] = 'ambiguous-postcode'
        if office and not item.get('address'):
            item['address'] = office['address']
            item['address_status'] = '已核對官方收件單位及地址'
            item['address_source_url'] = office.get('source_url') or office_data['source_url']
            item['address_checked_at'] = office.get('checked_at') or datetime.now(ZoneInfo('Asia/Taipei')).date().isoformat()
            item['address_note'] = '公告明列收件單位，地址已與中華郵政官方資料核對。'
    atomic_write('stamps', stamps)


def atomic_write(name, value):
    target = DATA / (name + '.json')
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(target)


def audit():
    today = datetime.now(ZoneInfo('Asia/Taipei')).date()
    issues = []
    def add(source, item, kind):
        issues.append(dict(source=source, id=item['id'], title=item['title'], kind=kind))
    office_data = read('offices')
    conflicts = {normalize(check['name']) for check in office_source_checks() if check['status'] == 'conflict'}
    location_file = DATA / 'activity_locations.json'
    if office_data.get('mailing_discovery', {}).get('failed_sources'):
        add('offices', dict(id='mailing-discovery', title='官方收件地址自動查找來源'), 'office-source-recheck')
    location_data = json.loads(location_file.read_text(encoding='utf8')) if location_file.exists() else {}
    locations = location_data.get('locations', {})
    for source in ('stamps', 'commemorative', 'scenic'):
        for item in read(source)['items']:
            active = not item.get('unlisted') if source == 'scenic' else (
                date.fromisoformat(item.get('end_date', item['date'])) +
                (timedelta(days=10) if source == 'stamps' else timedelta()) >= today)
            if not active:
                continue
            image = item.get('image_url', '')
            if not image or (image.startswith('images/') and not (ROOT / image).is_file()):
                add(source, item, 'missing-image')
            if source == 'scenic' and normalize(item['office']) not in office_data['offices']:
                add(source, item, 'missing-office-address')
            if source == 'scenic' and (item.get('office_refresh_failed') or office_data['offices'].get(normalize(item['office']), {}).get('refresh_failed')):
                add(source, item, 'office-source-conflict' if normalize(item['office']) in conflicts else 'office-source-recheck')
            if source == 'commemorative':
                placement = office_data['commemorative'].get(item['id'], {})
                if placement.get('status') != 'verified' or placement.get('refresh_failed'):
                    add(source, item, 'unverified-placement-list')
            if source == 'stamps':
                for issue in mailing_issues(item):
                    add(source, item, issue)
                recipient_office = office_data['offices'].get(normalize(item.get('recipient', '')), {})
                if recipient_office.get('refresh_failed'):
                    add(source, item, 'office-source-conflict' if normalize(item.get('recipient', '')) in conflicts else 'office-source-recheck')
                if date.fromisoformat(item['date']) >= today and not is_current_location(item, locations.get(item['id'])):
                    status = location_data.get('checks', {}).get(item['id'])
                    add(source, item, {'conflict':'ambiguous-activity-location',
                        'source_error':'activity-location-source-recheck'}.get(status,'missing-activity-location'))
                elif date.fromisoformat(item['date']) >= today and locations.get(item['id'], {}).get('refresh_failed'):
                    add(source, item, 'activity-location-source-recheck')
                if not item.get('recipient') or not item.get('address'):
                    add(source, item, 'missing-mailing-information')
                if bool(item.get('recipient')) != bool(item.get('address')):
                    add(source, item, 'unresolved-mailing-recipient')
                if re.search(r'\d+號', item.get('recipient', '')):
                    add(source, item, 'recipient-contains-address')
    return issues


def run_source(name, command):
    path = DATA / (name + '.json')
    original = path.read_bytes() if path.exists() else None
    previous = json.loads(original) if original else None
    last_error = ''
    for attempt in range(1, 3):
        try:
            subprocess.run([sys.executable, *command], cwd=ROOT, check=True, timeout=240)
            validate(name, read(name), previous)
            return dict(status='ok', attempts=attempt)
        except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as error:
            last_error = str(error)
            if original is not None:
                path.write_bytes(original)
            elif path.exists():
                path.unlink()
            print(f'::warning::{name} 第 {attempt} 次未成功：{error}', flush=True)
            if attempt == 1:
                time.sleep(10)
    if original is None:
        raise RuntimeError(f'{name} 沒有可用的舊資料')
    validate(name, json.loads(original))
    return dict(status='retained', attempts=2, error=last_error)


def office_source_checks():
    path = ROOT / '.private' / 'office-source-checks.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else []


def main():
    checks_file = ROOT / '.private' / 'office-source-checks.json'
    checks_file.unlink(missing_ok=True)
    results = {}
    for name, command in SOURCES:
        results[name] = run_source(name, command)
    reconcile_addresses()
    validate('stamps', read('stamps'))
    issues = audit()
    checked_at = datetime.now(ZoneInfo('Asia/Taipei')).isoformat(timespec='seconds')
    retained = [name for name, result in results.items() if result['status'] == 'retained']
    health = dict(checked_at=checked_at, sources=results, issues=issues, source_checks=office_source_checks(),
                  requires_attention=any(issue['kind'] in CRITICAL_MAILING_ISSUES for issue in issues),
                  status='retained' if retained else 'attention' if issues else 'ok')
    target = ROOT / '.private' / 'health.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(health, ensure_ascii=False), encoding='utf-8')
    temp.replace(target)
    print('資料檢查完成。詳細結果請登入網站管理區。')


if __name__ == '__main__':
    main()
