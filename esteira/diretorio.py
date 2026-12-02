"""Cliente do diretório da empresa, consultado só pelo servidor MCP."""

import json
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL = "http://127.0.0.1:8765/mcp"


async def _chamar(ferramenta: str, argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
    # Uma sessão por chamada: sem estado global, seguro para ramos concorrentes.
    async with streamablehttp_client(URL) as (leitura, escrita, _):
        async with ClientSession(leitura, escrita) as sessao:
            await sessao.initialize()
            r = await sessao.call_tool(ferramenta, argumentos or {})
    if r.isError:
        raise RuntimeError(f"{ferramenta}: {r.content[0].text if r.content else 'erro'}")
    if r.structuredContent is not None:
        return r.structuredContent
    return json.loads(r.content[0].text)


async def listar_times() -> dict[str, Any]:
    return await _chamar("listar_times")


async def consultar_time(nome_ou_id: str) -> dict[str, Any]:
    return await _chamar("consultar_time", {"nome_ou_id": nome_ou_id})


async def listar_cargos() -> dict[str, Any]:
    return await _chamar("listar_cargos")


async def consultar_colaborador(nome_ou_email: str) -> dict[str, Any]:
    return await _chamar("consultar_colaborador", {"nome_ou_email": nome_ou_email})
