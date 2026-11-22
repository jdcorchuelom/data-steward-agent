"""Genera el hash bcrypt para DOCENTE_PASS_HASH sin dejar la clave en el historial.

Uso:  python scripts/hash_password.py            (pide la clave sin eco)
"""

import getpass

import bcrypt

pw = getpass.getpass("Clave del docente: ")
print(bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=12)).decode())
