"""目录内容监听：与 API/定时同步共用幂等逻辑，关闭时等待线程退出。"""
from __future__ import annotations
import hashlib
import logging
from threading import Event, Thread
from config import INBOX_DIR, KB_WATCH_INTERVAL_SEC

class InboxWatcher:
    def __init__(self, callback):
        self.callback = callback
        self.stop_event = Event()
        self.thread = None

    def fingerprint(self):
        from config import KB_USE_AUTHORITY, AUTHORITY_SEEDS
        paths = list(INBOX_DIR.glob("*.html")) + list(INBOX_DIR.glob("*.source.json"))
        if KB_USE_AUTHORITY:
            paths.append(AUTHORITY_SEEDS)
        return tuple((str(p), hashlib.sha256(p.read_bytes()).hexdigest())
                     for p in sorted(paths) if p.is_file())

    def start(self):
        self.thread = Thread(target=self._run, name="kb-inbox", daemon=True)
        self.thread.start()

    def _run(self):
        previous = None
        while not self.stop_event.is_set():
            try:
                current = self.fingerprint()
                if current != previous:
                    result = self.callback("watcher")
                    # 失败时保留上轮指纹，下次轮询自动重试。
                    if not result.get("error") and not result.get("failed", 0):
                        previous = current
            except Exception as exc:
                logging.getLogger("kb_sync").error("watcher failed: %s", type(exc).__name__)
            self.stop_event.wait(KB_WATCH_INTERVAL_SEC)

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)
