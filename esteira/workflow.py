"""Workflow: extrair -> conferir (código + MCP) -> perguntar ao RH até o pedido ficar completo."""
import time
import uuid

from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import START, JoinNode, Workflow

from esteira import diretorio, politica, sistemas, trilha
from esteira.agente import criar_agente

_CAMPOS = ("tipo", "pessoa", "time", "cargo", "nivel")


def _texto(entrada):
    partes = getattr(entrada, "parts", None)
    return "".join(p.text or "" for p in partes) if partes else str(entrada)


async def entrada(ctx: Context, node_input):
    """Guarda o texto original e o catálogo do diretório (lido pelo MCP) para a instrução do agente."""
    catalogo = {**await diretorio.listar_times(), **await diretorio.listar_cargos()}
    return Event(state={"texto": _texto(node_input), "catalogo": catalogo, "historico": [], "vazias": 0, "inicio_extracao": time.time()})


async def conferir(ctx: Context):
    s, pid = ctx.state, ctx.session.id
    ext = s.get("extracao")
    ext = ext if isinstance(ext, dict) else {}
    if not any(ext.get(c) for c in _CAMPOS):
        # saída vazia ou fora do formato: repete até 2 vezes, só nos primeiros 30 s da extração; depois pergunta ao RH
        if s["vazias"] < 2 and time.time() - s["inicio_extracao"] <= 30:
            n, invalida = s["vazias"] + 1, s.get("saida_invalida")
            trilha.registrar(pid, "extracao_repetida", {"tentativa": n, "motivo": "formato_invalido" if invalida else "vazia", "trecho": invalida})
            return Event(route="repetir", state={"vazias": n})
        return Event(route="faltou", state={"falta": "Não consegui entender o pedido. Informe o tipo (admissão ou desligamento), a pessoa e os dados dela."})
    trilha.registrar(pid, "pedido_extraido", ext)
    cat, falta, consultas, gestor = s["catalogo"], [], {}, None
    pedido = {"tipo": ext.get("tipo"), "pessoa": ext.get("pessoa")}
    if not pedido["tipo"]:
        falta.append("o tipo do pedido (admissão ou desligamento)")
    if not pedido["pessoa"]:
        falta.append("o nome da pessoa")
    if pedido["tipo"] == "desligamento" and pedido["pessoa"]:
        col = consultas["colaborador"] = await diretorio.consultar_colaborador(pedido["pessoa"])
        if not col.get("encontrado"):
            falta.append(f"{pedido['pessoa']} não está no diretório; qual é o nome completo ou e-mail")
        else:
            pedido["colaborador"] = col
    elif pedido["tipo"] == "admissao":
        pedido.update(time=None, cargo=None, nivel=None)
        if not ext.get("time"):
            falta.append(f"o time de {pedido['pessoa'] or 'a pessoa'}")
        else:
            t = consultas["time"] = await diretorio.consultar_time(ext["time"])
            if not t.get("encontrado"):
                falta.append(f"o time '{ext['time']}' não existe no diretório; times: " + ", ".join(x["nome"] for x in cat["times"]))
            else:
                pedido["time"], gestor = t["id"], t["gestor"]
        if ext.get("cargo") not in [c["id"] for c in cat["cargos"]]:
            falta.append("o cargo; opções: " + ", ".join(c["nome"] for c in cat["cargos"]))
        else:
            pedido["cargo"] = ext["cargo"]
        if ext.get("nivel") not in cat["niveis"]:
            falta.append("o nível; opções: " + ", ".join(cat["niveis"]))
        else:
            pedido["nivel"] = ext["nivel"]
        if pedido["time"] and pedido["nivel"]:
            try:
                politica.acessos(pedido["time"], pedido["nivel"])  # time/nível sem política: pergunta, não quebra
            except KeyError:
                falta.append(f"time '{pedido['time']}' ou nível '{pedido['nivel']}' sem política de acessos")
                pedido["time"] = pedido["nivel"] = None
        if gestor and pedido["time"]:
            pedido["gestor"] = gestor
    trilha.registrar(pid, "diretorio", consultas)
    if falta:
        return Event(route="faltou", state={"falta": "Faltou ou está inválido: " + "; ".join(falta) + "."})
    return Event(route="ok", state={"pedido": pedido}, output=pedido)


async def perguntar_rh(ctx: Context):
    msg = ctx.state["falta"]
    trilha.registrar(ctx.session.id, "pergunta_rh", {"mensagem": msg})
    return RequestInput(message=msg, interrupt_id=f"dado-faltante-{uuid.uuid4().hex[:8]}")


async def registrar_resposta(ctx: Context, node_input):
    resposta = node_input.get("texto", "") if isinstance(node_input, dict) else str(node_input)
    trilha.registrar(ctx.session.id, "resposta_rh", {"texto": resposta})
    hist = [*ctx.state["historico"], {"pergunta": ctx.state["falta"], "resposta": resposta}]
    return Event(state={"historico": hist, "vazias": 0, "inicio_extracao": time.time()})


async def pronto(node_input):
    """Ponto de entrega dos pedidos sem rota própria."""
    return node_input


async def calcular(ctx: Context):
    """Acessos da política (código), divididos em comuns e sensíveis; e-mail pelo nome."""
    p = ctx.state["pedido"]
    if p["tipo"] == "desligamento":
        return Event(route="desligamento", state={"email": p["colaborador"]["email"]})
    if p["tipo"] != "admissao":
        return Event(route="outro", output=p)
    comuns, sens = politica.separar_sensiveis(politica.acessos(p["time"], p["nivel"]))
    return Event(route="admissao", state={"email": politica.email(p["pessoa"]), "comuns": comuns, "sens": sens})


def _ramo(sistema):
    async def criar(ctx: Context):
        s = ctx.state
        return await sistemas.criar(ctx.session.id, sistema, s["email"], s["comuns"][sistema])

    criar.__name__ = f"criar_{sistema}"
    return criar


def _revoga(sistema):
    async def revogar(ctx: Context):
        await sistemas.revogar(ctx.session.id, sistema, ctx.state["email"])
        return [sistema]

    revogar.__name__ = f"revogar_{sistema}"
    return revogar


async def concluir_desligamento(ctx: Context, node_input):
    return {"situacao": "concluido", "revogados": [i for itens in node_input.values() for i in itens]}


async def aprovacao(ctx: Context):
    """Sem sensíveis, devolve vazio; com sensíveis, pausa até o gestor responder."""
    s = ctx.state
    itens = [f"{sis}:{r}" for sis, rs in s["sens"].items() for r in rs]
    if not itens:
        return []
    gestor = s["pedido"]["gestor"]
    return RequestInput(
        message=f"{gestor['nome']} precisa aprovar os acessos sensíveis de {s['pedido']['pessoa']}: " + ", ".join(itens),
        interrupt_id=f"aprovacao-{uuid.uuid4().hex[:8]}",
        payload={"tipo": "aprovacao", "gestor": gestor, "acessos": itens},
    )


async def sensiveis(ctx: Context, node_input):
    """Roda uma vez, depois da resposta do gestor: cria os sensíveis só se aprovado."""
    if not isinstance(node_input, dict):  # nada a aprovar
        return []
    aprovado = node_input.get("aprovado") is True
    s = ctx.state
    trilha.registrar(ctx.session.id, "decisao_gestor", {"aprovado": aprovado})
    if not aprovado:
        return []
    itens = []
    for sis, rs in s["sens"].items():
        if rs:
            itens += await sistemas.criar(ctx.session.id, sis, s["email"], rs)
    return itens


async def concluir(ctx: Context, node_input):
    criados = [i for itens in node_input.values() for i in itens]
    return {"situacao": "concluido", "criados": criados}


def criar_workflow(modelo=None):
    extrair = criar_agente(modelo)
    ramos = tuple(_ramo(x) for x in ("email", "github", "chat", "nuvem")) + (aprovacao,)
    juncao = JoinNode(name="juncao")
    revogam = tuple(_revoga(x) for x in ("email", "github", "chat", "nuvem"))
    juncao_desl = JoinNode(name="juncao_desligamento")
    return Workflow(
        name="esteira",
        edges=[
            (START, entrada, extrair, conferir),
            (conferir, {"ok": calcular, "faltou": perguntar_rh, "repetir": extrair}),
            (perguntar_rh, registrar_resposta, extrair),
            (calcular, {"outro": pronto, "admissao": ramos, "desligamento": revogam}),
            (aprovacao, sensiveis),
            ((*ramos[:4], sensiveis), juncao),
            (juncao, concluir),
            (revogam, juncao_desl),
            (juncao_desl, concluir_desligamento),
        ],
    )
