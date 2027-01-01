"""Isolated credential-store stand-in for subprocess tests."""
import os
import sqlite3
import sys

if sys.platform == 'darwin':
    from keyring.backends.macOS import Keyring as OSKeyring
elif sys.platform.startswith('linux'):
    from keyring.backends.SecretService import Keyring as OSKeyring
else:
    from keyring.backends.Windows import WinVaultKeyring as OSKeyring


class TestKeyring(OSKeyring):
    priority = 100

    def database(self):
        db = sqlite3.connect(os.environ['KT_TEST_KEYRING'], timeout=8)
        db.execute('CREATE TABLE IF NOT EXISTS keys (service TEXT, name TEXT, value TEXT, PRIMARY KEY(service,name))')
        return db

    def get_password(self, service, username):
        with self.database() as db:
            row = db.execute('SELECT value FROM keys WHERE service=? AND name=?', (service, username)).fetchone()
            return row[0] if row else None

    def set_password(self, service, username, password):
        with self.database() as db:
            db.execute('INSERT OR REPLACE INTO keys VALUES(?,?,?)', (service, username, password))

    def delete_password(self, service, username):
        with self.database() as db:
            db.execute('DELETE FROM keys WHERE service=? AND name=?', (service, username))
