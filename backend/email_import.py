"""Import bill attachments from an IMAP folder. The mailbox is opened read-only."""
import email
import email.policy
import imaplib
import logging
import os
import tempfile
import threading
from email.utils import parseaddr
from typing import Optional

from backend.config import config
from backend.database import AppState, get_db
from backend.document_processor import DocumentProcessor

logger = logging.getLogger(__name__)

# Images in mail are mostly logos and signatures
ATTACHMENT_EXTENSIONS = {'.pdf', '.docx'}


class EmailImportService:
    def __init__(self, processor: DocumentProcessor):
        self.processor = processor
        self.host = config.get('email.host')
        self.username = config.get('email.username')
        self.password = config.get('email.password')
        self.folder = config.get('email.folder', 'INBOX')
        self.interval = max(1, int(config.get('email.interval_minutes', 15))) * 60
        self.user_id = int(config.get('import.user_id', 1))
        self.senders = [s.strip().lower() for s in str(config.get('email.senders') or '').split(',') if s.strip()]
        self._stop = threading.Event()

    @property
    def enabled(self) -> bool:
        return bool(self.host and self.username and self.password)

    def start(self):
        if not self.enabled:
            logger.info('Email import is not configured')
            return
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception as e:
                logger.error('Email import failed: %s', e)
            self._stop.wait(self.interval)

    def _state(self, value: Optional[str] = None) -> Optional[str]:
        key = f'email:{self.username}:{self.folder}'
        db = get_db()
        try:
            row = db.get(AppState, key)
            if value is not None:
                db.merge(AppState(key=key, value=value))
                db.commit()
                return value
            return row.value if row else None
        finally:
            db.close()

    def _allowed(self, sender: str) -> bool:
        address = parseaddr(sender)[1].lower()
        return not self.senders or any(
            address == s or address.endswith('@' + s.lstrip('@')) or address.endswith('.' + s.lstrip('@'))
            for s in self.senders)

    def poll(self) -> int:
        """Import attachments of messages that arrived since the last poll"""
        imported = 0
        with imaplib.IMAP4_SSL(self.host, int(config.get('email.port', 993)), timeout=30) as mailbox:
            mailbox.login(self.username, self.password)
            status, _ = mailbox.select('"' + self.folder.replace('"', '') + '"', readonly=True)
            if status != 'OK':
                raise RuntimeError(f'mail folder {self.folder} cannot be opened')
            validity = mailbox.response('UIDVALIDITY')[1][0].decode()
            uids = [int(u) for u in mailbox.uid('SEARCH', None, 'ALL')[1][0].split()]
            known_validity, _, last = (self._state() or '').partition(':')
            if known_validity != validity:
                # First run (or a rebuilt folder): start from now, do not import years of mail
                self._state(f'{validity}:{max(uids, default=0)}')
                return 0
            for uid in sorted(u for u in uids if u > int(last)):
                raw = mailbox.uid('FETCH', str(uid), '(BODY.PEEK[])')[1]
                if raw and isinstance(raw[0], tuple):
                    imported += self._import_message(raw[0][1])
                self._state(f'{validity}:{uid}')
        return imported

    def _import_message(self, raw: bytes) -> int:
        message = email.message_from_bytes(raw, policy=email.policy.default)
        if not self._allowed(str(message.get('From', ''))):
            return 0
        imported = 0
        for part in message.walk():
            name = os.path.basename((part.get_filename() or '').replace('\\', '/'))
            ext = os.path.splitext(name)[1].lower()
            content = part.get_payload(decode=True) if ext in ATTACHMENT_EXTENSIONS else None
            if not content or len(content) > config.get('storage.max_file_size', 52428800):
                continue
            with tempfile.NamedTemporaryFile(suffix=ext) as f:
                f.write(content)
                f.flush()
                result = self.processor.process_file(f.name, self.user_id, name, source='email')
            if result['success']:
                imported += 1
            elif 'duplicate_of' not in result:
                logger.error('Email attachment import failed: %s', result.get('error'))
        return imported
