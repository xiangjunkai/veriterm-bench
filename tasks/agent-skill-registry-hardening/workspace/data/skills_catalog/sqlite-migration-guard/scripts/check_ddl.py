import sqlite3

def check_pragma(sql: str) -> bool:
    return 'foreign_key_check' in sql.lower()
