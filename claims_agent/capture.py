"""Offline test transport: writes Sentry envelopes to a JSON-lines file instead of sending them.

Used only when CLAIMS_CAPTURE_FILE is set (tests/smoke runs without a Sentry account).
"""

from __future__ import annotations

import json
import os
import threading

from sentry_sdk.transport import Transport

_lock = threading.Lock()


class FileTransport(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.path = os.environ["CLAIMS_CAPTURE_FILE"]

    def capture_envelope(self, envelope):
        with _lock, open(self.path, "a", encoding="utf-8") as f:
            for item in envelope.items:
                try:
                    payload = item.payload.json
                except Exception:
                    payload = None
                f.write(json.dumps({"type": item.type, "payload": payload}, default=str) + "\n")

    def flush(self, timeout, callback=None):
        return None

    def kill(self):
        return None
