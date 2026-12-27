"""Extract totals, document dates and due dates from (mostly Slovenian) bills.

OCR and broken PDF fonts often mangle č/š/ž ("pla!ilo", "pla#ilo", "plaCila"), so
label patterns accept any single character in those positions.
"""
import re
from datetime import date
from typing import Dict, Iterator, List, Optional

_NUM = r'(?:\d{1,3}(?:\.\d{3})+,\d{2}|\d{1,3}(?:,\d{3})+\.\d{2}|\d+[.,]\d{2})'
# Reject numbers which are part of a longer number or a date (01.02.2020)
AMOUNT_RE = re.compile(r'(?<![\d.,])' + _NUM + r'(?![\d]|[.,]\d)')
_CUR = r'(?:€|EUR\b)'
_CURRENCY_AMOUNT_RE = re.compile(
    r'(?:€|EUR|\$|USD)\s*\**\s*(?<![\d.,])(' + _NUM + r')(?![\d]|[.,]\d)'
    r'|(?<![\d.,])(' + _NUM + r')\s*(?:€|EUR\b|\$|USD\b)')
_GAP = r'[\s:.*\-]*(?:\(?' + _CUR + r'\)?)?[\s:.*\-]*'
_PLACILO = r'pla.{1,2}il[oa]'

# Ordered from most to least specific
TOTAL_PATTERNS = [re.compile(p + _GAP + r'(' + _NUM + r')(?![\d]|[.,]\d)', re.IGNORECASE) for p in (
    r'(?:skupaj\s+)?(?:znesek\s+)?za\s+' + _PLACILO + r'(?:\s+skupaj)?',
    r'znesek\s+(?:ra.{1,2}una|' + _PLACILO + r')',
    r'(?:amount\s+due|total\s+due|grand\s+total)',
)] + [
    # Some suppliers print the amount before its label
    re.compile(r'(?<![\d.,])(' + _NUM + r')\s*€\s*skupaj\s+znesek\s+ra.{1,2}una', re.IGNORECASE),
]
# Payslips: the last amount of the payout line. PDF text often has spaces between the digits
_PAYOUT_RE = re.compile(r'(?<!\w)(?:OD|znesek)\s+za\s+izpla.{1,2}ilo[ \t]+([\d., \t]*\d)[ \t]*$', re.IGNORECASE | re.MULTILINE)
_UPN_RE = re.compile(r'\*{2,}\s*(' + _NUM + r')(?![\d]|[.,]\d)')

_DATE = r'(\d{1,2})\s?[./-]\s?(\d{1,2})\s?[./-]\s?(\d{4}|\d{2})(?!\d)'
DATE_RE = re.compile(r'(?<![\d.])' + _DATE)
ISO_RE = re.compile(r'(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)')

DUE_PATTERNS = [re.compile(p + r'[\s:]*' + _DATE, re.IGNORECASE) for p in (
    r'(?:datum|rok)\s+zapadlosti',
    r'rok\s+' + _PLACILO + r'(?:\s+ra.{1,2}una)?(?:\s+do)?',
    r'zapade(?:\s+v\s+' + _PLACILO + r')?(?:\s+dne)?',
    r'due\s+date', r'\brok',
)] + [re.compile(_NUM + r'\s*€[ \t]*' + _DATE)]  # "<amount> € <due date>"

ISSUE_PATTERNS = [re.compile(p + r'[\s:]*' + _DATE, re.IGNORECASE) for p in (
    r'd:?\s*atum\s+ra.{1,2}una(?:\s*:\s*[^\W\d]+\s*,)?',
    r'datum\s+(?:in\s+.as\s+)?izdaje',
    r'datum\s+izpla.{1,2}ila',
    r'invoice\s+date', r'datum\s+pregleda',
    r'[^\W\d]{3,}\s*,?\s+dne\s*',  # "Ljubljana, dne", but not "z dne" in citations
    r'(?<!\w)datum(?:\s+izpisa)?',
)] + [
    re.compile(r'^[ \t]*(?:[^\W\d]+[ \t]*){1,3},[ \t]*' + _DATE + r'[ \t]*$', re.MULTILINE),  # "Novo mesto, 05. 01. 2020"
    re.compile(r'^[ \t]*' + _DATE + r'[ \t]*$', re.MULTILINE),
]


def parse_amount(raw: str) -> Optional[float]:
    """'1.234,56', '1,234.56', '12,50' and '12.50' -> float"""
    raw = raw.strip()
    if len(raw) < 4 or raw[-3] not in '.,':
        return None
    try:
        return float(re.sub(r'[.,]', '', raw[:-3]) + '.' + raw[-2:])
    except ValueError:
        return None


def _to_date(d, m, y) -> Optional[date]:
    y = int(y)
    if y < 100:
        y += 2000
    try:
        value = date(y, int(m), int(d))
    except ValueError:
        return None
    return value if 2000 <= value.year <= date.today().year + 2 else None


def _find_dates(patterns, text) -> Iterator[date]:
    for pattern in patterns:
        for match in pattern.finditer(text):
            value = _to_date(*match.groups()[-3:])
            if value:
                yield value


def extract_total(text: str) -> Optional[float]:
    for match in _PAYOUT_RE.finditer(text):
        number = re.sub(r'\s', '', match.group(1))
        if re.fullmatch(_NUM, number):
            return parse_amount(number)
    for pattern in TOTAL_PATTERNS:
        values = [v for v in (parse_amount(m.group(1)) for m in pattern.finditer(text)) if v]
        if values:
            return values[0]
    upn = [v for v in (parse_amount(m.group(1)) for m in _UPN_RE.finditer(text)) if v]
    if upn:
        return upn[0]
    # Company footers list the share capital ("osnovni kapital 12.345.678,90 EUR")
    body = '\n'.join(l for l in text.splitlines() if not re.search(r'kapi\s?tal', l, re.IGNORECASE))
    for raw in currency_amounts(body):
        value = parse_amount(raw)
        if value:
            return value
    return None


def currency_amounts(text: str) -> List[str]:
    return [a or b for a, b in _CURRENCY_AMOUNT_RE.findall(text)]


def date_from_filename(filename: str) -> Optional[date]:
    match = ISO_RE.search(filename or '')
    return _to_date(match.group(3), match.group(2), match.group(1)) if match else None


def extract_document_date(text: str, filename: str = '', due: Optional[date] = None) -> Optional[date]:
    """Issue date; candidates that contradict the due date or a dated filename are skipped."""
    named = date_from_filename(filename)
    for issued in _find_dates(ISSUE_PATTERNS, text):
        if issued > date.today():
            continue
        if due and not 0 <= (due - issued).days <= 90:
            continue
        if named and abs((named - issued).days) > 366:
            continue
        return issued
    return named


def extract_data(text: str, filename: str = '') -> Dict:
    """Everything the app stores about a document, JSON-serialisable."""
    text = text or ''
    data = {}
    amounts = currency_amounts(text)
    if amounts:
        data['amounts'] = amounts
    total = extract_total(text)
    if total is not None:
        data['total'] = total
    dates = [m.group(0) for m in DATE_RE.finditer(text)]
    if dates:
        data['dates'] = dates
    due = next(_find_dates(DUE_PATTERNS, text), None)
    issued = extract_document_date(text, filename, due)
    if due and issued and not -45 <= (due - issued).days <= 120:
        due = None
    if issued:
        data['document_date'] = issued.isoformat()
    if due:
        data['due_date'] = due.isoformat()
    numbers = re.findall(r'(?:invoice|bill|ra.un|št)[:\s#]*([A-Z0-9-]*\d[A-Z0-9-]*)', text, re.IGNORECASE)
    if numbers:
        data['invoice_numbers'] = numbers
    return data
