import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = tempfile.mkdtemp(prefix='dokumentor-test-')
os.environ.update(DATABASE_PATH=f'{WORK}/data/test.db', DOCUMENTS_PATH=f'{WORK}/documents',
                  WATCH_FOLDER=f'{WORK}/watch', APP_SECRET_KEY='', APP_SECURE_COOKIES='false',
                  ENABLE_REGISTRATION='true', OLLAMA_URL='http://127.0.0.1:9')
for name in ('EZBOOKKEEPING_URL', 'EZBOOKKEEPING_TOKEN', 'IMAP_HOST'):
    os.environ.pop(name, None)
sys.path.insert(0, ROOT)
with open(os.path.join(ROOT, 'config.yaml')) as f:
    settings = f.read()
os.chdir(WORK)  # models, logs and uploads use relative paths
with open('config.yaml', 'w') as f:
    f.write(settings)

import pytest  # noqa: E402

import app as application  # noqa: E402
from backend.database import Base, Category, Subcategory, User, get_db, init_db  # noqa: E402
from backend import database  # noqa: E402


@pytest.fixture(autouse=True)
def clean_database():
    init_db()
    Base.metadata.drop_all(database.engine)
    init_db()
    application._failed_logins.clear()
    db = get_db()
    for uid in (1, 2):
        user = User(id=uid, username=f'user{uid}', email=f'u{uid}@example.com')
        user.set_password('secret')
        db.add(user)
        db.add(Category(id=uid, user_id=uid, name=f'Stroški {uid}'))
        db.add(Subcategory(id=uid, user_id=uid, category_id=uid, name=f'Elektrika {uid}'))
    db.commit()
    db.close()


@pytest.fixture
def client():
    c = application.app.test_client()
    assert c.post('/api/auth/login', json={'username': 'user1', 'password': 'secret'}).status_code == 200
    return c


@pytest.fixture
def fake_ocr(monkeypatch):
    """Use the file's own content as OCR text"""
    def process(self, path, filename):
        with open(path, encoding='utf-8') as f:
            return f.read(), 100.0, 'slv'
    monkeypatch.setattr('backend.document_processor.OCRProcessor.process_file', process)
