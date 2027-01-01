"""Encrypt incomplete input with per-record keys in the OS credential store."""
import sys

import keyring
from cryptography.fernet import Fernet

MAGIC = b'KTP1'
SERVICE = 'KaryaTrail partial input v1'


def store():
    try:
        if sys.platform == 'darwin':
            from keyring.backends.macOS import Keyring
        elif sys.platform.startswith('linux'):
            from keyring.backends.SecretService import Keyring
        elif sys.platform == 'win32':
            from keyring.backends.Windows import WinVaultKeyring as Keyring
        else:
            raise ValueError('This platform has no supported credential store.')
        backend = keyring.get_keyring()
        if not isinstance(backend, Keyring):
            raise ValueError('A supported operating-system credential store is required.')
        return backend
    except (ImportError, RuntimeError) as error:
        raise ValueError('The credential store is unavailable.') from error


def create(ident):
    try:
        backend = store()
        key = Fernet.generate_key()
        backend.set_password(SERVICE, ident, key.decode('ascii'))
        if backend.get_password(SERVICE, ident) != key.decode('ascii'):
            raise ValueError('The credential store could not verify the recovery key.')
        return Fernet(key)
    except Exception as error:
        raise ValueError('Could not secure the partial task in the credential store.') from error


def decrypt(ident, data):
    try:
        if not data.startswith(MAGIC):
            raise ValueError('Invalid recovery record.')
        key = store().get_password(SERVICE, ident)
        if not key:
            raise ValueError('Recovery key missing.')
        return Fernet(key.encode('ascii')).decrypt(data[len(MAGIC):])
    except Exception as error:
        raise ValueError('Could not unlock the partial task. Check the credential store.') from error


def retire(journal, ident):
    try:
        backend = store()
        if backend.get_password(SERVICE, ident) is not None:
            try:
                backend.delete_password(SERVICE, ident)
            except keyring.errors.PasswordDeleteError:
                if backend.get_password(SERVICE, ident) is not None:
                    raise
        if backend.get_password(SERVICE, ident) is not None:
            raise ValueError('Recovery key remains.')
    except Exception as error:
        raise ValueError('Could not remove the partial task key from the credential store.') from error
    with journal.db() as db:
        db.execute('DELETE FROM partial_key_cleanup WHERE id=?', (ident,))


def drain(journal):
    with journal.db() as db:
        keys = [r[0] for r in db.execute('SELECT id FROM partial_key_cleanup')]
    for ident in keys:
        retire(journal, ident)
