"""ezBookkeeping: find or create the matching expense and attach the document as pictures"""
import io
import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import requests
from pdf2image import convert_from_path
from pdf2image.exceptions import PDFPageCountError
from PIL import Image, ImageOps

from backend.config import config
from backend.database import Document, fold

WINDOW_BEFORE = 10
WINDOW_AFTER = 45
INCOME, EXPENSE = 2, 3  # transaction types
PAYSLIP_DAYS = 5      # between a payslip's payout date and the income
EXPENSE_CATEGORY = '2'  # category type
MAX_PICTURES = 10     # per transaction, set by ezBookkeeping
MAX_PAGES = 5
IMAGE_TYPES = ('.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp')


class EzBookkeepingError(Exception):
    pass


def match_payslip(document: Document, incomes: List[Dict]) -> Optional[Dict]:
    """The largest income (the salary) of the day whose incomes add up exactly to the payout.

    One payslip is often paid as two transfers, salary and allowances.
    """
    paid = document.document_date
    if not paid or not document.bill_value:
        return None
    days = {}
    for income in incomes:
        distance = abs((date.fromisoformat(income['date']) - paid).days)
        if distance <= PAYSLIP_DAYS:
            days.setdefault((distance, income['date'], income['category_id']), []).append(income)
    cents = round(document.bill_value * 100)
    found = [group for _, group in sorted(days.items(), key=lambda d: d[0])
             if sum(round(i['amount'] * 100) for i in group) == cents]
    return max(found[0], key=lambda i: i['amount']) if len(found) == 1 else None


class EzBookkeepingClient:
    def __init__(self):
        self.url = (config.get('ezbookkeeping.url') or '').rstrip('/')
        self.token = config.get('ezbookkeeping.token') or ''
        self.account = config.get('ezbookkeeping.account') or ''
        self.category = config.get('ezbookkeeping.category') or ''
        self.timezone = config.get('ezbookkeeping.timezone') or 'Europe/Ljubljana'

    @classmethod
    def enabled_for(cls, user_id: int) -> bool:
        """The token opens one person's finances, so only the import user may use it"""
        client = cls()
        return bool(client.url and client.token) and user_id == int(config.get('import.user_id', 1))

    def _noon(self, day: date) -> datetime:
        return datetime.combine(day, time(12), ZoneInfo(self.timezone))

    @staticmethod
    def _offset(moment: datetime) -> int:
        return int(moment.utcoffset().total_seconds() // 60)

    def _request(self, method: str, path: str, **kwargs):
        headers = {'Authorization': f'Bearer {self.token}', 'X-Timezone-Name': self.timezone,
                   'X-Timezone-Offset': str(self._offset(datetime.now(ZoneInfo(self.timezone))))}
        try:
            response = requests.request(method, f'{self.url}/api/v1/{path}', headers=headers,
                                        timeout=30, allow_redirects=False, **kwargs)
        except requests.RequestException as e:
            raise EzBookkeepingError('ezBookkeeping is not reachable') from e
        try:
            answer = response.json()
        except ValueError:
            answer = {}
        if not isinstance(answer, dict) or not response.ok or not answer.get('success'):
            detail = answer.get('errorMessage', '') if isinstance(answer, dict) else ''
            raise EzBookkeepingError(f'ezBookkeeping answered {response.status_code}. {detail}'.strip())
        return answer.get('result')

    @staticmethod
    def _summary(item: Dict) -> Dict:
        local = datetime.fromtimestamp(item['time'], timezone(timedelta(minutes=item['utcOffset'])))
        names = [item.get('comment'), (item.get('category') or {}).get('name'),
                 (item.get('sourceAccount') or {}).get('name')]
        # The id is a 64-bit number, too large for JavaScript, so it stays a string
        return {'id': str(int(item['id'])), 'date': local.date().isoformat(),
                'description': ' · '.join(name for name in names if name),
                'amount': item['sourceAmount'] / 100}

    def matches(self, document: Document) -> List[Dict]:
        """Expenses of exactly this amount around the document's dates, closest first"""
        if not document.bill_value:
            return []
        if document.is_income:
            day = document.document_date or document.created_at.date()
            income = match_payslip(document, self.incomes(day - timedelta(days=PAYSLIP_DAYS + 1)))
            return [income] if income else []
        start = document.document_date or document.created_at.date()
        target = document.due_date or start
        cents = round(document.bill_value * 100)
        # The limits are "time sequence ids": milliseconds
        result = self._request('GET', 'transactions/list.json', params={
            'type': EXPENSE, 'amount_filter': f'eq:{cents}', 'count': 50,
            'min_time': int(self._noon(start - timedelta(days=WINDOW_BEFORE)).timestamp()) * 1000,
            'max_time': int(self._noon(target + timedelta(days=WINDOW_AFTER)).timestamp()) * 1000})
        found = [self._summary(item) for item in (result or {}).get('items') or []
                 if item['type'] == EXPENSE and item['sourceAmount'] == cents]
        return sorted(found, key=lambda t: abs((date.fromisoformat(t['date']) - target).days))

    def expenses(self, start: date) -> List[Dict]:
        """Every expense since a date"""
        return self._all(EXPENSE, start)

    def incomes(self, start: date) -> List[Dict]:
        return self._all(INCOME, start)

    def _all(self, kind: int, start: date) -> List[Dict]:
        items = self._request('GET', 'transactions/list/all.json', params={
            'type': kind, 'start_time': int(self._noon(start).timestamp()), 'with_pictures': 'true'})
        return [{**self._summary(item), 'category_id': str(item['categoryId']),
                 'has_pictures': bool(item.get('pictures'))} for item in items or [] if item['type'] == kind]

    def _full(self, transaction_id: str, kind: int = EXPENSE) -> Dict:
        item = self._request('GET', 'transactions/get.json', params={
            'id': str(int(transaction_id)), 'with_pictures': 'true', 'with_notes': 'true'})
        if item['type'] != kind:
            raise EzBookkeepingError('This transaction is not an ' + ('income' if kind == INCOME else 'expense'))
        return item

    def get(self, transaction_id: str, document: Document) -> Dict:
        return self._summary(self._full(transaction_id, INCOME if document.is_income else EXPENSE))

    def _account_id(self) -> str:
        if not self.account:
            raise EzBookkeepingError('Set EZBOOKKEEPING_ACCOUNT to create transactions')
        for account in self._request('GET', 'accounts/list.json') or []:
            # A parent account cannot hold transactions itself, only its sub-accounts can
            for item in account.get('subAccounts') or [account]:
                if self.account == str(item['id']) or fold(self.account) == fold(item['name']):
                    return str(item['id'])
        raise EzBookkeepingError(f'ezBookkeeping has no account "{self.account}"')

    def _category_id(self, document: Document) -> str:
        """The expense subcategory named like the document's, else the configured one"""
        groups = (self._request('GET', 'transaction/categories/list.json') or {}).get(EXPENSE_CATEGORY) or []
        available = {}
        for group in groups:
            for item in group.get('subCategories') or []:
                if not item.get('hidden'):
                    available.setdefault(fold(item['name']), str(item['id']))
        own = [level.name for level in (document.subcategory, document.category) if level]
        for name in own + [self.category]:
            if name and fold(name) in available:
                return available[fold(name)]
        raise EzBookkeepingError(f'ezBookkeeping has no expense subcategory "{(own or [self.category])[0]}". '
                                 'Add it there or set EZBOOKKEEPING_CATEGORY')

    def create(self, document: Document) -> Dict:
        if not document.bill_value:
            raise EzBookkeepingError('The document has no amount')
        if document.is_income:
            raise EzBookkeepingError('This document is income, not an expense')
        when = self._noon(document.paid_at or document.due_date or document.document_date or date.today())
        name = document.subcategory.name if document.subcategory else os.path.splitext(document.original_filename)[0]
        return self._summary(self._request('POST', 'transactions/add.json', json={
            'type': EXPENSE, 'categoryId': self._category_id(document), 'time': int(when.timestamp()),
            'utcOffset': self._offset(when), 'sourceAccountId': self._account_id(),
            'sourceAmount': round(document.bill_value * 100), 'comment': name[:255],
            'clientSessionId': f'dokumentor-{document.id}'}))

    @staticmethod
    def _pictures(document: Document, passwords: List[str], limit: int) -> List[bytes]:
        """The document's pages as JPEG, because ezBookkeeping accepts only images"""
        extension = os.path.splitext(document.file_path)[1].lower()
        if extension == '.pdf':
            for password in [None] + passwords:
                try:
                    pages = convert_from_path(document.file_path, dpi=130, last_page=limit, userpw=password)
                    break
                except PDFPageCountError:
                    continue
            else:
                raise EzBookkeepingError('The PDF could not be opened')
        elif extension in IMAGE_TYPES:
            with Image.open(document.file_path) as image:
                page = ImageOps.exif_transpose(image).convert('RGB')
            page.thumbnail((2400, 2400))
            pages = [page]
        else:
            raise EzBookkeepingError(f'{extension} files cannot be attached')
        result = []
        for page in pages:
            buffer = io.BytesIO()
            page.convert('RGB').save(buffer, 'JPEG', quality=80)
            result.append(buffer.getvalue())
        return result

    def attach(self, transaction: Dict, document: Document, passwords: Optional[List[str]] = None):
        item = self._full(transaction['id'], INCOME if document.is_income else EXPENSE)
        if not item.get('editable', True):
            raise EzBookkeepingError('ezBookkeeping does not allow changing this transaction')
        existing = [str(picture['pictureId']) for picture in item.get('pictures') or []]
        room = min(MAX_PAGES, MAX_PICTURES - len(existing))
        if room < 1:
            raise EzBookkeepingError('The transaction already has the maximum number of pictures')
        uploaded = []
        for number, data in enumerate(self._pictures(document, passwords or [], room), 1):
            picture = self._request('POST', 'transaction/pictures/upload.json',
                                    files={'picture': (f'dokumentor-{document.id}-{number}.jpg', data, 'image/jpeg')},
                                    data={'clientSessionId': f'dokumentor-{document.id}-{number}'})
            uploaded.append(str(picture['pictureId']))
        # Modify replaces the whole transaction, so everything it already has is sent back
        body = {key: item[key] for key in ('id', 'type', 'categoryId', 'time', 'utcOffset', 'sourceAccountId',
                                           'sourceAmount')}
        body.update(hideAmount=item.get('hideAmount', False), tagIds=item.get('tagIds') or [],
                    comment=item.get('comment') or '', notes=item.get('notes') or '',
                    pictureIds=existing + uploaded)
        if item.get('geoLocation'):
            body['geoLocation'] = item['geoLocation']
        self._request('POST', 'transactions/modify.json', json=body)
