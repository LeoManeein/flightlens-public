"""A friend's own SerpApi key, encrypted in their database file. The secret that opens it is FLIGHTLENS_KEY_ENCRYPTION_SECRET on the
server, never in a database, so a copied file or backup alone gives nothing away. The key is never sent back to a browser.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
from typing import TYPE_CHECKING

from cryptography.fernet import Fernet, InvalidToken

if TYPE_CHECKING:
    from flightlens.storage import Store

log = logging.getLogger(__name__)
SETTING = "serpapi_key"  # never exported or imported (settings.py)
LOOKS_LIKE_A_KEY = re.compile(r"[A-Za-z0-9]{20,200}")  # SerpApi doesn't document a format; this only catches wrong pastes


def _box() -> Fernet | None:
    secret = os.environ.get("FLIGHTLENS_KEY_ENCRYPTION_SECRET", "")
    if len(secret) < 32:
        return None
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def can_save() -> bool:
    return _box() is not None


def save(store: Store, key: str) -> None:
    box = _box()
    if box is None:
        raise RuntimeError("FLIGHTLENS_KEY_ENCRYPTION_SECRET is not set, or shorter than 32 characters")
    store.put_setting(SETTING, box.encrypt(key.encode()).decode())


def load(store: Store) -> str:
    """The saved key, or "" if there is none or this server can't open it; the friend is then asked for it again."""
    saved, box = store.get_setting(SETTING), _box()
    if not saved or box is None:
        return ""
    try:
        return box.decrypt(saved.encode()).decode()
    except InvalidToken:
        log.warning("a saved SerpApi key can't be opened with this server's FLIGHTLENS_KEY_ENCRYPTION_SECRET")
        return ""


def forget(store: Store) -> None:
    with store.db:
        store.db.execute("DELETE FROM settings WHERE key IN (?, 'provider_usage')", (SETTING,))
