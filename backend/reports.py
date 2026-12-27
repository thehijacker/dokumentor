"""Figures for the dashboard: spending, bills to pay and bills that have not arrived"""
from collections import defaultdict
from datetime import date, timedelta
from statistics import median
from typing import Dict, List, Optional

from sqlalchemy import func

from backend.database import Category, Document

LOOKBACK_MONTHS = 6
MIN_MONTHS = 5      # a bill seen in this many of the last six months is considered monthly
GRACE_DAYS = 7


def _effective_date():
    return func.coalesce(Document.document_date, func.date(Document.created_at))


def _month(value: date, offset: int = 0) -> str:
    index = value.year * 12 + value.month - 1 + offset
    return f'{index // 12}-{index % 12 + 1:02d}'


def spending(db, user_id: int, year: Optional[int] = None) -> Dict:
    """Monthly totals by category for one year, plus the same months a year earlier"""
    month = func.substr(_effective_date(), 1, 7)
    income_ids = [r[0] for r in db.query(Category.id).filter_by(user_id=user_id, is_income=True)]
    with_amount = db.query(Document).filter(Document.user_id == user_id, Document.bill_value.isnot(None))
    base = with_amount.filter(func.coalesce(Document.category_id, 0).notin_(income_ids))
    years = sorted({int(r[0][:4]) for r in base.with_entities(month).distinct() if r[0]}, reverse=True)
    year = year or (years[0] if years else date.today().year)

    categories = defaultdict(lambda: {'months': [0.0] * 12, 'subcategories': defaultdict(lambda: [0.0, 0.0])})
    previous = [0.0] * 12
    for document in base.filter(func.substr(_effective_date(), 1, 4).in_([str(year), str(year - 1)])):
        when = document.document_date or document.created_at.date()
        name = document.category.name if document.category else '-'
        sub = document.subcategory.name if document.subcategory else '-'
        if when.year == year:
            categories[name]['months'][when.month - 1] += document.bill_value
            categories[name]['subcategories'][sub][0] += document.bill_value
        else:
            previous[when.month - 1] += document.bill_value
            categories[name]['subcategories'][sub][1] += document.bill_value

    # Fixed colour slot per category, independent of the year shown
    slots = [r[0] for r in db.query(Document.category_id).filter(
        Document.user_id == user_id, Document.bill_value.isnot(None),
        Document.category_id.isnot(None), Document.category_id.notin_(income_ids)).distinct().order_by(Document.category_id)]
    slot_by_name = {c.name: slots.index(c.id) for c in db.query(Category).filter(Category.id.in_(slots))}

    income = with_amount.filter(Document.category_id.in_(income_ids),
                                func.substr(_effective_date(), 1, 4) == str(year)
                                ).with_entities(func.sum(Document.bill_value)).scalar()

    today = date.today()
    months = today.month if year == today.year else 12
    rows = [{
        'name': name,
        'slot': slot_by_name.get(name),
        'months': [round(v, 2) for v in data['months']],
        'total': round(sum(data['months']), 2),
        'subcategories': sorted(
            ({'name': s, 'total': round(v[0], 2), 'previous': round(v[1], 2)}
             for s, v in data['subcategories'].items()), key=lambda s: -s['total']),
    } for name, data in categories.items()]
    rows.sort(key=lambda r: -r['total'])
    return {
        'year': year, 'years': years, 'categories': rows,
        'total': round(sum(r['total'] for r in rows), 2),
        'income': round(income or 0, 2),
        'previous_months': [round(v, 2) for v in previous],
        # Compare like with like while the year is still running
        'previous_total': round(sum(previous[:months]), 2),
    }


def missing_bills(db, user_id: int, today: Optional[date] = None) -> List[Dict]:
    """Monthly bills whose usual arrival day has passed without a document"""
    today = today or date.today()
    window = [_month(today, -i) for i in range(1, LOOKBACK_MONTHS + 1)]
    seen = defaultdict(lambda: defaultdict(list))
    names = {}
    query = db.query(Document).filter(
        Document.user_id == user_id, Document.subcategory_id.isnot(None), Document.document_date.isnot(None),
        Document.document_date >= date(today.year - 1, 1, 1))
    for document in query:
        key = document.subcategory_id
        names[key] = (document.category.name if document.category else '-', document.subcategory.name)
        seen[key][_month(document.document_date)].append(document)

    missing = []
    for key, months in seen.items():
        if sum(m in months for m in window) < MIN_MONTHS or _month(today) in months:
            continue
        # Day the bill usually reaches the app, counted from the first of its month
        arrivals = [min((d.created_at.date() - d.document_date.replace(day=1)).days for d in months[m])
                    for m in window if m in months]
        days = [min(d.document_date.day for d in months[m]) - 1 for m in window if m in months]
        # A bulk import says nothing about arrival, so ignore implausible delays
        usual = median([a if a <= 45 else d for a, d in zip(arrivals, days)])
        expected = today.replace(day=1) + timedelta(days=int(usual))
        if today > expected + timedelta(days=GRACE_DAYS):
            missing.append({'category': names[key][0], 'subcategory': names[key][1],
                            'month': _month(today), 'expected': expected.isoformat()})
    return sorted(missing, key=lambda m: m['expected'])


def unpaid_bills(db, user_id: int) -> List[Document]:
    return db.query(Document).filter(
        Document.user_id == user_id, Document.paid_at.is_(None), Document.due_date.isnot(None),
        Document.bill_value > 0).order_by(Document.due_date).all()
