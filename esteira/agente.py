"""Agente que lê o pedido em texto livre e devolve só dados estruturados (sem acesso, sem ferramentas)."""
import logging
import os
from typing import Literal, Optional

from google.adk.agents import LlmAgent
from google.adk.models import Gemini
from google.genai import types
from pydantic import BaseModel

# Teto de ~300 s por chamada: 10 tentativas para 429/5xx, espera 2+4+8+15x6 = 104 s (jitter do genai <= 1 s por
# espera, ~107 s) e 18 s por tentativa (pior caso: 10 x 18 + 107 = 287 s, dentro de 293 s <= 300 s).
RETRY = types.HttpRetryOptions(
    attempts=10, initial_delay=2, max_delay=15, exp_base=2, http_status_codes=[429, 500, 503, 504]
)
# O genai loga cada retentativa neste logger (sem handler por padrão): manda para o stderr da API.
_log = logging.getLogger("google_genai._api_client")
_log.setLevel(logging.INFO)
if not _log.handlers:
    _log.addHandler(logging.StreamHandler())


class Pedido(BaseModel):
    """Pedido extraído do texto. Sem campo de acesso: quem decide acesso é a política em código."""

    tipo: Optional[Literal["admissao", "desligamento"]] = None
    pessoa: Optional[str] = None
    time: Optional[str] = None
    cargo: Optional[str] = None
    nivel: Optional[str] = None


def montar_instrucao(texto, catalogo, historico):
    times = "\n".join(f"- {t['id']}: {t['nome']}" for t in catalogo["times"])
    cargos = "\n".join(f"- {c['id']}: {c['nome']}" for c in catalogo["cargos"])
    hist = "\n".join(f"Pergunta do RH: {h['pergunta']}\nResposta: {h['resposta']}" for h in historico)
    return (
        "Você lê pedidos de RH da Nimbus e extrai: tipo (admissao ou desligamento), pessoa (nome completo), "
        "time, cargo e nivel.\n"
        f"Times válidos (id: nome):\n{times}\nCargos válidos (id: nome):\n{cargos}\n"
        f"Níveis válidos: {', '.join(catalogo['niveis'])}\n"
        "Regras: devolva sempre o id do catálogo, nunca o nome. Se o time, cargo ou nível não estiver no pedido "
        "ou não existir no catálogo, devolva null; nunca invente. Normalize feminino e acentos "
        "('plena' vira pleno, 'júnior' vira junior, 'engenheira de software' vira engenheiro-de-software). "
        "Em desligamento só pessoa é obrigatória. Não decida acessos.\n"
        f"Pedido original:\n{texto}\n" + (f"Perguntas e respostas anteriores:\n{hist}\n" if hist else "")
    )


def _instrucao(ctx):
    s = ctx.state
    return montar_instrucao(s["texto"], s["catalogo"], s.get("historico", []))


def criar_agente(modelo=None):
    modelo = modelo or os.environ["GEMINI_MODEL"]
    return LlmAgent(
        name="extrair",
        model=Gemini(model=modelo, retry_options=RETRY),
        instruction=_instrucao,
        output_schema=Pedido,
        output_key="extracao",
        generate_content_config=types.GenerateContentConfig(http_options=types.HttpOptions(timeout=18_000)),
    )
