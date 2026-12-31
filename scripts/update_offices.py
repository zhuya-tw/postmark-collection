"""Refresh complete office addresses and per-stamp placement lists."""
import csv
import io
import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from pypdf import PdfReader
from special_locations import refresh_special_offices
from activity_locations import write_activity_locations
from mailing import postal_parts
from discover_mailing import discover
from update_stamps import get

ROOT = Path(__file__).resolve().parents[1]
SOURCE = 'https://www.post.gov.tw/post/internet/Templates/getOpenDataFile.jsp?vkey=B484EB27-B3F0-4D02-8F62-047D20C64078'


def normalize(value):
    return ''.join(unicodedata.normalize('NFKC', value).replace('台', '臺').split())


def complete_address(row):
    street = row['地址'].strip()
    city = row['縣市'].strip()
    district = row['鄉鎮市區'].strip()
    if not street.startswith(city):
        street = city + ('' if street.startswith(district) else district) + street
    code = row['六碼郵遞區號'].strip()
    return code + ' ' + street


def parse_names(text):
    entries = []
    for line in text.splitlines():
        match = re.match(r'^\s*(\d{1,3})\s*([^\d\s].*?)\s{2,}', line)
        if match:
            entries.append((int(match[1]), match[2].strip()))
    if not entries or [number for number, _ in entries] != list(range(1, len(entries) + 1)):
        raise ValueError('設置名單序號無法完整核對')
    return [name for _, name in entries]


def required_office_names(scenic, placements, stamps):
    # Keep explicitly named mailing recipients as well as stamp placement offices.
    # Event venues and organizers never identify a mailing recipient.
    needed = {normalize(item['office']) for item in scenic}
    for placement in placements:
        needed.update(normalize(office['name']) for office in placement['offices'])
    needed.update(normalize(item['recipient']) for item in stamps if item.get('recipient'))
    return needed


def add_mailing_counter_aliases(offices, stamps):
    """Resolve only explicitly named philately counters at an exact branch.

    Special departments/centres remain separately verified; no fuzzy matching.
    The original announced recipient stays on the event, including its counter.
    """
    for item in stamps:
        recipient = normalize(item.get('recipient', ''))
        match = re.fullmatch(r'(.+郵局)集郵[檯臺]', recipient)
        if recipient not in offices and match and match[1] in offices:
            offices[recipient] = dict(offices[match[1]], mailing_counter_alias=True)


def matched_mailing_address(offices, announced):
    _, street = postal_parts(announced)
    if not street or not re.search(r'[縣市區鄉鎮]', street):
        return None
    matches = {}
    matched_recipients = set()
    for entry in offices.values():
        aliases = {postal_parts(value)[1] for value in entry.get('mailing_address_aliases', [])}
        if street in aliases:
            record = dict(entry, mailing_recipient=entry['name'])
            matched_recipients.add(entry['name'])
        elif postal_parts(entry['address'])[1].endswith(street):
            record = entry
        else:
            continue
        matches.setdefault(record['address'], record)
    if len(matches) != 1:
        return None
    result = dict(next(iter(matches.values())))
    if len(matched_recipients) > 1:
        result.pop('mailing_recipient', None)
    return result


def update():
    response = requests.get(SOURCE, timeout=20)
    response.raise_for_status()
    response.encoding = 'utf-8-sig'
    rows = list(csv.DictReader(response.text.splitlines()))
    if len(rows) < 1000:
        raise ValueError('據點清單筆數異常')
    offices = {}
    for row in rows:
        record = dict(name=row['局名'], address=complete_address(row),
                      phone=row['郵務電話'].strip())
        try:
            lat, lon = float(row['緯度']), float(row['經度'])
            if 0 < lat < 90 and 0 < lon < 180:
                record.update(lat=lat, lon=lon)
        except ValueError:
            pass
        for name in {row['局名'], row['電腦局名']}:
            norm = normalize(name)
            if norm in offices and offices[norm] != record:
                raise ValueError('重複局名需要人工核對')
            offices[norm] = record
    path = ROOT / 'data' / 'offices.json'
    previous = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    diagnostics = []
    offices.update(refresh_special_offices(previous.get('offices', {}), diagnostics))
    private = ROOT / '.private'
    private.mkdir(exist_ok=True)
    checks_file = private / 'office-source-checks.json'
    checks_temp = checks_file.with_suffix('.tmp')
    checks_temp.write_text(json.dumps(diagnostics, ensure_ascii=False), encoding='utf-8')
    checks_temp.replace(checks_file)
    items = json.loads((ROOT / 'data' / 'commemorative.json').read_text(encoding='utf-8'))['items']

    def placements(item):
        source = item.get('location_url')
        if not source:
            return item['id'], dict(status='unavailable', offices=[])
        try:
            pdf = requests.get(source, timeout=12)
            pdf.raise_for_status()
            text = '\n'.join(page.extract_text(extraction_mode='layout') for page in PdfReader(io.BytesIO(pdf.content)).pages)
            names = parse_names(text)
            mapped = [dict(offices[normalize(name)]) if normalize(name) in offices else dict(name=name) for name in names]
            return item['id'], dict(status='verified', source_url=source, offices=mapped)
        except Exception as error:
            old = previous.get('commemorative', {}).get(item['id'], {})
            print(f"名單待核對 {item['id']}: {error}")
            if old.get('source_url') == source:
                retained = []
                for name in old.get('office_names', []):
                    retained.append(dict(previous.get('offices', {}).get(normalize(name), {'name': name})))
                return item['id'], {**old, 'offices': retained, 'refresh_failed': True}
            return item['id'], dict(status='unavailable', source_url=source, offices=[])

    with ThreadPoolExecutor(max_workers=5) as pool:
        placements_by_id = dict(pool.map(placements, items))
    scenic = json.loads((ROOT / 'data' / 'scenic.json').read_text(encoding='utf-8'))['items']
    stamps = json.loads((ROOT / 'data' / 'stamps.json').read_text(encoding='utf-8'))['items']
    discovered, discovery = discover(offices, stamps, previous.get('offices', {}), get)
    for name, entry in discovered.items():
        offices.setdefault(name, entry)
    add_mailing_counter_aliases(offices, stamps)
    # Address-only announcements can still receive a verified postal code.
    # Keep exact street matches before the office inventory is filtered.
    mailing_addresses = {}
    for item in stamps:
        _, street = postal_parts(item.get('address', ''))
        if not street or not re.search(r'[縣市區鄉鎮]', street):
            continue
        entry = matched_mailing_address(offices, item.get('address', ''))
        if entry:
            mailing_addresses[item['id']] = dict(entry, source_url=entry.get('source_url') or SOURCE)
    needed = required_office_names(scenic, placements_by_id.values(), stamps)
    needed.update(normalize(entry['mailing_recipient']) for entry in mailing_addresses.values()
                  if entry.get('mailing_recipient'))
    for placement in placements_by_id.values():
        placement['office_names'] = [office['name'] for office in placement.pop('offices')]
    write_activity_locations(offices)
    offices = {name: value for name, value in offices.items() if name in needed}
    data = dict(source_url=SOURCE, offices=offices, commemorative=placements_by_id,
                mailing_addresses=mailing_addresses, mailing_discovery=discovery)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    temp.replace(path)
    for item in items:
        result = placements_by_id[item['id']]
        print(item['id'], result['status'], len(result['office_names']))


if __name__ == '__main__':
    update()
