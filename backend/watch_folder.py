import logging
import os
import threading
import time

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from backend.config import config
from backend.document_processor import SUPPORTED_EXTENSIONS, DocumentProcessor

logger = logging.getLogger(__name__)


def _wait_until_written(path: str, attempts: int = 60) -> bool:
    """True once the size stops changing (large scans can take a while to copy)"""
    previous = -1
    for _ in range(attempts):
        size = os.path.getsize(path)
        if size and size == previous:
            return True
        previous = size
        time.sleep(1)
    return False


def _unique_path(path: str) -> str:
    stem, ext = os.path.splitext(path)
    candidate, counter = path, 1
    while os.path.exists(candidate):
        candidate, counter = f'{stem}_{counter}{ext}', counter + 1
    return candidate


class DocumentWatcher(FileSystemEventHandler):
    """Import files dropped into the watch folder"""

    def __init__(self, processor: DocumentProcessor, user_id: int = 1):
        self.processor = processor
        self.user_id = user_id
        self._lock = threading.Lock()

    def on_created(self, event):
        if not event.is_directory:
            self.import_file(event.src_path)

    def on_moved(self, event):
        # Many programs write a temporary file and rename it when finished
        if not event.is_directory:
            self.import_file(event.dest_path)

    def import_file(self, path: str):
        if os.path.splitext(path)[1].lower() not in SUPPORTED_EXTENSIONS:
            return
        with self._lock:
            try:
                if not os.path.exists(path) or not _wait_until_written(path):
                    return
                result = self.processor.process_file(path, self.user_id, source='watch')
                if result['success'] or 'duplicate_of' in result:
                    self._finish(path)
                else:
                    logger.error('Watch folder import failed: %s', result.get('error'))
            except Exception:
                logger.exception('Watch folder import failed')

    @staticmethod
    def _finish(path: str):
        if config.get('watch_folder.delete_after_processing', False):
            os.remove(path)
        elif config.get('watch_folder.move_to_archive', False):
            archive = os.path.join(os.path.dirname(path), 'archive')
            os.makedirs(archive, exist_ok=True)
            os.rename(path, _unique_path(os.path.join(archive, os.path.basename(path))))


class WatchFolderService:
    """Service to monitor watch folder"""

    def __init__(self):
        self.observer = None
        self.watch_folder = config.get('storage.watch_folder', './watch_folder')
        self.enabled = config.get('watch_folder.enabled', True)

    def start(self, processor: DocumentProcessor):
        if not self.enabled:
            logger.info('Watch folder is disabled')
            return
        os.makedirs(self.watch_folder, exist_ok=True)
        handler = DocumentWatcher(processor, int(config.get('import.user_id', 1)))
        self.observer = Observer()
        self.observer.schedule(handler, self.watch_folder, recursive=False)
        self.observer.start()
        # Pick up files that arrived while the app was not running
        waiting = [entry.path for entry in os.scandir(self.watch_folder) if entry.is_file()]
        threading.Thread(target=lambda: [handler.import_file(p) for p in waiting], daemon=True).start()
        logger.info('Watching folder %s', self.watch_folder)

    def stop(self):
        if self.observer:
            self.observer.stop()
            self.observer.join()
