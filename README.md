# Acesso na medida: a esteira de acessos da Nimbus

Esteira em Google ADK 2 que lê um pedido de RH em texto livre (admissão ou desligamento) e cria ou revoga os acessos nos quatro sistemas da Nimbus (e-mail, GitHub, chat e nuvem). O modelo só extrai dados do texto; quem decide os acessos é a política em código. A API HTTP responde em `http://localhost:8000`.

## Arquitetura

O workflow está em `esteira/workflow.py` (`criar_workflow`). Há um único agente (`extrair`, em `esteira/agente.py`) e o resto é código.

```mermaid
flowchart TD
    START --> entrada --> extrair --> conferir
    conferir -- ok --> calcular
    conferir -- faltou --> perguntar_rh --> registrar_resposta --> extrair
    conferir -- repetir --> extrair
    calcular -- admissao --> criar_email & criar_github & criar_chat & criar_nuvem & aprovacao
    aprovacao --> sensiveis
    criar_email & criar_github & criar_chat & criar_nuvem & sensiveis --> juncao --> concluir
    calcular -- desligamento --> revogar_email & revogar_github & revogar_chat & revogar_nuvem
    revogar_email & revogar_github & revogar_chat & revogar_nuvem --> juncao_desligamento --> concluir_desligamento
    calcular -- outro --> pronto
```

Cada peça e o motivo da escolha:

- `extrair` (agente, único): transforma o texto livre em `tipo`, `pessoa`, `time`, `cargo` e `nivel`. É o único ponto que precisa de linguagem natural. Não tem ferramentas e o schema de saída (`Pedido`) não tem campo de acesso, então o modelo não tem como escolher acessos. O catálogo de times e cargos entra na instrução, lido do diretório por MCP.
- `entrada`: guarda o texto e lê o catálogo do diretório (MCP) antes de chamar o agente. Código, porque é só leitura determinística.
- `conferir`: valida o que o agente extraiu contra o diretório (MCP) e contra a política, em código. Modelos pequenos trocam cargo e nível ou devolvem vazio, então a conferência não confia na saída. Também registra o pedido extraído na trilha, porque a saída do agente não chega ao plugin do ADK como saída de nó. Se o JSON vem vazio ou inválido, repete a extração até 2 vezes (dentro de 30 s) antes de perguntar.
- `perguntar_rh` e `registrar_resposta`: pausam o fluxo com `RequestInput` quando falta dado ou o dado não existe no diretório (`dado_faltante`) e voltam para `extrair` com o histórico de perguntas e respostas. Código, para que nada seja criado enquanto o pedido estiver incompleto.
- `calcular`: aplica a política (`esteira/politica.py`), separa os acessos sensíveis e gera o e-mail. Decide a rota (`admissao`, `desligamento`, `outro`).
- `criar_email`, `criar_github`, `criar_chat`, `criar_nuvem`: quatro ramos de código em paralelo, um por sistema, só com os acessos não sensíveis. Ramos separados porque cada sistema falha e demora de um jeito, e o paralelismo é requisito.
- `aprovacao`: ramo irmão que pausa até o gestor do time responder; sem acessos sensíveis, termina vazio. Pausa só o próprio ramo, então os outros quatro seguem.
- `sensiveis`: depois da resposta do gestor, cria os acessos sensíveis se `aprovado` for `true`; se for `false`, não cria nada e o pedido termina com os demais.
- `juncao` e `concluir`: esperam os cinco ramos e montam o resultado da admissão.
- `revogar_email`, `revogar_github`, `revogar_chat`, `revogar_nuvem`: ramos paralelos do desligamento, cada um filtrando pelo e-mail da pessoa. `juncao_desligamento` e `concluir_desligamento` fecham o fluxo.
- `pronto`: destino dos pedidos de tipo diferente dos dois conhecidos (ponto de entrega sem rota própria; não alcançável com o schema atual).

Fora do grafo: `esteira/api.py` (FastAPI), `esteira/trilha.py` (trilha e pedidos em SQLite, `var/esteira.db`, junto com as sessões do ADK), `esteira/sistemas.py` (cliente HTTP dos sistemas) e `esteira/diretorio.py` (cliente MCP).

## Garantias

### Garantia 1: quem decide acesso é a política

Arquivo `esteira/politica.py`, funções `acessos` e `separar_sensiveis`: somam os blocos `todos`, `por_time` e `por_nivel` de `dados/politica.json`. O agente `extrair` (`esteira/agente.py`, `criar_agente`) não tem ferramentas e o schema `Pedido` não tem campo de acesso. Por isso não depende do modelo: o pior que o modelo pode fazer é errar time, cargo ou nível, e `conferir` valida esses valores contra o diretório e a política antes de qualquer escrita. O auto-teste está no fim do próprio arquivo (`uv run python esteira/politica.py`).

### Garantia 2: nada sensível sem o gestor

Arquivo `esteira/workflow.py`: `calcular` separa os sensíveis (`separar_sensiveis`) e os ramos `criar_*` recebem só `comuns`. Os sensíveis só são criados em `sensiveis`, que roda depois da resposta do gestor e exige `aprovado is True`. A pendência (`aprovacao`) nomeia o gestor do time vindo do diretório. A resposta é validada em `esteira/api.py` (`responder`): fora de `{"aprovado": true|false}` volta 422. Não depende do modelo porque o agente não vê nem escolhe acessos, e a decisão vem de uma resposta HTTP do RH, não do texto do pedido.

### Garantia 3: cada acesso acontece uma vez só

Arquivo `esteira/sistemas.py`, funções `_chamar` e `criar`:

- E-mail: `409` na criação e `404` na remoção contam como sucesso.
- GitHub: `PUT` e `DELETE` já são idempotentes.
- Chat: `Idempotency-Key` estável (`"{email}:{canal}"`), igual em toda tentativa e retomada.
- Nuvem: antes de cada `POST` (inclusive nas retentativas), `GET /nuvem/papeis?email=` reconcilia e só cria o papel ausente. É o caso em que o sistema grava e responde erro.
- Retentativa com backoff (0,5 s, 1 s, 2 s... teto 8 s, até 10 tentativas) em 5xx, timeout e erro de conexão; cada tentativa vai para a trilha.
- Retomada: `esteira/api.py`, `responder`, zera a pendência antes de retomar; reenvio da mesma resposta recebe 409 e não executa nada.

Não depende do modelo: todo esse caminho é código determinístico, sem chamada ao LLM.

### Garantia 4: os quatro sistemas em paralelo

Arquivo `esteira/workflow.py`, `criar_workflow`: a aresta de `calcular` para a admissão abre os quatro ramos `criar_*` e `aprovacao` em fan-out, e `juncao` espera todos. No desligamento é o mesmo para os `revogar_*`. Foi observado no registro dos sistemas simulados (`/admin/registro`) que as escritas de sistemas diferentes se sobrepõem no tempo. A estrutura do grafo, e não uma decisão do modelo, define o paralelismo.

### Garantia 5: desligamento não deixa sobra

Arquivo `esteira/sistemas.py`, função `revogar`, e `esteira/politica.py`, função `universo_revogacao`: GitHub e chat revogam em todos os times e canais que a política menciona (não só os do time atual); a nuvem lista as atribuições por e-mail e apaga cada uma por id; o e-mail é removido. Toda operação é filtrada pelo e-mail da pessoa, que vem do diretório (`consultar_colaborador`, no nó `conferir`), então outras pessoas não são afetadas. Não depende do modelo: o modelo só informa o nome.

### Contrato da API

`POST /pedidos` (201), `POST /pedidos/{id}/respostas`, `GET /pedidos/{id}` e `GET /pedidos/{id}/trilha`. Todo corpo de pedido traz `pedido_id`, `situacao`, `pendencia`, `pedido` e `acessos`. Comportamentos observados:

- 409 para resposta a uma pendência que não está aberta (id antigo, ou reenvio).
- 422 para resposta fora do formato; 404 para pedido inexistente.
- `falhou` só para erro irrecuperável (por exemplo, LLM indisponível depois de todas as tentativas, ou sistema que continua falhando após as 10 tentativas); falha de sistema simulado é repetida.
- Resposta inválida a um `dado_faltante` gera nova pendência com novo `id`.

### Limitações e contornos do ADK

- A resposta do RH vem como `function_response` e o ADK a descarta ao montar o pedido ao modelo (aparece o aviso "Dropping function responses"). Contorno: `esteira/agente.py`, `_fixar_conteudo`, fixa o conteúdo do usuário e leva o texto e o histórico na instrução.
- A saída do agente não chega ao plugin como saída de nó. Contorno: o pedido extraído é registrado explicitamente em `conferir`.
- Modelo que responde com prosa ou cerca de código em volta do JSON: `_limpar_saida` recorta o JSON; se não há JSON válido, `conferir` repete a extração (até 2 vezes, na trilha como `extracao_repetida`) e, se persistir, o pedido volta ao RH como `dado_faltante`.
- Limitação conhecida: se o processo cair exatamente durante a retomada de uma pendência, o pedido pode ficar preso, porque a pendência já foi zerada e as respostas seguintes recebem 409. Não foi corrigido.

## Como rodar

Pré-requisitos: Python 3.12 ou superior, [uv](https://docs.astral.sh/uv/) e uma chave do Google AI Studio (https://aistudio.google.com/apikey).

Variáveis do `.env` (a partir de `.env.example`, que não tem segredo):

- `GOOGLE_API_KEY`: chave do AI Studio.
- `GOOGLE_GENAI_USE_VERTEXAI=FALSE`.
- `GEMINI_MODEL`: modelo Gemini usado pelo agente. O modelo usado e validado aqui foi `gemini-4-hydrogen`; os modelos `flash` testados responderam 503 de forma constante no período. A cota do plano gratuito é diária e por modelo: use um modelo para desenvolver e outro para validar, e confira os limites do seu projeto no AI Studio.

```bash
cp .env.example .env     # preencher GOOGLE_API_KEY e GEMINI_MODEL
uv sync
```

Três terminais, todos na raiz do projeto:

```bash
uv run nimbus-sistemas      # sistemas simulados em http://localhost:8100
uv run nimbus-diretorio     # diretório MCP em http://localhost:8765/mcp
uv run --env-file .env uvicorn esteira.api:app --port 8000
```

Para voltar os sistemas ao estado inicial: `curl -s -X POST localhost:8100/admin/reset`.

Exemplo:

```bash
curl -s -X POST localhost:8000/pedidos -H 'Content-Type: application/json' \
  -d '{"texto": "Admissão de Carla Mendes, engenheira de software pleno, time de Risco."}'
```

Tolerância a instabilidade do Gemini: a chamada ao modelo tenta até 10 vezes, com backoff, em 429/500/503/504 (pior caso observado em teste com servidor falso: cerca de 5 minutos por pedido), e cada retentativa aparece no log da API. Um `POST /pedidos` pode demorar alguns minutos em dia ruim do modelo.
