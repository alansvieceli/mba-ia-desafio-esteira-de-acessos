"""Cliente HTTP dos sistemas simulados: provisionamento idempotente com retentativa."""
import asyncio

import httpx

from esteira import politica, trilha

BASE = "http://127.0.0.1:8100"
MAX_TENTATIVAS = 10
TETO_ESPERA = 8.0


async def _chamar(pedido_id, metodo, caminho, *, ok=(), pular=None, **kw):
    """Uma chamada com backoff (0,5 s, 1 s, 2 s... teto 8 s) em 5xx, timeout e erro de conexão.

    `ok` lista 4xx tratados como sucesso. `pular` (async, recebe o cliente) roda antes de
    cada tentativa e, se devolver True, dispensa a escrita (reconciliação).
    Cada tentativa vai para a trilha.
    """
    async with httpx.AsyncClient(base_url=BASE, timeout=10) as cli:
        for tentativa in range(1, MAX_TENTATIVAS + 1):
            try:
                if pular is not None and await pular(cli):
                    status = "ja_existia"
                else:
                    r = await cli.request(metodo, caminho, **kw)
                    status = r.status_code
            except httpx.HTTPError as erro:
                status = type(erro).__name__
            trilha.registrar(pedido_id, "sistema", {
                "metodo": metodo, "recurso": caminho, "status": status, "tentativa": tentativa})
            if status == "ja_existia" or (isinstance(status, int) and (status < 300 or status in ok)):
                return status
            if isinstance(status, int) and status < 500:
                raise RuntimeError(f"{metodo} {caminho} recusado com {status}")
            if tentativa < MAX_TENTATIVAS:
                await asyncio.sleep(min(0.5 * 2 ** (tentativa - 1), TETO_ESPERA))
    raise RuntimeError(f"{metodo} {caminho} sem sucesso após {MAX_TENTATIVAS} tentativas")


async def criar(pedido_id, sistema, email, recursos):
    """Cria os recursos de um sistema, em sequência. Devolve itens "<sistema>:<recurso>"."""
    itens = []
    for recurso in recursos:
        if sistema == "email":
            recurso = email  # acessos() devolve o marcador "email"; na trilha vai o endereço real
            await _chamar(pedido_id, "POST", "/email/contas", ok=(409,), json={"email": email})
        elif sistema == "github":
            await _chamar(pedido_id, "PUT", f"/github/times/{recurso}/membros/{email}")
        elif sistema == "chat":
            await _chamar(pedido_id, "POST", f"/chat/canais/{recurso}/membros",
                          json={"email": email}, headers={"Idempotency-Key": f"{email}:{recurso}"})
        elif sistema == "nuvem":
            async def ja_tem(cli, papel=recurso):
                r = await cli.get("/nuvem/papeis", params={"email": email})
                r.raise_for_status()
                return any(a["papel"] == papel for a in r.json()["atribuicoes"])

            await _chamar(pedido_id, "POST", "/nuvem/papeis", pular=ja_tem,
                          json={"email": email, "papel": recurso})
        else:
            raise ValueError(f"sistema desconhecido: {sistema}")
        itens.append(f"{sistema}:{recurso}")
    return itens


async def revogar(pedido_id, sistema, email):
    """Remove da pessoa tudo o que há num sistema, sempre filtrado pelo e-mail dela."""
    if sistema == "email":
        await _chamar(pedido_id, "DELETE", f"/email/contas/{email}", ok=(404,))
    elif sistema in ("github", "chat"):
        for recurso in politica.universo_revogacao()[sistema]:
            caminho = {"github": "/github/times/{}/membros/{}", "chat": "/chat/canais/{}/membros/{}"}[sistema]
            await _chamar(pedido_id, "DELETE", caminho.format(recurso, email), ok=(404,))
    elif sistema == "nuvem":
        ids = []

        async def listar(cli):
            r = await cli.get("/nuvem/papeis", params={"email": email})
            r.raise_for_status()
            ids[:] = [a["id"] for a in r.json()["atribuicoes"]]
            return True  # só leitura: nada a escrever

        await _chamar(pedido_id, "GET", "/nuvem/papeis", pular=listar)
        for id_ in ids:
            await _chamar(pedido_id, "DELETE", f"/nuvem/papeis/{id_}", ok=(404,))
    else:
        raise ValueError(f"sistema desconhecido: {sistema}")
