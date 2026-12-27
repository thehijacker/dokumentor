import hashlib
import json
import logging
import os
import shutil
import uuid
from datetime import date, datetime
from typing import Dict, List, Optional

from backend.ai_processor import AIProcessor
from backend.config import config
from backend.database import Document, User, get_db
from backend.ocr_processor import OCRProcessor

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {'.pdf', '.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp', '.docx'}


def _parse_date(value) -> Optional[date]:
    return date.fromisoformat(value) if value else None


class DocumentProcessor:
    """Main document processing orchestrator, shared by uploads, the watch folder and email"""

    def __init__(self):
        self.documents_path = config.get('storage.documents_path', './documents')
        os.makedirs(self.documents_path, exist_ok=True)

    def _get_ai_processor(self, user_id: int) -> AIProcessor:
        return AIProcessor(user_id=user_id)

    @staticmethod
    def _user_passwords(user_id: int) -> List[str]:
        db = get_db()
        try:
            user = db.get(User, user_id)
            passwords = json.loads(user.pdf_passwords) if user and user.pdf_passwords else []
            return passwords if isinstance(passwords, list) else []
        except ValueError:
            return []
        finally:
            db.close()

    def process_file(self, file_path: str, user_id: int, original_filename: Optional[str] = None,
                     ai_model: Optional[str] = None, source: str = 'upload') -> Dict:
        """Import one file. Failures return success=False; duplicates also set duplicate_of."""
        original_filename = original_filename or os.path.basename(file_path)
        try:
            with open(file_path, 'rb') as f:
                file_hash = hashlib.sha256(f.read()).hexdigest()

            db = get_db()
            try:
                existing = db.query(Document).filter_by(user_id=user_id, file_hash=file_hash).first()
                if existing:
                    return {'success': False, 'error': 'Duplicate file detected',
                            'duplicate_of': existing.id, 'original_filename': existing.original_filename}
            finally:
                db.close()

            ocr = OCRProcessor(user_passwords=self._user_passwords(user_id))
            ocr_text, ocr_confidence, ocr_language = ocr.process_file(file_path, original_filename)
            ai_result = self._get_ai_processor(user_id).categorize_document(ocr_text, original_filename, ai_model)

            ext = os.path.splitext(original_filename)[1].lower()
            stored_name = f'{uuid.uuid4()}{ext}'
            destination = os.path.join(self.documents_path, stored_name)
            shutil.copy2(file_path, destination)

            data = ai_result['extracted_data']
            db = get_db()
            try:
                document = Document(
                    user_id=user_id, filename=stored_name, original_filename=original_filename,
                    file_path=destination, file_type=ext[1:] or 'unknown',
                    file_size=os.path.getsize(destination), file_hash=file_hash,
                    ocr_text=ocr_text, ocr_language=ocr_language, ocr_confidence=ocr_confidence,
                    category_id=ai_result['category_id'], subcategory_id=ai_result['subcategory_id'],
                    ai_confidence=ai_result['confidence'], extracted_data=json.dumps(data),
                    bill_value=data.get('total'), document_date=_parse_date(data.get('document_date')),
                    due_date=_parse_date(data.get('due_date')), source=source,
                    is_processed=True, processed_at=datetime.utcnow())
                db.add(document)
                db.commit()
                document_id = document.id
            except Exception:
                os.remove(destination)
                raise
            finally:
                db.close()

            return {'success': True, 'document_id': document_id,
                    'category_id': ai_result['category_id'], 'subcategory_id': ai_result['subcategory_id'],
                    'confidence': ai_result['confidence']}
        except Exception as e:
            logger.exception('Processing failed for a document from %s', source)
            return {'success': False, 'error': str(e)}

    def reprocess_document(self, document_id: int, ai_model: Optional[str] = None) -> Dict:
        """Run OCR and extraction again, keeping everything the user set by hand"""
        db = get_db()
        try:
            document = db.get(Document, document_id)
            if not document:
                return {'success': False, 'error': 'Document not found'}

            ocr = OCRProcessor(user_passwords=self._user_passwords(document.user_id))
            # The user may have renamed the document, so take the type from the stored file
            document.ocr_text, document.ocr_confidence, document.ocr_language = ocr.process_file(
                document.file_path, document.filename)
            ai_result = self._get_ai_processor(document.user_id).categorize_document(
                document.ocr_text, document.original_filename, ai_model)
            data = ai_result['extracted_data']

            if not document.manually_categorized:
                document.category_id = ai_result['category_id']
                document.subcategory_id = ai_result['subcategory_id']
                document.ai_confidence = ai_result['confidence']
            found = {'bill_value': data.get('total'), 'document_date': _parse_date(data.get('document_date')),
                     'due_date': _parse_date(data.get('due_date'))}
            for field, value in found.items():
                if value is not None and not document.is_manual(field):
                    setattr(document, field, value)
            document.extracted_data = json.dumps(data)
            document.processed_at = datetime.utcnow()
            document.processing_error = None
            db.commit()
            return {'success': True, 'document_id': document_id, 'category_id': document.category_id,
                    'subcategory_id': document.subcategory_id, 'confidence': document.ai_confidence}
        except Exception as e:
            db.rollback()
            logger.exception('Reprocessing failed for document %s', document_id)
            return {'success': False, 'error': str(e)}
        finally:
            db.close()

    def delete_document(self, document_id: int) -> Dict:
        db = get_db()
        try:
            document = db.get(Document, document_id)
            if not document:
                return {'success': False, 'error': 'Document not found'}
            path = document.file_path
            db.delete(document)
            db.commit()
            if os.path.exists(path):
                os.remove(path)
            return {'success': True}
        except Exception as e:
            db.rollback()
            return {'success': False, 'error': str(e)}
        finally:
            db.close()
