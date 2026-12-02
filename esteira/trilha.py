"""Trilha de auditoria e pedidos persistentes em SQLite (var/esteira.db)."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

_CAMINHO = Path(__file__).resolve().parent.parent / "var" / "esteira.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pedidos(pedido_id TEXT PRIMARY KEY, objeto TEXT NOT NULL, pendencia_id TEXT);
CREATE TABLE IF NOT EXISTS trilha(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, pedido_id TEXT NOT NULL,
  horario TEXT NOT NULL, etapa TEXT NOT NULL, detalhe TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_trilha_pedido ON trilha(pedido_id, seq);
"""


def _abrir():
    # uma conexão por operação; timeout espera o lock de escritas concorrentes dos ramos
    _CAMINHO.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(_CAMINHO, timeout=30)
    con.executescript(_SCHEMA)
    return con


def registrar(pedido_id, etapa, detalhe=None):
    agora = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    with closing(_abrir()) as con, con:
        con.execute(
            "INSERT INTO trilha(pedido_id, horario, etapa, detalhe) VALUES (?,?,?,?)",
            (pedido_id, agora, etapa, json.dumps(detalhe, ensure_ascii=False)),
        )


def listar(pedido_id):
    with closing(_abrir()) as con:
        linhas = con.execute(
            "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id=? ORDER BY seq", (pedido_id,)
        ).fetchall()
    return [{"horario": h, "etapa": e, "detalhe": json.loads(d)} for h, e, d in linhas]


def salvar_pedido(pedido_id, objeto, pendencia_id=None):
    with closing(_abrir()) as con, con:
        con.execute(
            "INSERT INTO pedidos(pedido_id, objeto, pendencia_id) VALUES (?,?,?) "
            "ON CONFLICT(pedido_id) DO UPDATE SET objeto=excluded.objeto, pendencia_id=excluded.pendencia_id",
            (pedido_id, json.dumps(objeto, ensure_ascii=False), pendencia_id),
        )


def ler_pedido(pedido_id):
    """Devolve (objeto, pendencia_id) ou None se o pedido não existe."""
    with closing(_abrir()) as con:
        r = con.execute("SELECT objeto, pendencia_id FROM pedidos WHERE pedido_id=?", (pedido_id,)).fetchone()
    return None if r is None else (json.loads(r[0]), r[1])


if __name__ == "__main__":
    import tempfile
    from esteira import politica

    _CAMINHO = Path(tempfile.mkdtemp()) / "sub" / "t.db"
    # o marcador "email" de acessos() deve virar o endereço real antes de ir para a trilha
    addr = politica.email("Renata Duarte")
    itens = [f"{s}:{r}" if s != "email" else f"email:{addr}"
             for s, rs in politica.acessos("pagamentos", "junior").items() for r in rs]
    registrar("p", "sistema", {"itens": itens})
    registrar("p", "fim")
    registrar("q", "outro")
    l = listar("p")
    assert [x["etapa"] for x in l] == ["sistema", "fim"] and l[0]["horario"]
    assert f"email:{addr}" in l[0]["detalhe"]["itens"] and "email:email" not in l[0]["detalhe"]["itens"]
    assert ler_pedido("p") is None
    salvar_pedido("p", {"tipo": "admissao"}, "pend1")
    salvar_pedido("p", {"tipo": "admissao", "x": 1}, None)
    assert ler_pedido("p") == ({"tipo": "admissao", "x": 1}, None)
    print("ok")
