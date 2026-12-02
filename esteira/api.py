"""API HTTP da esteira: abre pedidos, consulta o pedido e a trilha."""
import traceback
import uuid
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types
from pydantic import BaseModel

from esteira import trilha
from esteira.workflow import criar_workflow

_DB = Path(__file__).resolve().parent.parent / "var" / "esteira.db"
_USUARIO = "rh"
_CAMPOS = ("tipo", "pessoa", "time", "cargo", "nivel")

_DB.parent.mkdir(parents=True, exist_ok=True)
_sessoes = DatabaseSessionService(f"sqlite+aiosqlite:///{_DB.as_posix()}")
_runner = Runner(app_name="esteira", node=criar_workflow(), session_service=_sessoes, auto_create_session=True)

app = FastAPI(title="Esteira de acessos")


class NovoPedido(BaseModel):
    texto: str


def _nao_existe():
    return JSONResponse({"erro": "pedido não encontrado"}, status_code=404)


def _pendencia(evento):
    """Pendência a partir do evento de pausa do workflow (RequestInput)."""
    ids = evento.long_running_tool_ids or set()
    for p in evento.content.parts if evento.content else []:
        fc = p.function_call
        if fc and fc.id in ids:
            args = fc.args or {}
            payload = args.get("payload") or {}
            pend = {"id": fc.id, "tipo": payload.get("tipo", "dado_faltante"), "mensagem": args.get("message", "")}
            if pend["tipo"] == "aprovacao":
                pend.update(gestor=payload.get("gestor"), acessos=payload.get("acessos"))
            return pend
    return None


async def executar(pedido_id, mensagem):
    """Roda o workflow até concluir ou pausar, grava o objeto do contrato e o devolve."""
    pendencia, saida = None, None
    try:
        # o evento de pausa vem antes do fim do stream: consumir tudo
        async for ev in _runner.run_async(user_id=_USUARIO, session_id=pedido_id, new_message=mensagem):
            if ev.long_running_tool_ids:
                pendencia = _pendencia(ev) or pendencia
            elif isinstance(ev.output, dict) and "situacao" in ev.output:
                saida = ev.output
        sessao = await _sessoes.get_session(app_name="esteira", user_id=_USUARIO, session_id=pedido_id)
        pedido = {c: ((sessao.state.get("pedido") or sessao.state.get("extracao") or {}).get(c)) for c in _CAMPOS}
        acessos = {"criados": [], "revogados": []}
        if saida:
            acessos["criados"] = saida.get("criados", [])
            acessos["revogados"] = saida.get("revogados", [])
        situacao = "aguardando_resposta" if pendencia else "concluido"
    except Exception:
        trilha.registrar(pedido_id, "falha", {"erro": traceback.format_exc(limit=-3)})
        ant = trilha.ler_pedido(pedido_id)
        corpo = ant[0] if ant else {"pedido": {c: None for c in _CAMPOS}, "acessos": {"criados": [], "revogados": []}}
        pedido, acessos, situacao, pendencia = corpo["pedido"], corpo["acessos"], "falhou", None
    objeto = {"pedido_id": pedido_id, "situacao": situacao, "pendencia": pendencia, "pedido": pedido, "acessos": acessos}
    trilha.salvar_pedido(pedido_id, objeto, pendencia["id"] if pendencia else None)
    return objeto


@app.post("/pedidos", status_code=201)
async def abrir(corpo: NovoPedido):
    pedido_id = uuid.uuid4().hex
    trilha.registrar(pedido_id, "pedido_recebido", {"texto": corpo.texto})
    return await executar(pedido_id, types.Content(role="user", parts=[types.Part(text=corpo.texto)]))


@app.get("/pedidos/{pedido_id}")
async def consultar(pedido_id: str):
    r = trilha.ler_pedido(pedido_id)
    return _nao_existe() if r is None else r[0]


@app.get("/pedidos/{pedido_id}/trilha")
async def ver_trilha(pedido_id: str):
    return trilha.listar(pedido_id) if trilha.ler_pedido(pedido_id) else _nao_existe()
