import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import migrate  # noqa: E402


class FakeConn:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.calls.append(sql)


def test_split_covers_all_objects():
    stmts = migrate.split_statements(migrate.SCHEMA.read_text(encoding="utf-8"))
    joined = "\n".join(stmts)
    assert stmts[0].startswith("CREATE EXTENSION")
    for t in ("solicitudes", "propuestas_tags", "auditoria", "historial", "feedback", "tickets"):
        assert f"CREATE TABLE IF NOT EXISTS {t}" in joined
    assert all("--" not in s for s in stmts)
    assert all(s.upper().split()[0] == "CREATE" for s in stmts)  # todo con IF NOT EXISTS => idempotente
    assert all("IF NOT EXISTS" in s for s in stmts)


def test_migrate_runs_each_statement_in_one_connection():
    conn = FakeConn()
    n = migrate.migrate("postgresql://x", migrate.SCHEMA.read_text(encoding="utf-8"), connect=lambda url: conn)
    assert n == len(conn.calls) - 1  # +1 por el advisory lock
    assert "pg_advisory_xact_lock" in conn.calls[0]


def test_missing_url_returns_2(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert migrate.main([]) == 2
