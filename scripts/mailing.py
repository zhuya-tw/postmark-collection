"""Conservative parsing of explicitly announced mailing instructions."""
import re
import unicodedata

MARKER = re.compile(r'(?:代辦實寄)?郵件請寄(?:至)?\s*:?\s*')
FIELD = re.compile(r'(?:主辦局|局贈封|活動時間|活動地點)\s*:')


def normalized(value):
    return unicodedata.normalize('NFKC', value or '').replace('台', '臺')


def clean(value):
    return value.strip(' \t\r\n,，。;；:()')


def mailing_segment(notes):
    text = normalized(notes).replace('【', '(').replace('】', ')')
    markers = list(MARKER.finditer(text))
    if not markers:
        return '', ''
    if len(markers) != 1:
        return '', '公告列多個收件指示，待核對'
    tail = text[markers[0].end():]
    # Track nested parentheses; an inner address is not a field boundary.
    depth = 0
    end = len(tail)
    for index, char in enumerate(tail):
        if FIELD.match(tail, index):
            end = index
            break
        if char == '(':
            depth += 1
        elif char == ')':
            if depth == 0:
                end = index
                break
            depth -= 1
    return clean(tail[:end]), ''


def looks_address(value):
    return bool(re.search(r'號|郵政信箱', value))


def recipient_from_notes(notes):
    segment, issue = mailing_segment(notes)
    if issue:
        return '', '', issue
    if not segment:
        return '', '', '待確認'
    # Explicit labels have priority over word order.
    labelled = re.search(r'(?:郵寄地址|地址)\s*:\s*', segment)
    if labelled:
        recipient = clean(segment[:labelled.start()])
        address = clean(segment[labelled.end():])
        receiver = re.search(r'(?:收件人|收件單位)\s*:\s*', address)
        if receiver:
            recipient = clean(address[receiver.end():])
            address = clean(address[:receiver.start()])
        recipient = re.sub(r'^(?:收件人|收件單位)\s*:\s*', '', recipient)
        if looks_address(address) and not looks_address(recipient):
            return recipient, address, '官網明列' if recipient else '僅列收件地址，局名待確認'
        return '', '', '收件指示格式無法解析，待核對'
    # Unit (address), or address (unit), including nested full-width brackets.
    bracketed = re.fullmatch(r'([^()]+)\(([^()]+)\)?', segment)
    if bracketed:
        first, second = map(clean, bracketed.groups())
        if looks_address(second) and not looks_address(first):
            return first, second, '官網明列'
        if looks_address(first) and not looks_address(second):
            return second, first, '官網明列'
    # Address followed by recipient, with no whitespace required.
    address_first = re.fullmatch(
        r'(.+?號(?:之\d+)?(?:\s*(?:地下)?[\d一二三四五六七八九十]+樓(?:之\d+)?)?(?:\s*\d+室)?)'
        r'\s*[,;]?\s*([^\d\s()].*(?:郵局|中心|科|課|檯|臺|處))', segment)
    if address_first:
        return clean(address_first[2]), clean(address_first[1]), '官網明列'
    # Recipient followed by a complete city/county address or postal code.
    for match in re.finditer(r'\d{3,6}\s*(?=[\u4e00-\u9fff])|[\u4e00-\u9fff]{2,3}[縣市]', segment):
        recipient, address = clean(segment[:match.start()]), clean(segment[match.start():])
        if recipient and re.search(r'(?:郵局|中心|科|課|檯|臺|處)$', recipient) and looks_address(address):
            return recipient, address, '官網明列'
    if looks_address(segment) and not re.search(r'郵局|集郵(?:服務)?中心', segment):
        return '', clean(segment), '僅列收件地址，局名待確認'
    if not looks_address(segment) and not re.search(r'[()]', segment):
        return clean(segment), '', '僅列收件單位，地址待確認'
    return '', '', '收件指示格式無法解析，待核對'


def postal_parts(value):
    value = re.sub(r'\s+', '', normalized(value))
    match = re.match(r'^(\d{6}|\d{5}|\d{3})(?=[^\d])', value)
    return (match[1], value[match.end():]) if match else ('', value)


def mailing_issues(item):
    issues = []
    recipient, address = item.get('recipient', ''), item.get('address', '')
    status = item.get('address_status', '')
    if '多個收件指示' in status or '無法解析' in status:
        issues.append('mailing-format-unrecognized')
    if re.search(r'主辦局|局贈封|郵件請寄|[()]', recipient):
        issues.append('mailing-field-contamination')
    if looks_address(recipient):
        issues.append('recipient-contains-address')
    if address and re.search(r'主辦局|局贈封|郵件請寄|郵局|集郵服務中心', address):
        issues.append('mailing-field-contamination')
    if address and not postal_parts(address)[0]:
        issues.append('missing-postcode')
    if '郵遞區號不一致' in status:
        issues.append('postcode-conflict')
    if item.get('mailing_check'):
        issues.append(item['mailing_check'])
    return list(dict.fromkeys(issues))
