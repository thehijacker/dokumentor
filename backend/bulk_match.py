"""Preview of which ezBookkeeping expense belongs to each document. Changes nothing."""
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Dict, List, Sequence

from backend.database import Document, fold
from backend.ezbookkeeping import WINDOW_AFTER, WINDOW_BEFORE, match_payslip

MAX_DISTANCE = 21  # days between the due date and a clear match
MIN_LEAD = 10      # days by which it must beat the next candidate
MAX_SHOWN = 4


def _dates(document: Document):
    start = document.document_date or document.created_at.date()
    return start, document.due_date or start


def _words(text) -> set:
    return set(re.findall(r'\w{3,}', fold(text) or ''))


def _names_sibling(document: Document, expense: Dict) -> bool:
    """The expense names another subcategory of the same category, such as the other child's school"""
    if not document.subcategory:
        return False
    own = _words(document.subcategory.name)
    others = [_words(s.name) - own for s in document.subcategory.category.subcategories if s is not document.subcategory]
    said = _words(expense['description'])
    return not own & said and any(words & said for words in others)


def preview(documents: List[Document], expenses: List[Dict], incomes: Sequence[Dict] = ()) -> Dict:
    """Sort unlinked documents with an amount into clear matches, ones to check, and ones without a match"""
    linked = {d.ezbookkeeping_id for d in documents if d.ezbookkeeping_id}
    todo = [d for d in documents if d.bill_value and not d.ezbookkeeping_id and not d.is_income]
    by_amount, by_category = defaultdict(list), defaultdict(list)
    for expense in expenses:
        if expense['id'] not in linked:
            expense = {**expense, 'day': date.fromisoformat(expense['date'])}
            by_amount[round(expense['amount'] * 100)].append(expense)
            by_category[expense['category_id']].append(expense)
    categories = {expense['id']: expense['category_id'] for expense in expenses}

    candidates = {}
    usual = defaultdict(Counter)  # expense categories that a subcategory's bills are booked under
    for d in documents:
        if d.ezbookkeeping_id in categories and d.subcategory_id:
            usual[d.subcategory_id][categories[d.ezbookkeeping_id]] += 1
    for d in todo:
        start, target = _dates(d)
        found = [e for e in by_amount[round(d.bill_value * 100)]
                 if start - timedelta(days=WINDOW_BEFORE) <= e['day'] <= target + timedelta(days=WINDOW_AFTER)]
        candidates[d.id] = sorted(found, key=lambda e: abs((e['day'] - target).days))
        if len(found) == 1 and d.subcategory_id:
            usual[d.subcategory_id][found[0]['category_id']] += 1

    def is_usual(d, expense):
        if _names_sibling(d, expense):
            return False
        if d.subcategory and fold(d.subcategory.name) in fold(expense['description']):
            return True
        counts = usual[d.subcategory_id]
        # At least two bills must agree, so a document cannot vouch for itself
        return counts[expense['category_id']] >= max(2, 0.2 * sum(counts.values()))

    best, reasons = {}, {}
    for d in todo:
        found = candidates[d.id]
        if not found:
            continue
        start, target = _dates(d)
        fitting = [e for e in found if is_usual(d, e)]
        if not fitting and len(found) == 1 and found[0]['day'] in (start, target) and not _names_sibling(d, found[0]):
            fitting = found
        if not fitting:
            reasons[d.id] = 'unusual'
            continue
        distance = [abs((e['day'] - target).days) for e in fitting]
        best[d.id] = fitting[0]
        if min(distance[0], abs((fitting[0]['day'] - start).days)) > MAX_DISTANCE:
            reasons[d.id] = 'far'
        elif len(fitting) > 1 and distance[1] - distance[0] < MIN_LEAD:
            reasons[d.id] = 'several'
        elif fitting[0]['has_pictures']:
            reasons[d.id] = 'pictures'
    claims = Counter(e['id'] for e in best.values())
    for document_id, expense in best.items():
        if claims[expense['id']] > 1:
            reasons[document_id] = 'shared'

    def shown(expense):
        return {key: expense[key] for key in ('id', 'date', 'description', 'amount')}

    def described(d):
        return {'id': d.id, 'name': d.subcategory.name if d.subcategory else d.original_filename,
                'filename': d.original_filename, 'amount': d.bill_value, 'document_date': _dates(d)[0].isoformat(),
                'due_date': d.due_date.isoformat() if d.due_date else None}

    result = {'clear': [], 'check': [], 'none': []}
    for d in documents:
        if d.is_income and d.bill_value and not d.ezbookkeeping_id:
            income = match_payslip(d, incomes)
            if income and income['id'] not in linked:
                result['clear'].append({**described(d), 'expenses': [shown(income)]})
            else:
                result['none'].append({**described(d), 'expenses': []})
    for d in sorted(todo, key=lambda d: _dates(d)[1], reverse=True):
        target = _dates(d)[1]
        row = described(d)
        if not candidates[d.id]:
            # The usual kind of expense at the right time but with another amount points to a typing error
            near = [e for c in usual[d.subcategory_id] for e in by_category[c]
                    if is_usual(d, e) and abs((e['day'] - target).days) <= 5]
            near.sort(key=lambda e: abs(e['amount'] - d.bill_value))
            result['none'].append({**row, 'expenses': [shown(e) for e in near[:2]]})
        elif d.id in reasons:
            likely_first = sorted(candidates[d.id], key=lambda e: not is_usual(d, e))
            result['check'].append({**row, 'reason': reasons[d.id],
                                    'expenses': [shown(e) for e in likely_first[:MAX_SHOWN]]})
        else:
            result['clear'].append({**row, 'expenses': [shown(best[d.id])]})
    return {**result, 'linked': len(linked), 'without_amount': sum(not d.bill_value for d in documents)}


def preview_for(db, user_id: int, client) -> Dict:
    documents = db.query(Document).filter_by(user_id=user_id).all()
    dates = [_dates(d)[0] for d in documents if d.bill_value]
    if not dates:
        return preview(documents, [])
    start = min(dates) - timedelta(days=WINDOW_BEFORE)
    payslips = any(d.is_income and d.bill_value and not d.ezbookkeeping_id for d in documents)
    return preview(documents, client.expenses(start), client.incomes(start) if payslips else [])
