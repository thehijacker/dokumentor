"""Fill dates and missing amounts for documents imported before version 1.1.

    python -m backend.backfill           # show what would change
    python -m backend.backfill --apply

Amounts are only filled in when empty, or replaced when the old extractor stored just
the end of a larger number (1.234,56 -> 234,56). Amounts typed by hand are kept.
Bills already past their due date are assumed to be paid.
"""
import argparse
import json
from collections import Counter
from datetime import date

from backend.database import Document, get_db
from backend.document_processor import _parse_date
from backend.extraction import AMOUNT_RE, extract_data, parse_amount


def old_first_amount(document):
    try:
        return float(json.loads(document.extracted_data or '{}')['amounts'][0].replace(',', '.'))
    except (KeyError, IndexError, ValueError):
        return None


def is_truncated(value, text):
    """value is the tail of a thousands-separated number and appears nowhere on its own"""
    numbers = {m.group(0) for m in AMOUNT_RE.finditer(text or '')}
    tails = {parse_amount(n.replace(',', '.').rsplit('.', 2)[-2] + '.' + n[-2:]) for n in numbers if len(n) > 6 and n[-7] in '.,'}
    return value in tails and value not in {parse_amount(n) for n in numbers}


def backfill(apply: bool, today=None) -> Counter:
    today = today or date.today()
    counts = Counter()
    db = get_db()
    try:
        for document in db.query(Document):
            data = extract_data(document.ocr_text, document.original_filename)
            for field in ('document_date', 'due_date'):
                value = _parse_date(data.get(field))
                if value and getattr(document, field) is None and not document.is_manual(field):
                    setattr(document, field, value)
                    counts[field] += 1
            stored, total = document.bill_value, data.get('total')
            if document.is_manual('bill_value'):
                pass
            elif stored is None:
                if total is not None:
                    document.bill_value = total
                    counts['amount filled'] += 1
            elif stored == old_first_amount(document) and is_truncated(stored, document.ocr_text):
                document.bill_value = total
                counts['amount corrected' if total is not None else 'wrong amount cleared'] += 1
            elif stored != old_first_amount(document):
                document.mark_manual('bill_value')
                counts['typed amount protected'] += 1
            if document.bill_value and document.due_date and document.due_date < today and not document.paid_at:
                document.paid_at = document.due_date
                counts['past bill marked paid'] += 1
        if apply:
            db.commit()
        else:
            db.rollback()
    finally:
        db.close()
    return counts


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--apply', action='store_true')
    arguments = parser.parse_args()
    for name, count in backfill(arguments.apply).items():
        print(f'{name}: {count}')
    print('Saved' if arguments.apply else 'Preview only, nothing was changed')
