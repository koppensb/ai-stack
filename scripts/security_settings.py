"""Installer security checks. Never print credential values."""
import hashlib
import secrets
import sqlite3

# Non-secret fingerprints preserve rejection/migration of historical examples.
# No usable example credential is stored in this source file.
LEGACY_PLACEHOLDER_SHA256 = frozenset({
    '057ba03d6c44104863dc7361fe4578965d1887360f90a0895882e58a6248fc86',
    '41bdbd2bcccb6fe15c90a0ca5957fa5277e47408e045547a85f74eda01f5bb1f',
    '5e884898da28047151d0e56f8dc6292773603d0d6aabbdd62a11ef721d1542d8',
    '8c6976e5b5410415bde908bd4dee15dfb167a9c873fc4bb8a81f6f2ab448a918',
    'ac07b833641478a1f96a332edb53091cd30eea96225054210aa625be8e3f7221',
    'b30f8e9814e36564c37e7f8c64f075bd559dbae81abb335642625327dd519357',
    'ca612e3566fdfd7cf7efe2b1c9349f461158d07cb78a3750e5c5be686aa8ebdc',
    'f3c3964ca854e172366f81d8bdb327da487c2f8a15f954b116e28961dd6585c0',
})


def is_placeholder(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest() in LEGACY_PLACEHOLDER_SHA256


def strong_secret(name, value, minimum=32):
    if len(value) < minimum or is_placeholder(value) or len(set(value)) < 8:
        raise ValueError(f"{name} is too short, repetitive or a known example; use a random secret")
    if any(c in value for c in "\n\r\x00'"):
        raise ValueError(f"{name} contains unsupported characters")
    return value


def select_paiton_key(*sources):
    """Reconcile both generations of dotenv and file secrets before writing either."""
    keys = {value for value in sources if value and not is_placeholder(value)}
    if len(keys) > 1:
        raise ValueError("Conflicting Paiton API keys in .env or secret files. Synchronize them before upgrading.")
    key = strong_secret("PAITON_API_KEY", keys.pop() if keys else secrets.token_hex(32))
    if ";" in key or not key.isascii() or not key.isprintable() or key.strip() != key:
        raise ValueError("PAITON_API_KEY must be printable ASCII without semicolons or surrounding whitespace")
    return key


def grafana_key(root, configured):
    if configured:
        return strong_secret("GRAFANA_SECRET_KEY", configured)
    db = root / "data/grafana/grafana.db"
    if db.exists():
        # Never assume that a populated database can tolerate a new encryption key.
        # Inspect read-only. Refuse unknown secret stores rather than destroy data.
        with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as con:
            for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                quoted = '"' + table.replace('"', '""') + '"'
                columns = [row[1] for row in con.execute(f"PRAGMA table_info({quoted})")]
                if any(word in table.lower() for word in ("secret", "data_keys", "encrypted")):
                    if con.execute(f"SELECT 1 FROM {quoted} LIMIT 1").fetchone():
                        raise ValueError("Existing Grafana database contains encryption material. Retain/migrate its original secret_key before setting GRAFANA_SECRET_KEY; no credentials have been changed")
                for column in columns:
                    if any(word in column.lower() for word in ("secure", "encrypted")) or (table in ("data_source", "alert_notification") and "password" in column.lower()):
                        col = '"' + column.replace('"', '""') + '"'
                        if con.execute(f"SELECT 1 FROM {quoted} WHERE {col} IS NOT NULL AND CAST({col} AS TEXT) NOT IN ('', '{{}}', 'null') LIMIT 1").fetchone():
                            raise ValueError("Existing Grafana database contains encrypted settings. Migrate its original secret_key before setting GRAFANA_SECRET_KEY; no credentials have been changed")
    return secrets.token_hex(32)
