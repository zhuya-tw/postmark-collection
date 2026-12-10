"""Discover explicit mailing addresses from bounded official postal sources.

No AI service, search-engine scraping, fuzzy name matching, or venue inference.
Only exact records in the centre directory or explicit mailing instructions qualify.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import re
import time
from urllib.parse import urljoin, urlparse, parse_qs
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
from mailing import normalized, postal_parts, recipient_from_notes

DIRECTORY = 'https://www.post.gov.tw/post/internet/Philately/index.jsp?ID=510'
HOSTS = {'www.post.gov.tw', 'subservices.post.gov.tw', 'post.gov.tw'}


def key(value):
    return re.sub(r'\s+', '', normalized(value))


def allowed(url):
    parsed = urlparse(url)
    return parsed.scheme == 'https' and parsed.hostname in HOSTS and not parsed.username and not parsed.password


def record(name, address, source, **extra):
    code, street = postal_parts(address)
    if not allowed(source) or len(code) != 6 or not re.search(r'[縣市].+號', street):
        return None
    return dict(name=name.strip(), address=code+' '+street, source_url=source,
                checked_at=datetime.now(ZoneInfo('Asia/Taipei')).date().isoformat(),
                discovered_mailing=True, **extra)


def centres(html, source):
    result = []
    for row in BeautifulSoup(html, 'html.parser').find_all('tr'):
        cells = row.find_all('td', recursive=False)
        if len(cells) != 3:
            continue
        name, _, address = [cell.get_text(' ', strip=True) for cell in cells]
        if not re.fullmatch(r'.{2,30}郵局', name):
            continue
        for suffix in ('集郵服務中心', '集郵中心'):
            entry = record(name+suffix, address, source)
            if entry:
                result.append(entry)
    if len(result) < 10:
        raise ValueError('官方集郵中心表格筆數或格式異常')
    return result


def explicit_addresses(html, source):
    result = []
    soup = BeautifulSoup(html, 'html.parser')
    for block in soup.select('p,li,tr,div.article'):
        if block.find(['p', 'li', 'table']):
            continue  # Do not associate unrelated text in a whole layout table.
        text = normalized(block.get_text(' ', strip=True))
        if not re.search(r'索戳|郵戳|集郵|臨時郵局|蓋銷', text):
            continue
        for match in re.finditer(r'(?:寄達|寄至|郵件請寄(?:至)?|郵寄至|寄交)\s*[:「『“\"]*([^。;\n」』”\"]{6,180})', text):
            instruction = match[1].strip().removesuffix('收').strip()
            name, address, _ = recipient_from_notes('郵件請寄:'+instruction)
            if not re.fullmatch(r'.{2,40}郵局(?:營業管理科|營業行銷科|集郵服務中心|集郵中心|集郵[檯臺])?', key(name)):
                continue
            _, street = postal_parts(address)
            aliases = sorted({street, re.sub(r'^(.{2,3}市).{1,3}區', r'\1', street)})
            entry = record(name, address, source, mailing_address_aliases=aliases,
                           mailing_note='公告收件地址與官方郵戳收件指示逐字對應。')
            if entry:
                result.append(entry)
    return result


def unique_records(entries):
    groups = {}
    for entry in entries:
        groups.setdefault(key(entry['name']), {})[entry['address']] = entry
    return {name: next(iter(values.values())) for name, values in groups.items() if len(values) == 1}


def regional_homes(html):
    result = {}
    for anchor in BeautifulSoup(html, 'html.parser').select('a[href]'):
        url = urljoin(DIRECTORY, anchor['href'])
        name = key(anchor.get_text())
        if allowed(url) and re.fullmatch(r'.{2,5}郵局', name) and '/Q_localpost/default.jsp' in url:
            result[name] = url
    return result


def related_links(html, base):
    result = []
    for anchor in BeautifulSoup(html, 'html.parser').select('a[href]'):
        text = anchor.get_text(' ', strip=True)
        url = urljoin(base, anchor['href'])
        parsed = urlparse(url)
        if not allowed(url) or '/Q_localpost/' not in parsed.path:
            continue
        if re.search(r'集郵|索戳|臨時郵局|尾日|最新消息|與我們聯絡', text) or 'news_no' in parse_qs(parsed.query):
            result.append(url.split('#')[0])
    return list(dict.fromkeys(result))[:10]


def discover(offices, stamps, previous, getter, max_pages=24, deadline_seconds=55):
    started = time.monotonic()
    checked, failures, entries = [], [], []
    html_cache = {}
    def fetch(url):
        if not allowed(url):
            return None
        try:
            html = getter(url, timeout=8)
            return url, html
        except Exception:
            return url, None
    def batch(urls):
        available = [url for url in dict.fromkeys(urls) if allowed(url) and url not in html_cache][:max(0, max_pages-len(checked))]
        if time.monotonic()-started > deadline_seconds:
            return []
        with ThreadPoolExecutor(max_workers=5) as pool:
            fetched = list(pool.map(fetch, available))
        for url, html in fetched:
            checked.append(url)
            html_cache[url] = html
            if html is None:
                failures.append(url)
        return [(url, html) for url, html in fetched if html is not None]
    seeds = batch([DIRECTORY])
    if seeds:
        try:
            entries.extend(centres(seeds[0][1], DIRECTORY))
        except ValueError:
            failures.append(DIRECTORY)
    # Recheck previously discovered departments, rather than freezing a lookup forever.
    needed_names = {key(item.get('recipient')) for item in stamps}
    known = [entry for name, entry in previous.items() if name in needed_names and entry.get('discovered_mailing')]
    for url, html in batch([entry['source_url'] for entry in known if entry['source_url'] != DIRECTORY]):
        entries.extend(explicit_addresses(html, url))
    resolved = {**offices, **unique_records(entries)}
    unresolved = [item for item in stamps if
        (item.get('recipient') and key(item['recipient']) not in resolved and not item.get('address'))
        or (not item.get('recipient') and item.get('address'))]
    homes = regional_homes(seeds[0][1]) if seeds else {}
    roots = []
    for item in unresolved:
        for name, url in homes.items():
            region = name.removesuffix('郵局')
            if region == key(item.get('region')) or key(item.get('recipient', '')).startswith(region):
                roots.append(url)
    roots = list(dict.fromkeys(roots))
    offset = int(time.time() // 3600) % len(roots) if roots else 0
    frontier = (roots[offset:] + roots[:offset])[:4]
    for _ in range(3):
        pages = batch(frontier)
        frontier = []
        for url, html in pages:
            entries.extend(explicit_addresses(html, url))
            frontier.extend(related_links(html, url))
    result = unique_records(entries)
    for entry in known:
        name = key(entry['name'])
        if name not in result and entry['source_url'] in failures:
            result[name] = dict(entry, refresh_failed=True)
    return result, dict(checked_sources=checked, failed_sources=list(dict.fromkeys(failures)),
                        discovered_names=sorted(result), bounded=True)
