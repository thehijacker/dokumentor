"""Attach new bills to their ezBookkeeping expense once there is a clear match"""
import logging
import threading
from datetime import date, datetime, timedelta

from backend import bulk_match
from backend.config import config
from backend.database import AppState, Document, get_db
from backend.document_processor import DocumentProcessor
from backend.ezbookkeeping import EzBookkeepingClient

logger = logging.getLogger(__name__)

STATE_KEY = 'auto_link:start'
INTERVAL = 3600
GRACE = timedelta(hours=1)  # time to correct a new document's amount or category first


class AutoLinkService:
    def __init__(self):
        self.user_id = int(config.get('import.user_id', 1))
        self._failed = set()  # not tried again until the next restart
        self._stop = threading.Event()

    @property
    def enabled(self) -> bool:
        return (str(config.get('ezbookkeeping.auto_link', 'false')).lower() == 'true'
                and EzBookkeepingClient.enabled_for(self.user_id))

    def start(self):
        if self.enabled:
            threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception as e:
                logger.error('Automatic linking failed: %s', e)
            self._stop.wait(INTERVAL)

    def poll(self) -> int:
        """Link clear matches among documents added since the first run"""
        db = get_db()
        try:
            now = datetime.utcnow()
            state = db.get(AppState, STATE_KEY)
            if not state:
                # Older documents are left for the user to decide
                db.add(AppState(key=STATE_KEY, value=now.isoformat()))
                db.commit()
                return 0
            pending = {d.id: d for d in db.query(Document).filter(
                Document.user_id == self.user_id, Document.ezbookkeeping_id.is_(None), Document.bill_value > 0,
                Document.created_at >= datetime.fromisoformat(state.value), Document.created_at <= now - GRACE)
                if d.id not in self._failed}
            if not pending:
                return 0
            client = EzBookkeepingClient()
            passwords = DocumentProcessor._user_passwords(self.user_id) + config.get('pdf.decrypt_passwords', [])
            linked = 0
            for row in bulk_match.preview_for(db, self.user_id, client)['clear']:
                document = pending.get(row['id'])
                if not document:
                    continue
                expense = row['expenses'][0]
                try:
                    client.attach(expense, document, passwords)
                except Exception as e:
                    logger.error('Document %s could not be attached: %s', document.id, e)
                    self._failed.add(document.id)
                    continue
                document.link_expense(expense['id'], date.fromisoformat(expense['date']))
                db.commit()
                linked += 1
                logger.info('Document %s linked to its ezBookkeeping expense', document.id)
            return linked
        finally:
            db.close()
