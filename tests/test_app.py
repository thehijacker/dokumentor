import io
from datetime import date, datetime, timedelta, timezone

import app as application
from backend import bulk_match, reports
from backend.backfill import backfill
from backend.config import config
from backend.database import AppState, Document, Subcategory, get_db
from backend.email_import import EmailImportService
from backend.watch_folder import DocumentWatcher

BILL = 'Datum računa: 02.03.2026\nRok plačila: 20.03.2026\nZa plačilo (EUR): 45,10\n'


def upload(client, text=BILL, name='Račun_š.pdf'):
    return client.post('/api/documents/upload', data={'file': (io.BytesIO(text.encode()), name)})


def add(**values):
    db = get_db()
    defaults = dict(user_id=1, filename='x.pdf', original_filename='x.pdf', file_path='/nonexistent', file_type='pdf',
                    file_size=1, category_id=1, subcategory_id=1)
    document = Document(**{**defaults, **values})
    db.add(document)
    db.commit()
    document_id = document.id
    db.close()
    return document_id


def test_default_secret_is_replaced():
    key = application.app.config['SECRET_KEY']
    assert len(key) > 40 and not key.startswith('change-this')


def test_upload_reads_bill_and_rejects_duplicate(client, fake_ocr):
    response = upload(client)
    assert response.status_code == 200, response.json
    document = client.get(f"/api/documents/{response.json['document_id']}").json
    assert document['original_filename'] == 'Račun_š.pdf'
    assert (document['bill_value'], document['document_date'], document['due_date']) == (45.1, '2026-03-02', '2026-03-20')
    assert upload(client).status_code == 409
    assert upload(client, name='x.exe').status_code == 400


def test_reprocess_keeps_manual_values(client, fake_ocr):
    document_id = upload(client).json['document_id']
    changed = client.put(f'/api/documents/{document_id}/update', json={
        'bill_value': 50, 'category_id': 1, 'subcategory_id': 1, 'original_filename': 'renamed.x'})
    assert changed.status_code == 200
    assert client.post(f'/api/documents/{document_id}/reprocess', json={}).status_code == 200
    document = client.get(f'/api/documents/{document_id}').json
    assert document['bill_value'] == 50 and document['category']['id'] == 1
    assert document['due_date'] == '2026-03-20'


def test_update_validation_and_isolation(client):
    mine, other = add(), add(user_id=2, category_id=2, subcategory_id=2)
    assert client.put(f'/api/documents/{mine}/update', json={'due_date': 'soon'}).status_code == 400
    assert client.put(f'/api/documents/{mine}/update', json={'category_id': 2}).status_code == 404
    for path in ('', '/preview', '/download', '/bookkeeping'):
        assert client.get(f'/api/documents/{other}{path}').status_code == 404


def test_search_ignores_case_and_diacritics(client):
    add(ocr_text='Osnovna ŠOLA')
    assert client.get('/api/documents?search=sola').json['total'] == 1
    assert client.get('/api/documents?search=šola').json['total'] == 1
    assert 'ocr_text' not in client.get('/api/documents').json['documents'][0]


def test_login_throttle():
    c = application.app.test_client()
    for _ in range(application.LOGIN_ATTEMPTS):
        assert c.post('/api/auth/login', json={'username': 'user1', 'password': 'no'}).status_code == 401
    assert c.post('/api/auth/login', json={'username': 'user1', 'password': 'secret'}).status_code == 429
    assert c.post('/api/auth/login', json={'username': 'user2', 'password': 'secret'}).status_code == 200


def test_dashboard(client):
    add(bill_value=10, document_date=date(2025, 1, 5), due_date=date(2025, 1, 20), paid_at=date(2025, 1, 20))
    unpaid = add(bill_value=30, document_date=date(2026, 1, 5), due_date=date(2026, 1, 20))
    data = client.get('/api/reports/dashboard?year=2026').json
    assert data['spending']['total'] == 30 and data['spending']['previous_months'][0] == 10
    assert data['spending']['categories'][0]['slot'] == 0
    assert [d['id'] for d in data['unpaid']] == [unpaid]
    client.put(f'/api/documents/{unpaid}/update', json={'paid_at': '2026-02-01'})
    assert client.get('/api/reports/dashboard').json['unpaid'] == []


def test_missing_bills():
    for month in range(1, 7):
        add(document_date=date(2026, month, 3))
    db = get_db()
    assert reports.missing_bills(db, 1, date(2026, 7, 5)) == []
    assert [m['month'] for m in reports.missing_bills(db, 1, date(2026, 7, 20))] == ['2026-07']
    db.close()
    add(document_date=date(2026, 7, 3))
    db = get_db()
    assert reports.missing_bills(db, 1, date(2026, 7, 20)) == []
    db.close()


def test_backfill():
    wrong = add(bill_value=678.90, extracted_data='{"amounts": ["678,90"]}', ocr_text='kapital 12.345.678,90 EUR')
    typed = add(bill_value=11.22, extracted_data='{}', ocr_text='Za plačilo EUR: 11,11')
    empty = add(ocr_text=BILL)
    backfill(apply=False)
    db = get_db()
    assert db.get(Document, empty).bill_value is None
    db.close()
    backfill(apply=True)
    db = get_db()
    assert db.get(Document, wrong).bill_value is None
    assert db.get(Document, typed).bill_value == 11.22 and db.get(Document, typed).is_manual('bill_value')
    assert db.get(Document, empty).bill_value == 45.1 and db.get(Document, empty).payment_status == 'paid'
    db.close()


def test_training(client):
    for i in range(4):
        add(ocr_text=f'elektrika omrežnina {i}', manually_categorized=True)
        add(ocr_text=f'plača izplačilo {i}', manually_categorized=True, subcategory_id=None)
    processor = application.document_processor._get_ai_processor(1)
    assert processor.train()
    result = application.document_processor._get_ai_processor(1).categorize_document('elektrika omrežnina', 'a.pdf')
    assert (result['category_id'], result['subcategory_id']) == (1, 1)


def test_watch_folder_archives_without_overwriting(tmp_path, fake_ocr, monkeypatch):
    monkeypatch.setattr('backend.watch_folder.time.sleep', lambda s: None)
    watcher = DocumentWatcher(application.document_processor)
    for text in (BILL, BILL + 'drugi', BILL):
        (tmp_path / 'racun.pdf').write_text(text)
        watcher.import_file(str(tmp_path / 'racun.pdf'))
    assert len(list((tmp_path / 'archive').iterdir())) == 3
    db = get_db()
    assert db.query(Document).count() == 2  # the third file is a duplicate
    db.close()


def test_email_attachments(fake_ocr):
    from email.message import EmailMessage
    service = EmailImportService(application.document_processor)
    service.senders = ['bills.example']
    message = EmailMessage()
    message['From'] = 'Billing <noreply@mail.bills.example>'
    message.set_content('hello')
    message.add_attachment(BILL.encode(), maintype='application', subtype='pdf', filename='Račun.pdf')
    message.add_attachment(b'logo', maintype='image', subtype='png', filename='logo.png')
    assert service._import_message(message.as_bytes()) == 1
    assert service._import_message(message.as_bytes()) == 0
    message.replace_header('From', 'x@evilbills.example')
    assert not service._allowed(message['From'])


class FakeMailbox:
    uids = b'1 2 3'

    def __init__(self, *args, **kwargs): pass
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def login(self, *args): pass

    def select(self, folder, readonly):
        assert readonly
        return 'OK', [b'3']

    def response(self, name): return name, [b'77']

    def uid(self, command, *args):
        if command == 'SEARCH':
            return 'OK', [self.uids]
        FakeMailbox.fetched.append(args[0])
        return 'OK', [(b'', b'From: a@b.c\r\n\r\nhi')]


def test_email_first_run_skips_old_mail(monkeypatch):
    monkeypatch.setattr('backend.email_import.imaplib.IMAP4_SSL', FakeMailbox)
    FakeMailbox.fetched = []
    service = EmailImportService(application.document_processor)
    service.host = service.username = 'x'
    service.poll()
    assert FakeMailbox.fetched == []
    FakeMailbox.uids = b'1 2 3 4'
    service.poll()
    service.poll()
    assert FakeMailbox.fetched == ['4']


def test_ezbookkeeping(client, monkeypatch, tmp_path):
    from PIL import Image
    Image.new('RGB', (200, 280), 'white').save(tmp_path / 'a.pdf')
    document_id = add(bill_value=45.1, document_date=date(2026, 3, 2), due_date=date(2026, 3, 20),
                      file_path=str(tmp_path / 'a.pdf'))
    url = f'/api/documents/{document_id}/bookkeeping'
    assert client.get(url).status_code == 404
    settings = {'url': 'https://books.example', 'token': 't'}
    monkeypatch.setitem(config.config, 'ezbookkeeping', settings)

    def item(tid, cents, day):
        return {'id': tid, 'type': 3, 'time': int(datetime(2026, 3, day, 23, 30, tzinfo=timezone.utc).timestamp()),
                'utcOffset': 60, 'categoryId': '7', 'sourceAccountId': '8', 'sourceAmount': cents, 'hideAmount': False,
                'tagIds': ['5'], 'comment': 'Elektrika', 'editable': True}
    big = '3812345678901234567'
    calls = []

    class Response:
        ok, status_code = True, 200
        def __init__(self, result): self.result = result
        def json(self): return {'success': True, 'result': self.result}

    def request(method, target, **kwargs):
        path = target.split('/api/v1/')[1]
        calls.append((path, kwargs))
        return Response({
            'transactions/list.json': {'items': [item('1', 4510, 4), item(big, 4510, 19), item('3', 4400, 19)]},
            'transactions/get.json': {**item(big, 4510, 19), 'notes': 'keep', 'pictures': [{'pictureId': '11'}]},
            'transaction/pictures/upload.json': {'pictureId': '12'},
            'accounts/list.json': [{'id': '1', 'name': 'Banka', 'subAccounts': [{'id': '8', 'name': 'Tekoči račun'}]}],
            'transaction/categories/list.json': {'2': [{'id': '6', 'name': 'Dom', 'subCategories': [
                {'id': '7', 'name': 'Razno'}]}]},
            'transactions/add.json': item(big, 4510, 19),
            'transactions/modify.json': item(big, 4510, 19)}[path])
    monkeypatch.setattr('backend.ezbookkeeping.requests.request', request)

    matches = client.get(url).json
    assert [m['id'] for m in matches['matches']] == [big, '1'] and not matches['can_create']
    assert matches['matches'][0]['date'] == '2026-03-20' and matches['matches'][0]['amount'] == 45.1
    assert calls[0][1]['params']['amount_filter'] == 'eq:4510'
    assert client.post(url, json={}).status_code == 502
    linked = client.post(url, json={'transaction_id': big}).json
    assert linked['attached'] and linked['document']['paid_at'] == '2026-03-20'
    assert linked['document']['ezbookkeeping_id'] == big
    path, sent = calls[-1]
    assert path == 'transactions/modify.json'
    assert sent['json']['pictureIds'] == ['11', '12'] and sent['json']['notes'] == 'keep'
    assert sent['json']['tagIds'] == ['5'] and sent['json']['id'] == big
    name, picture, _ = calls[-2][1]['files']['picture']
    assert name.endswith('.jpg') and picture[:2] == b'\xff\xd8'
    assert client.post(url, json={'transaction_id': big}).status_code == 409

    # Creating: accounts and categories are found by name
    settings['account'] = 'tekoci racun'
    second = add(bill_value=45.1, due_date=date(2026, 7, 18), file_path=str(tmp_path / 'missing.docx'))
    url = f'/api/documents/{second}/bookkeeping'
    assert 'EZBOOKKEEPING_CATEGORY' in client.post(url, json={}).json['error']
    settings['category'] = 'razno'
    created = client.post(url, json={}).json
    assert created['success'] and not created['attached']
    body = next(kwargs['json'] for path, kwargs in calls if path == 'transactions/add.json')
    assert (body['sourceAccountId'], body['categoryId'], body['sourceAmount'], body['utcOffset']) == ('8', '7', 4510, 120)


def test_bookkeeping_preview(client, monkeypatch):
    db = get_db()
    db.add(Subcategory(id=3, user_id=1, category_id=1, name='Vrtec Ana'))
    db.add(Subcategory(id=4, user_id=1, category_id=1, name='Vrtec Bor'))
    db.commit()
    db.close()

    def bill(amount, month, day=15, subcategory=1, **more):
        return add(bill_value=amount, document_date=date(2025, month, 1), due_date=date(2025, month, day),
                   subcategory_id=subcategory, **more)

    def expense(number, amount, month, day, category='7', text='Energija', pictures=False):
        return {'id': str(number), 'date': date(2025, month, day).isoformat(), 'description': text, 'amount': amount,
                'category_id': category, 'has_pictures': pictures}
    monthly = [bill(11.25, 1), bill(11.25, 2), bill(11.25, 3)]    # same amount every month
    single = [bill(41.0, 1), bill(42.0, 2)]                        # these teach the usual category
    stranger, wrong_child = bill(20.0, 5), bill(33.0, 5, subcategory=3)
    pictured, twins = bill(44.0, 6), [bill(45.0, 7), bill(45.0, 7)]
    typo, done = bill(99.0, 8), bill(70.0, 9, ezbookkeeping_id='90')
    bill(None, 9)
    add(user_id=2, bill_value=41.0, category_id=2, subcategory_id=2)
    expenses = [expense(1, 11.25, 1, 16), expense(2, 11.25, 2, 16), expense(3, 11.25, 3, 16),
                expense(4, 41.0, 1, 14), expense(5, 42.0, 2, 14), expense(6, 20.0, 5, 10, '9', 'Drugo'),
                expense(7, 33.0, 5, 15, '8', 'Bor'), expense(8, 44.0, 6, 15, pictures=True),
                expense(9, 45.0, 7, 15), expense(10, 88.0, 8, 15), expense(90, 70.0, 9, 15)]
    assert client.get('/api/reports/bookkeeping-preview').status_code == 404
    monkeypatch.setitem(config.config, 'ezbookkeeping', {'url': 'https://books.example', 'token': 't'})
    monkeypatch.setattr('backend.ezbookkeeping.EzBookkeepingClient.expenses', lambda self, start: expenses)

    result = client.get('/api/reports/bookkeeping-preview').json
    clear = {row['id']: row['expenses'][0]['id'] for row in result['clear']}
    assert clear == dict(zip(monthly + single, '12345'))
    assert {row['id']: row['reason'] for row in result['check']} == {
        stranger: 'unusual', wrong_child: 'unusual', pictured: 'pictures', twins[0]: 'shared', twins[1]: 'shared'}
    assert [(row['id'], row['expenses'][0]['amount']) for row in result['none']] == [(typo, 88.0)]
    assert (result['linked'], result['without_amount']) == (1, 1) and done not in clear


def test_auto_link(client, monkeypatch):
    from backend.auto_link import AutoLinkService
    now = datetime.utcnow()

    def bill(amount, number, hours_ago=2, **more):
        return add(bill_value=amount, document_date=date(2025, number, 1), due_date=date(2025, number, 15),
                   created_at=now - timedelta(hours=hours_ago), **more)
    # Linked bills teach the usual category
    linked = [bill(41.0, 1, 90, ezbookkeeping_id='1'), bill(42.0, 2, 90, ezbookkeeping_id='2')]
    old, new, fresh = bill(43.0, 3, 90), bill(44.0, 4, paid_at=date(2025, 4, 15)), bill(45.0, 5, 0)
    typed = bill(46.0, 6, paid_at=date(2025, 6, 2), manual_fields='paid_at')
    odd, broken = bill(47.0, 7), bill(48.0, 8)
    expenses = [{'id': str(n), 'date': f'2025-0{n}-14', 'description': 'Energija', 'amount': 40.0 + n,
                 'category_id': '9' if n == 7 else '5', 'has_pictures': False} for n in range(1, 9)]
    attached = []

    def attach(self, expense, document, passwords):
        attached.append(document.id)
        if document.id == broken:
            raise ValueError('unreadable')
    monkeypatch.setattr('backend.ezbookkeeping.EzBookkeepingClient.expenses', lambda self, start: expenses)
    monkeypatch.setattr('backend.ezbookkeeping.EzBookkeepingClient.attach', attach)

    service = AutoLinkService()
    assert not service.enabled
    settings = {'url': 'https://books.example', 'token': 't'}
    monkeypatch.setitem(config.config, 'ezbookkeeping', settings)
    assert not service.enabled
    settings['auto_link'] = 'true'
    assert service.enabled
    assert service.poll() == 0 and not attached  # the first run only remembers when it started
    db = get_db()
    db.get(AppState, 'auto_link:start').value = (now - timedelta(hours=10)).isoformat()
    db.commit()
    assert service.poll() == 2
    assert service.poll() == 0
    assert sorted(attached) == sorted([new, typed, broken])
    documents = {d.id: d for d in db.query(Document)}
    assert documents[new].ezbookkeeping_id == '4' and documents[new].paid_at == date(2025, 4, 14)
    assert documents[typed].paid_at == date(2025, 6, 2)
    assert not any(documents[i].ezbookkeeping_id for i in (old, fresh, odd, broken))
    db.close()


def test_income_is_not_spending(client):
    created = client.post('/api/categories', json={'name': 'Plače', 'is_income': True}).json
    assert created['is_income']
    payslip = add(bill_value=2000.0, document_date=date(2025, 3, 16), category_id=created['id'], subcategory_id=None)
    add(bill_value=40.0, document_date=date(2025, 3, 2))
    add(bill_value=5.0, document_date=date(2025, 3, 3), category_id=None, subcategory_id=None)
    spending = client.get('/api/reports/dashboard?year=2025').json['spending']
    assert (spending['total'], spending['income']) == (45.0, 2000.0)
    assert 'Plače' not in [c['name'] for c in spending['categories']]
    db = get_db()
    result = bulk_match.preview(db.query(Document).filter_by(user_id=1).all(), [])
    db.close()
    # Without its income it is listed, but never offered an expense
    assert next(row for row in result['none'] if row['id'] == payslip)['expenses'] == []
    assert not client.put(f"/api/categories/{created['id']}", json={'is_income': False}).json['is_income']


def test_payslip_is_attached_to_salary(client, monkeypatch, tmp_path):
    from PIL import Image
    from backend.auto_link import AutoLinkService
    Image.new('RGB', (200, 280), 'white').save(tmp_path / 'p.pdf')
    category = client.post('/api/categories', json={'name': 'Plače', 'is_income': True}).json['id']
    old = datetime.utcnow() - timedelta(hours=2)

    def payslip(amount, month):
        return add(bill_value=amount, document_date=date(2025, month, 16), category_id=category, subcategory_id=None,
                   file_path=str(tmp_path / 'p.pdf'), created_at=old)
    split, waiting, bonus = payslip(2400.5, 3), payslip(2500.0, 4), payslip(700.0, 5)
    monkeypatch.setitem(config.config, 'ezbookkeeping',
                        {'url': 'https://books.example', 'token': 't', 'auto_link': 'true', 'account': 'x'})
    calls = []

    def item(tid, kind, cents, month, category='7'):
        return {'id': tid, 'type': kind, 'time': int(datetime(2025, month, 16, 12, tzinfo=timezone.utc).timestamp()),
                'utcOffset': 60, 'categoryId': category, 'sourceAccountId': '8', 'sourceAmount': cents, 'comment': 'T'}
    incomes = [item('1', 2, 40050, 3), item('2', 2, 200000, 3), item('3', 2, 5000, 3, '9'),
               item('4', 2, 210000, 4), item('5', 2, 70000, 5)]

    def request(self, method, path, **kwargs):
        calls.append((path, kwargs))
        if path == 'transactions/list/all.json':
            return incomes if kwargs['params']['type'] == 2 else [item('6', 3, 70000, 5)]
        if path == 'transactions/get.json':
            return next(i for i in incomes if i['id'] == kwargs['params']['id'])
        return {'pictureId': '12'}
    monkeypatch.setattr('backend.ezbookkeeping.EzBookkeepingClient._request', request)
    db = get_db()
    db.add(AppState(key='auto_link:start', value=(old - timedelta(hours=1)).isoformat()))
    db.commit()
    result = client.get('/api/reports/bookkeeping-preview').json
    assert {r['id']: r['expenses'][0]['id'] for r in result['clear']} == {split: '2', bonus: '5'}
    assert [r['id'] for r in result['none']] == [waiting]
    single = client.get(f'/api/documents/{split}/bookkeeping').json
    assert [m['id'] for m in single['matches']] == ['2'] and not single['can_create']
    assert AutoLinkService().poll() == 2
    sent = [kwargs['json'] for path, kwargs in calls if path == 'transactions/modify.json']
    assert sorted((s['id'], s['type'], s['sourceAmount']) for s in sent) == [('2', 2, 200000), ('5', 2, 70000)]
    document = db.get(Document, split)
    assert document.ezbookkeeping_id == '2' and document.paid_at is None
    # The allowances arrive later
    incomes.append(item('7', 2, 40000, 4))
    assert AutoLinkService().poll() == 1
    db.expire_all()
    assert db.get(Document, waiting).ezbookkeeping_id == '4'
    db.close()


def test_share_without_service_worker(client):
    response = client.post('/share', data={'files': (io.BytesIO(b'x'), 'a.pdf')})
    assert response.status_code == 303 and response.location.endswith('/?share_failed=1')
    assert client.get('/static/manifest.json').json['share_target']['action'] == '/share'


def test_old_database_gets_new_columns(tmp_path, monkeypatch):
    import sqlite3
    from backend import database
    path = tmp_path / 'old.db'
    connection = sqlite3.connect(path)
    connection.execute('CREATE TABLE documents (id INTEGER PRIMARY KEY, original_filename TEXT)')
    connection.execute("INSERT INTO documents VALUES (1, 'a.pdf')")
    connection.execute('CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT)')
    connection.execute("INSERT INTO categories VALUES (1, 'Plače'), (2, 'Stroški')")
    connection.commit()
    connection.close()
    engine = database.create_engine(f'sqlite:///{path}')
    database._add_missing_columns(engine)
    connection = sqlite3.connect(path)
    assert connection.execute('SELECT original_filename, due_date FROM documents').fetchone() == ('a.pdf', None)
    assert connection.execute('SELECT is_income FROM categories ORDER BY id').fetchall() == [(1,), (None,)]
    connection.close()


def test_future_due_date_is_open():
    document = Document(bill_value=5, due_date=date.today() + timedelta(days=3))
    assert document.payment_status == 'open'
