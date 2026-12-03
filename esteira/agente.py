"""Agente que lê o pedido em texto livre e devolve só dados estruturados (sem acesso, sem ferramentas)."""
import logging
import os
from typing import Literal, Optional

from google.adk.agents import LlmAgent
from google.adk.models import Gemini
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import BaseModel

# Teto de ~300 s por chamada: 10 tentativas para 429/5xx, espera 2+4+8+15x6 = 104 s (jitter do genai <= 1 s por
# espera, ~107 s) e 18 s por tentativa (pior caso: 10 x 18 + 107 = 287 s, dentro de 293 s <= 300 s).
# Pior caso de um POST: até 30 s de repetições por saída fora do JSON (só após resposta 200) + 293 s da última
# chamada = 323 s, dentro do teto de 330 s.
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
        "Em desligamento só pessoa é obrigatória. Não decida acessos. Responda só com o objeto JSON, sem texto "
        "antes ou depois.\n"
        f"Pedido original:\n{texto}\n" + (f"Perguntas e respostas anteriores:\n{hist}\n" if hist else "")
    )


def _instrucao(ctx):
    s = ctx.state
    return montar_instrucao(s["texto"], s["catalogo"], s.get("historico", []))


_PEDIDO_FIXO = "Devolva só o objeto JSON do pedido descrito nas instruções, sem nenhum texto antes ou depois."


def _fixar_conteudo(callback_context, llm_request):
    """Conteúdo do usuário fixo: o pedido e o histórico já vão na instrução, e a resposta do RH do turno
    (function_response sem chamada correspondente) é descartada pelo ADK, deixando o modelo sem pedido claro."""
    llm_request.contents = [types.Content(role="user", parts=[types.Part(text=_PEDIDO_FIXO)])]


def _json_valido(texto):
    try:
        Pedido.model_validate_json(texto)
        return True
    except ValueError:
        return False


def _limpar_saida(callback_context, llm_response):
    """Tira prosa e cerca de código em volta do JSON antes de o ADK validar contra o schema.
    Sem JSON válido devolve '{}' (a extração vazia vira repetição ou pergunta ao RH no nó conferir)."""
    partes = llm_response.content.parts if llm_response.content and llm_response.content.parts else []
    texto = "".join(p.text for p in partes if p.text and not p.thought).strip()
    if _json_valido(texto):
        callback_context.state["saida_invalida"] = None
        return None
    i, f = texto.find("{"), texto.rfind("}")
    if i != -1 and f > i and _json_valido(texto[i : f + 1]):
        callback_context.state["saida_invalida"] = None
        texto = texto[i : f + 1]
    else:
        callback_context.state["saida_invalida"] = texto[:200]
        texto = "{}"
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=texto)]))


def criar_agente(modelo=None):
    modelo = modelo or os.environ["GEMINI_MODEL"]
    return LlmAgent(
        name="extrair",
        model=Gemini(model=modelo, retry_options=RETRY),
        instruction=_instrucao,
        output_schema=Pedido,
        output_key="extracao",
        before_model_callback=_fixar_conteudo,
        after_model_callback=_limpar_saida,
        generate_content_config=types.GenerateContentConfig(http_options=types.HttpOptions(timeout=18_000)),
    )
