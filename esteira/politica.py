"""Política de acessos calculada em código a partir do arquivo de política em dados/."""
import json
import unicodedata
from pathlib import Path

_CAMINHO = Path(__file__).resolve().parent.parent / "dados" / "politica.json"
_SISTEMAS = {"github": "times_github", "chat": "canais", "nuvem": "papeis_nuvem"}


def _politica():
    return json.loads(_CAMINHO.read_text(encoding="utf-8"))


def _unir(*listas):
    return list(dict.fromkeys(x for lista in listas for x in lista))


def acessos(time, nivel):
    p = _politica()
    blocos = [p["todos"], p["por_time"][time], p["por_nivel"][nivel]]
    r = {"email": ["email"] if p["todos"].get("email") else []}
    for sistema, chave in _SISTEMAS.items():
        r[sistema] = _unir(*(b.get(chave, []) for b in blocos))
    return r


def separar_sensiveis(acessos):
    sens = _politica()["sensiveis"]
    comuns, sensiveis = {}, {}
    for sistema, chave in _SISTEMAS.items():
        ruins = sens.get(chave, [])
        comuns[sistema] = [x for x in acessos[sistema] if x not in ruins]
        sensiveis[sistema] = [x for x in acessos[sistema] if x in ruins]
    comuns["email"] = list(acessos["email"])
    sensiveis["email"] = []
    return comuns, sensiveis


def universo_revogacao():
    p = _politica()
    blocos = [p["todos"], *p["por_time"].values(), *p["por_nivel"].values()]
    return {
        "github": _unir(*(b.get("times_github", []) for b in blocos)),
        "chat": _unir(*(b.get("canais", []) for b in blocos)),
    }


def email(nome):
    sem = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower().split()
    return f"{sem[0]}.{sem[-1]}@nimbus.dev"


def _total(a):
    return sum(len(v) for v in a.values())


if __name__ == "__main__":
    a = acessos("risco", "pleno")
    assert _total(a) == 8 and _total(separar_sensiveis(a)[1]) == 0
    b = acessos("plataforma", "senior")
    c, s = separar_sensiveis(b)
    assert _total(b) == 10 and _total(s) == 2 and _total(c) == 8
    assert s["github"] == ["infraestrutura"] and s["nuvem"] == ["deploy-producao"]
    r = acessos("pagamentos", "junior")
    assert _total(r) == 7 and _total(separar_sensiveis(r)[1]) == 0
    u = universo_revogacao()
    assert "infraestrutura" in u["github"] and "avisos" in u["chat"]
    assert email("Beatriz Nunes") == "beatriz.nunes@nimbus.dev"
    assert email("Otávio Lins Souza") == "otavio.souza@nimbus.dev"
    print("ok")
