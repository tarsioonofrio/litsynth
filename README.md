# litsynth

Pesquisa de estado da arte com modelos hosted ou locais, escolhidos por papel.
O usuário conversa só com o **Advisor**; um orquestrador em Python executa o **Candidate**
e o **Reviewer** sobre ferramentas determinísticas. Estado em um SQLite por tópico.

## Instalação

Estes passos levam de uma máquina sem nada até o primeiro estudo. Foram escritos para uma pessoa seguir; se um agente (Claude Code, por
exemplo) for instalar, ele deve ler também [Instruções para o agente](#instruções-para-o-agente), no fim.

**Testado em:** Linux (Rocky 8.10), `uv` 0.11, Claude Code 2.1, Codex CLI 0.169, OpenCode 2.0. Outras distribuições Linux devem
funcionar. **macOS e Windows não foram testados**, e não esperamos que funcione direto no Windows.

### O que você vai precisar

| Item | Precisa? | Para quê |
|---|---|---|
| Linux, `git`, `curl` | sim | instalar e rodar |
| Alguns GB livres em disco | sim | programa, navegador (~300 MB) e modelo de embeddings (~570 MB) |
| Assinaturas de modelos: Claude, ChatGPT e OpenCode Go | sim, no padrão | os três papéis (com um ou dois também funciona, ver passo 3) |
| Chave da API da Elsevier (Scopus) | recomendado | busca e snowballing no Scopus |
| Acesso institucional (rede da instituição ou proxy) | recomendado | resumos do Scopus e PDFs de editoras (IEEE, ACM) |
| Chaves do Semantic Scholar e do OpenAlex | opcional | menos recusas por limite de requisições |
| GPU, servidor de modelos | não | os embeddings rodam no próprio programa, na CPU |

Cada pessoa usa **as próprias contas e chaves**. Não copie o arquivo de credenciais de um colega.

### 1. Instalar o `uv`

O [`uv`](https://docs.astral.sh/uv/getting-started/installation/) instala o programa e o Python necessário (3.11 ou mais novo).

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Abra um novo terminal e confira com `uv --version`.

### 2. Baixar e instalar o litsynth

```bash
mkdir -p ~/repos && cd ~/repos
git clone https://github.com/tarsioonofrio/litsynth.git
cd litsynth
uv tool install --editable .
```

Confira:

```bash
litsynth --help
```

Se o terminal disser que o comando não existe, rode `uv tool update-shell` e abra um novo terminal.

A instalação é *editável*: o comando usa o código desta pasta. Não a apague nem a mova.

**Vinha do `lit-review`?** O nome mudou para `litsynth` e o histórico do repositório foi reescrito, então um clone antigo não
atualiza com `git pull`. Clone de novo (comandos acima) e, na pasta nova, rode
`uv tool uninstall lit-review; uv tool install --editable --reinstall .`. Seus projetos (`lit-review.toml`, `lit-review.db`) e
o `~/.config/lit-review/env` funcionam sem mudança.

> **Home em disco de rede (NFS):** se o `uv` falhar com erro de entrada/saída, aponte o cache para um disco local antes de
> instalar: `export UV_CACHE_DIR=/caminho/local/uv-cache UV_LINK_MODE=copy`.

### 3. Instalar e autenticar os modelos

Cada papel usa um programa oficial, com a sua assinatura. Instale os que você assina e entre em cada um. Com os três fica o
padrão; com um ou dois também funciona.

#### Claude Code (papel Advisor)

Exige plano pago do Claude. [Documentação](https://code.claude.com/docs/en/setup).

```bash
curl -fsSL https://claude.ai/install.sh | bash
claude auth login
```

#### Codex CLI (papel Reviewer)

Usa a conta do ChatGPT. [Documentação](https://github.com/openai/codex).

```bash
curl -fsSL https://chatgpt.com/codex/install.sh | sh
codex login
```

Em máquina sem navegador (acesso por SSH): `codex login --device-auth`.

#### OpenCode 2 (papel Candidate)

Exige a assinatura **OpenCode Go**. [Documentação](https://opencode.ai/v2/docs/go/). Tem de ser a versão 2.

```bash
curl -fsSL https://opencode.ai/v2/install | bash
opencode
```

1. Em [opencode.ai/console](https://opencode.ai/console), assine o Go e copie sua chave.
2. Dentro do OpenCode, digite `/connect`, escolha **OpenCode Go** e cole a chave.
3. Saia do programa.

Confira que `opencode --version` mostra `2.x`.

#### Não tenho as três assinaturas

Não precisa fazer nada: o `litsynth init` (passo 6) verifica quais programas estão instalados e logados e distribui os papéis
entre eles (com Claude e Codex: Sonnet orienta, Luna escreve e Haiku revisa). Entre em ao menos um **antes** do passo 5. Para mudar depois, edite o `litsynth.toml`. O formato é
`provedor:modelo[@esforço]`, com provedores `claude`, `codex` e `opencode`. Com só o Claude, por exemplo, fica assim:

```toml
[models]
advisor = "claude:sonnet"
candidate = "claude:haiku"
reviewer = "claude:haiku"
```

Com só o Claude, Candidate e Reviewer são o mesmo modelo (Haiku, para gastar menos
cota): a revisão deixa de ser independente, e o programa avisa. O Reviewer vale mais quando é um modelo diferente do Candidate. Modelos **locais** (sem prefixo) exigem um servidor compatível com
a API da OpenAI em `base_url` e uma máquina com GPU; isso está fora deste guia. Usar só um provedor não foi testado de ponta a ponta.

O agente que resolve páginas difíceis de editoras só funciona com modelo local (`browser` no `litsynth.toml`). Sem ele, o
download direto continua funcionando, e o que não vier você baixa à mão.

> **Privacidade:** a conversa, títulos, resumos e trechos (ou o texto inteiro) dos artigos são enviados aos provedores escolhidos.
> Confira os termos das editoras antes.

### 4. Obter as chaves das bases

Cada pessoa pede as **próprias** chaves. Elas não vão para o git nem para o chat.

| Chave | Precisa? | Sem ela |
|---|---|---|
| Scopus (Elsevier) | para usar o Scopus | não há busca nem snowballing no Scopus; o protocolo é proposto só com OpenAlex e arXiv |
| OpenAlex | na prática, sim | consultas com mais de 200 resultados falham e a base pode ser retirada da busca |
| Semantic Scholar | recomendada | recusas por limite; resumos e citações podem faltar |

O arXiv não pede chave. Telas e regras dos serviços mudam; as instruções abaixo são de novembro de 2026.

#### Scopus (Elsevier)

A chave identifica o programa, mas **não dá acesso sozinha**: o acesso vem da assinatura da sua instituição.

1. Entre em [dev.elsevier.com](https://dev.elsevier.com) e escolha **I want an API Key** (ou **My API Key**). Faça login ou crie a
   conta, de preferência com o e-mail institucional.
2. Clique em **Create API Key**. Preencha um nome (ex.: `litsynth`) e, se o formulário pedir um site, o da instituição. Aceite os
   termos e copie a chave.
3. Use dentro da rede da instituição, pela VPN dela ou pelo proxy (`PROXY_HOST`, `PROXY_USER`, `PROXY_PASS`; o `setup` pergunta).
4. Confira num projeto com `litsynth doctor`.

Se a chave funcionar para buscar mas o Scopus negar (401 ou 403) os resumos ou as listas de citações, o problema costuma ser o
acesso: confira a rede ou o proxy e fale com a biblioteca. A Elsevier pode emitir um *institutional token* pelo
[suporte](https://service.elsevier.com/app/contact/supporthub/researchproductsapis/), mas o litsynth **ainda não o usa**.
Detalhes: [autenticação da API](https://dev.elsevier.com/tecdoc_api_authentication.html).

#### Semantic Scholar

1. Abra [semanticscholar.org/product/api](https://www.semanticscholar.org/product/api) e use **Request an API Key**.
2. Preencha o formulário. A chave chega por e-mail; o prazo não é informado.
3. O limite inicial é de 1 requisição por segundo. Não compartilhe a chave.

#### OpenAlex

1. Crie a conta em [openalex.org/signup](https://openalex.org/signup).
2. Copie a chave em [openalex.org/settings/api-key](https://openalex.org/settings/api-key). É gratuita, com cota diária
   ([detalhes](https://help.openalex.org/api/authentication/)).

#### Onde colocar

Rode `litsynth setup` (passo 5) e cole cada chave quando ele perguntar. Para fazer à mão, edite `~/.config/litsynth/env`
(permissão 600), uma por linha:

```bash
ELSEVIER_API_KEY=cole-aqui
SEMANTIC_SCHOLAR_API_KEY=cole-aqui
OPENALEX_API_KEY=cole-aqui
```

Reabra o `litsynth` depois de mudar o arquivo.

> **Para o agente:** não peça, não leia e não exiba chaves; não crie contas nem solicite chaves em nome da pessoa. Entregue os
> passos acima, peça que ela rode `litsynth setup` no terminal dela e confira o resultado só com `litsynth doctor`, que não
> mostra valores. Chave ausente não impede a instalação: diga o que deixa de funcionar.

### 5. Preparar a máquina

```bash
litsynth setup
```

O comando pergunta as chaves (elas **não aparecem na tela**; Enter pula a que você não tiver), grava-as em
`~/.config/litsynth/env` com permissão 600, confere os logins dos modelos, oferece instalar o navegador e baixar o modelo de
embeddings e, dentro de um projeto, roda o diagnóstico. Pode ser repetido: o que já existe é mantido. Rode-o **num terminal seu**.

As chaves são as do passo 4. Fora da rede da instituição, sem proxy nem VPN, o Scopus pode negar os resumos e muitos PDFs de
editoras não baixam (dá para baixar à mão).

> **Home em disco de rede (NFS):** acrescente a `~/.config/litsynth/env` uma pasta local para o modelo,
> `LITSYNTH_MODELS=/caminho/local/litsynth-models`, antes de rodar o `setup`.

### 6. Criar um projeto e conferir

Um projeto é uma pasta por tema de revisão:

```bash
mkdir -p ~/revisoes/piloto && cd ~/revisoes/piloto
litsynth init            # detecta os programas logados e escolhe os modelos
litsynth doctor --deep
```

Cada linha com `AVISO` ou `FALHA` vem seguida de `->` com o que fazer.

O `doctor --deep` faz uma chamada real em cada modelo, baixa o modelo de embeddings (na primeira vez, alguns minutos) e consulta
o Scopus e o Semantic Scholar. Como ler:

| Linha | Precisa estar `OK`? |
|---|---|
| `modelo advisor / candidate / reviewer` e `(chamada real)` | sim |
| `navegador instalado` | sim, para baixar PDFs de editoras |
| `embeddings` | sim |
| `banco`, `projeto`, `disco` | sim |
| `broker de modelos`, `modelo browser` | não, se você não usa modelo local |
| `Chrome (CDP)` | não: o navegador sobe sozinho quando necessário |
| `env ...`, `proxy institucional`, consultas reais | só para o que você configurou nos passos 4 e 5 |

### 7. Primeiro uso

```bash
cd ~/revisoes/piloto
litsynth
```

Num projeto novo a pesquisa já começa (é o mesmo que digitar `/auto` no chat); numa pasta sem projeto, o comando oferece criá-lo.
O programa pergunta o que você quer pesquisar num texto só e tira dele o que puder: como obter os artigos (bases,
snowballing ou ambos), como analisar (mapeamento, revisão sistemática ou ambos), período, exclusões, sementes e string de busca
(a sua é usada como escrita; só a sintaxe é convertida para cada base). Ele mostra o plano e, depois do seu `a`, faz o resto sozinho até o relatório.
`Ctrl+C` pausa; `/auto` retoma.

Para o primeiro teste, escolha **só o mapeamento** e, na tela do plano, peça consultas estreitas escrevendo o que quer, algo como 50 a
100 resultados no total. Os relatórios ficam em `outputs/main/` e abrem com `/open`. Use o `tmux` se a máquina for remota. Mais detalhes em
[Estudos com método](#estudos-com-método-revisão-mapeamento-snowballing). Se preferir conduzir etapa por etapa, há o fluxo manual
(`/plan`, `/approve`, `/run`), descrito em [Uso](#uso).

### Roteiro do primeiro teste (piloto)

Serve para descobrir onde a instalação ou o uso travam, antes de uma revisão de verdade. Uns 30 a 60 minutos.

1. `litsynth init` numa pasta nova e `litsynth chat`; digite `/auto`.
2. Escolha **só o mapeamento** (`1`) e uma pergunta que você conheça.
3. Na tela do plano, tecle `t` (**ensaio**: poucos resultados por consulta) e confira o tamanho do trabalho estimado.
4. Aprove e siga até o relatório, conferindo as amostras de verdade.
5. Anote e envie a quem mantém a ferramenta: `litsynth --version`; onde parou ou ficou em dúvida; quanto tempo levou; erros
   (arquivo de `litsynth debug`, depois de olhar o conteúdo); e o que no relatório pareceu errado.

O resultado do modo piloto **não vale como revisão**: a busca é cortada, e os relatórios dizem isso.

### Atualizar

```bash
litsynth update            # --check só mostra o que há de novo
litsynth --version
```

Só avança o código sem conflitos, não mexe se houver mudanças locais e reinstala quando as dependências mudam. Feche e reabra
qualquer `litsynth chat` aberto. Na primeira vez, vindo de uma versão sem esse comando:
`cd ~/repos/litsynth && git pull --ff-only && uv tool install --editable --reinstall .`. As mudanças de cada versão estão no
[CHANGELOG](CHANGELOG.md).

### Remover

```bash
uv tool uninstall litsynth
```

Os projetos (`~/revisoes`) e as credenciais (`~/.config/litsynth`) permanecem. O modelo de embeddings fica em
`~/.local/share/litsynth/models` (ou na pasta de `LITSYNTH_MODELS`).

### Problemas comuns

| Sintoma | O que fazer |
|---|---|
| `Permission denied (publickey)` no `git clone` | configure a chave SSH no GitHub e confirme o acesso ao repositório |
| `CLI não encontrado` no `doctor` | abra um novo terminal; se estiver instalado fora do `PATH`, defina `LITSYNTH_CLAUDE_BIN`, `LITSYNTH_CODEX_BIN` ou `LITSYNTH_OPENCODE_BIN` no arquivo de credenciais |
| `chamada real` falha | refaça o login daquele programa e confira se a assinatura inclui o modelo |
| busca no Scopus recusada (401/403) | confira a chave; os resumos exigem acesso institucional |
| PDFs que não baixam | baixe no seu navegador, salve como `<número>.pdf` em `inbox/` do projeto e rode `/auto` |
| `Chromium/Chrome não encontrado` | rode `litsynth setup` de novo (ou veja [Detalhes](#detalhes-navegador-e-credenciais-à-mão)) |
| embeddings falham no download | confira rede e espaço; a pasta pode ser mudada com `LITSYNTH_MODELS` |

**Pedindo ajuda:** na pasta do projeto, rode `litsynth debug` e envie o arquivo gerado em `debug/`. Ele reúne o diagnóstico com os
segredos mascarados; dê uma olhada antes de enviar, porque contém dados do seu projeto.


### Detalhes: navegador e credenciais à mão

O `setup` faz isto por você; use só se precisar.

```bash
"$(uv tool dir)/litsynth/bin/playwright" install chromium
```

Se o navegador não abrir por falta de bibliotecas do sistema (pede senha de administrador; em distribuições não suportadas pelo
Playwright, instale pelo gerenciador de pacotes o que o erro indicar):

```bash
sudo "$(uv tool dir)/litsynth/bin/playwright" install-deps chromium
```

Em servidor sem tela, o programa usa o `xvfb-run` se existir; senão, roda o navegador sem janela. Ele abre o navegador sozinho.

O arquivo de credenciais vale para todos os projetos (`~/.config/litsynth/env`, permissão 600), uma variável por linha:
`ELSEVIER_API_KEY`, `SEMANTIC_SCHOLAR_API_KEY`, `OPENALEX_API_KEY`; fora da rede da instituição, `PROXY_HOST` (formato
`host:porta`), `PROXY_USER` e `PROXY_PASS`; opcional, `LITSYNTH_MODELS`.

### Instruções para o agente

Você está instalando o litsynth para uma pessoa. Siga os passos acima, na ordem. Estas regras complementam o guia.

**Antes de começar**
- Verifique o que já existe: `uname -a`, `git --version`, `uv --version`, `claude --version`, `codex --version`,
  `opencode --version`, `ls ~/repos/litsynth ~/.config/litsynth/env` (sem exibir o conteúdo do arquivo). Pule o que já
  estiver pronto; não reinstale nem sobrescreva sem perguntar.
- Se o sistema não for Linux, avise que não é suportado e pergunte se a pessoa quer continuar.

**Limites**
- **Segredos:** nunca peça chaves ou senhas no chat, não as leia, não as exiba e não as copie de outro usuário ou máquina.
- **`litsynth setup`** faz perguntas e recebe chaves: peça à pessoa que o rode no terminal dela. Não o execute você.
- **Logins** (`claude auth login`, `codex login`, `/connect` do OpenCode) são interativos e feitos pela pessoa. Mostre o comando e
  espere.
- **Instaladores** `curl | bash` e qualquer comando com `sudo`: explique o que faz e peça autorização antes de executar.
- Não altere configurações de outras ferramentas, não faça commit nem push no repositório.
- Não rode `/auto` nem `litsynth auto` por conta própria: as decisões e as conferências são da pessoa, e respondê-las
  invalida a revisão.

**Critério de cada etapa**

| Passo | Comando de verificação | Sucesso |
|---|---|---|
| 1 | `uv --version` | mostra a versão |
| 2 | `litsynth --version` | mostra versão e commit |
| 3 | `claude auth status`, `codex login status`, `opencode auth list` | conta conectada nos programas que a pessoa usa |
| 4 | nenhum (passo da pessoa: pedir as chaves) | ela diz quais chaves tem |
| 5 | `stat -c %a ~/.config/litsynth/env` e `ls ~/.cache/ms-playwright` | `600` e uma pasta `chromium-*` (ou a de `PLAYWRIGHT_BROWSERS_PATH`) |
| 6 | `litsynth doctor --deep` na pasta do projeto | linhas obrigatórias do passo 6 em `OK` |

O `doctor` termina com código 1 se houver qualquer `FALHA`; leia as linhas. `--deep` consome uma chamada em cada assinatura: avise
antes e não repita sem motivo.

**Se algo falhar:** leia a mensagem, consulte "Problemas comuns", tente a correção indicada e verifique de novo. Se continuar,
rode `litsynth debug` na pasta do projeto e entregue à pessoa o caminho do arquivo, com um resumo do que tentou. Não contorne
verificações nem declare a instalação concluída com linhas obrigatórias em `FALHA`.

**Ao terminar**, diga o que foi instalado, o que ficou pendente (logins, chaves) e o comando do primeiro uso (passo 7).

## Fluxo
Advisor (pergunta → `Task` JSON, aprovada pelo usuário) → search (Scopus, OpenAlex, arXiv)
→ screen → fetch (PDFs; IEEE/ACM via Chrome CDP) → index → extract (citação literal verificada)
→ review (gate) → verify → synthesize (revisão em inglês: Candidate escreve → Advisor lê e orienta → Candidate corrige → Reviewer revisa).

## Princípios
- Cada papel usa um modelo hosted (pelo CLI oficial) ou local; embeddings também podem ser hosted.
- Sem LangGraph/CrewAI: laço próprio, etapas `estado -> estado`, tudo registrado em `runs`.
- Sem harness novo: o orquestrador é nosso; os CLIs só recebem texto e devolvem texto, sem ferramentas.
- Cada valor extraído precisa de citação literal encontrada no texto do PDF; senão, `null`.
- Download autenticado só com acesso institucional do usuário, em ritmo humano.

**Para usar** (depois de instalado), numa pasta para o seu tema:

```bash
litsynth
```

Ele prepara o que faltar, cria o projeto, abre o chat e pergunta o que você quer pesquisar. Nas próximas vezes, o mesmo comando
reabre de onde parou; `/auto` continua a pesquisa.

**Para instalar:** veja [Instalação](#instalação) (para pessoas e para agentes).

Ver `AGENTS.md` e `docs/DESIGN.md`.

## Modelos

| Papel | Padrão | Como é chamado |
|---|---|---|
| Advisor | `claude:sonnet` | `claude -p` (login do Claude Code) |
| Candidate | `opencode:opencode-go/deepseek-v4.1-flash` | `opencode run` (assinatura Go) |
| Reviewer | `codex:gpt-6-luna@high` | `codex exec` (login ChatGPT) |
| Navegador | `qwen3.8-27b` | endpoint local (só local) |
| Embeddings | `bge-m3` no próprio programa | `[embedding]`: `model` (e `base_url`/`api_key_env` para servidor ou hosted) |

Com Claude e Codex, sem o OpenCode: Advisor `claude:sonnet`, Candidate `codex:gpt-6-luna@high` e Reviewer `claude:haiku`.

Com só um programa disponível, o projeto novo distribui os papéis nele. Só com o Codex: Advisor `codex:gpt-6.1-terra@high`, Candidate
e Reviewer `codex:gpt-6-luna@high`.

**Sem revisor** (`reviewer = "none"`): oferecido ao criar o projeto quando só um programa está pronto, ou escrito no
`litsynth.toml`. Triagem e qualidade passam a ter uma avaliação, sem desempate (dúvida no resumo segue para a leitura completa);
o Advisor confere as citações da extração e do texto; os relatórios declaram que não houve segundo avaliador. Gasta bem menos
cota, mas erros ocasionais deixam de aparecer como divergência. A troca no meio do estudo fica registrada.

Troque em `[models]` no `litsynth.toml`: `provedor:modelo[@esforço]`; sem prefixo, é local (`base_url`). Projetos já criados
mantêm os modelos antigos até você editar o arquivo.

- Os CLIs rodam numa pasta vazia, sem ferramentas, memórias, hooks, MCPs ou instruções pessoais, porque o prompt contém texto não
  confiável. Chaves de API do ambiente são removidas, para o uso cair na assinatura. `temperature` não se aplica a eles.
- **O que sai da máquina:** a conversa com o Advisor, títulos e resumos na triagem e trechos dos PDFs na extração e na revisão.
  Confira os termos das editoras. O OpenCode Go declara ser voltado a agentes de código e monitora o tráfego.
- `litsynth doctor` verifica se os CLIs existem; `litsynth doctor --deep` faz uma chamada real em cada modelo hosted.
- **Embeddings (padrão):** `model = "builtin:bge-m3-int8"` roda o `bge-m3` comprimido em 8 bits dentro do programa (FastEmbed,
  CPU), sem servidor nem chave. A primeira indexação baixa cerca de 570 MB para `~/.local/share/litsynth/models` (mude com
  `LITSYNTH_MODELS`). É uma conversão de terceiros (Xenova, no Hugging Face). Num teste com 200 perguntas sobre 55 artigos, o
  trecho certo ficou entre os 5 primeiros em 92% dos casos (completo: 91,5%; OpenAI 3-large: 87,5%). Em 4 threads de CPU, ~3
  trechos/s (75 artigos: cerca de meia hora, uma vez); pico de cerca de 2 GB de memória no teste. Completo: `"builtin:bge-m3"` (2,3 GB).
  Servidor próprio (ex.: Ollama ou o da workstation): `model = "bge-m3"` e `base_url = "http://localhost:11435/v1"`.
- Embeddings da OpenAI: `model = "openai:text-embedding-3-large"` em `[embedding]` e `OPENAI_API_KEY` em `~/.config/litsynth/env`
  (chave de API; o login do Codex/ChatGPT não vale). Ao trocar de modelo, a revisão reindexa sozinha; para a extração, rode
  `litsynth run index --force`.
- Embeddings hosted (exemplo): `base_url` do provedor, `model`, `api_key_env = "NOME_DA_VARIAVEL"` e a chave no `.env`.
  Trocar de modelo exige `litsynth run index --force`.

### Cota das assinaturas

Em um estudo longo, o programa espera a cota voltar e **continua sozinho**. Deixe o `litsynth` aberto (num `tmux`, se a máquina
for remota) e o computador sem suspender. Ctrl+C interrompe; o que foi feito fica salvo.

| Assinatura | Como sabe | O que faz |
|---|---|---|
| Claude | uso informado em cada chamada | pausa no limite abaixo e continua na renovação |
| Codex | pergunta o uso ao próprio programa (sem gastar tokens), no máximo uma vez por minuto | igual; se for recusado, espera o horário informado |
| OpenCode Go | só pela recusa, que não diz quando volta | tenta de novo a cada 15 minutos, por até 5 h 30 |

```toml
[quota]
five_hour = 80   # Claude e Codex: % da janela de 5 h; 100 = só pausar quando acabar
```

A sobra fica para o resto do seu uso, que conta na mesma janela. As chamadas já em andamento terminam, então o uso pode passar um
pouco do limite. Chat e `doctor` não esperam. Quando a recusa é de um limite que só volta depois da janela de 5 h (semana ou
mês), ou o OpenCode Go continua recusando além do prazo, a etapa **para** e informa o que fazer; rode o comando de novo depois.

Para planejar o tamanho, `/study quota` (ou `/study quota 50 150`) estima quanto da **janela de 5 horas** de cada assinatura o que
**falta** vai consumir, para cada quantidade de estudos; acima de 100%, diz quantas janelas. Precisa da busca feita e aparece também
na parada de volume, na seleção e, por etapa, antes de cada uma. Onde dá para consultar sem gastar tokens, mostra o já usado da
janela (Claude, pelo último registro; Codex, perguntando ao próprio programa).

É ordem de grandeza, com base fraca fora do Claude: no Codex só se conhece um piso da janela (por isso “até”), no OpenCode Go há
uma recusa observada e o custo registrado, e modelos sem medida aparecem como “não medido”.

Antes de cada etapa (**busca em bases**, **triagem por resumo**, **triagem por texto completo**, cada rodada de **snowballing**,
**mapeamento** e **revisão**), o `/auto` mostra quanto da janela de 5 horas ela deve consumir, também no modo autônomo, e espera:
Enter começa, `p` pausa. Um **número** limita quantos artigos seguem (`0` = todos): a tabela mostra o consumo para várias
quantidades e a conta é refeita antes de confirmar. O limite usa a seleção por prioridade; havendo registros já triados, ela abre
para você revisar quem fica, e a mudança entra no histórico do protocolo e nas limitações. Na triagem por resumo não há número,
porque todos os registros são triados.

O arquivo `outputs/<estudo>/report.html` reúne o estudo com uma seção para cada uma dessas partes (os números das bases e do
snowballing ficam separados). `mapping.html`, `review.html` e `flow.html` continuam existindo.

## Uso

```bash
mkdir meu-topico && cd meu-topico          # depois de instalar
litsynth init                            # litsynth.toml, .env, plan.md, litsynth.db, pdfs/ inbox/ cache/ outputs/
litsynth chat                           # conversa com o Advisor, estrutura o plano, aprova e roda (recomendado)
litsynth plan "sua pergunta de pesquisa" # alternativa não interativa: Advisor -> plano estruturado (plan.md)
litsynth approve                         # você aprova o plano
litsynth run                             # search -> screen -> fetch -> index -> extract -> review -> verify -> synthesize (retomável)
```

Etapas avulsas: `search <scopus|openalex|arxiv> "query"`, `screen`, `fetch <doi|arxiv|url>` / `fetch --all`, `index`,
`extract`, `review`, `verify`, `status`, `inbox`, `export`. Navegador para IEEE/ACM: `litsynth browser start --proxy host:porta`
(credenciais do proxy em `PROXY_USER`/`PROXY_PASS`).
Se o site do editor falha, o `fetch` procura no arXiv um preprint com o mesmo título (fica marcado nas referências). Scopus: `ELSEVIER_API_KEY` no `.env` do projeto.

## A revisão (etapa `synthesize`)
Documento em inglês em `outputs/review.html` (fonte em `review.md`; mais `review.bib` e `review_checks.html`), escrito com todos os artigos include/maybe com PDF:
1. **Ficha** de cada artigo lendo o texto completo; resultados só entram com citação literal achada no PDF ou no HTML. Artigos fora do tema saem
   (listados no Apêndice A).
2. **Sumário** por famílias de método em `outputs/outline.json`. No chat, `/outline` mostra (e `/outline <instruções>` refaz); dá para editar o
   arquivo antes de `/run synthesize`.
3. O **Advisor** lê as fichas e as dúvidas que o Candidate registrou nelas (20 por vez) e orienta a redação.
4. O **Candidate** redige cada seção seguindo a orientação, com citações restritas aos artigos fornecidos ao modelo, e anota
   o que ficou em dúvida.
5. O **Advisor** lê o documento inteiro, as dúvidas e as fichas e lista as mudanças por trecho e, se for o caso, de
   estrutura (reordenar, juntar, dividir, renomear, criar ou remover seções); o **Candidate** as aplica. O Advisor não escreve
   o texto. Uma reorganização que perderia artigos citados, resumo, introdução, conclusão ou respostas é recusada; se uma
   mudança falhar, fica a versão anterior e o `run` avisa.
6. O **Reviewer** confere cada parágrafo citado contra as fontes (e o código confere números). O Candidate corrige os defeitos,
   em até 3 conferências; o que sobrar vai para `review_checks.html` e o documento é marcado como não aprovado por inteiro.
7. Metodologia, tabelas comparativas, limitações, referências e apêndices são montados pelo código.

Demora horas com dezenas de artigos e, com modelos hosted, consome bastante das assinaturas. Tudo fica salvo no banco: interrompeu, rode `/run synthesize` de novo e continua.

## Estudos com método (revisão, mapeamento, snowballing)
Antes de aprovar o protocolo, o programa mostra o tamanho estimado do trabalho e oferece o **modo piloto** (`t`).

**Como uma pesquisa automática:** você diz o que quer pesquisar e o que considerar, confirma o plano e recebe o relatório. O plano
aparece resumido em português: comece (`a`), veja os detalhes (`d`), ensaie com poucos artigos (`t`) ou **escreva o que quer
mudar**. Depois disso o programa decide sozinho (inclusive correções da busca, registradas no histórico) e só para se não houver
saída segura.

O relatório dirá que **não houve verificação humana**: serve para explorar um tema, não como revisão sistemática publicável. Para
isso, tecle `c` no plano: o programa passa a pedir a conferência de amostras e as aprovações. As etapas são numeradas, e `/help` mostra só o principal (`/help tudo` traz o fluxo manual).

**Modo automático.** `/auto` no chat (ou `litsynth auto`) pergunta a questão e os métodos, executa as etapas em
sequência. Com a conferência ligada (`c`), pede aprovações, amostras no próprio terminal (um item por vez: `s`, `n` ou `p`) e um
Enter antes de etapas longas. `Ctrl+C` pausa; chamar de novo
retoma. Cada estudo (`/auto NOME`) tem protocolo próprio e grava em `outputs/<estudo>/`; PDFs e banco são os do projeto.

**Mudar a configuração** de um estudo, sem editar arquivos: `/study set CAMPO VALOR` altera qualquer campo do
`protocol.json` e do `facets.json`; `/study set` sozinho mostra os campos e valores atuais. Itens de lista contam a partir de 1:

```
/study set anos 2024-2026                 (ou 2024, ou todos)
/study set metodos review,mapping
/study set volume 100                     (também detalhe e selecao)
/study set inclusao.2 The study reports measured results.
/study set exclusao.+ The study is a poster.
/study set exclusao.3 -                   (remove o item)
/study set consultas.1.query TITLE-ABS-KEY("transformer" AND "accelerator")
/study set facetas.1.categories.+ Chiplet
```

O programa valida antes de gravar; com o protocolo (ou as facetas) já aprovado, cada mudança vira uma versão, com o motivo no
histórico (`--reason "..."` acrescenta o seu). Ele avisa quando a mudança refaz triagem, avaliação ou relatórios. Pode pedir ao
Advisor em palavras (“acrescente o mapeamento”): ele propõe o comando, o programa mostra o antes e depois e só executa se você
responder `s`. `litsynth.toml` e `.env` não são alterados por esse caminho.

**Trocar de modelo** no meio de um estudo (em `litsynth.toml`) é registrado: na vez seguinte o `/auto` pergunta o motivo, e a
troca aparece nas limitações dos relatórios.

**Escolher os mais importantes** (opção `m` quando há muitos artigos; ou `study select` e depois `/auto`, com qualquer volume).
Você escreve o que mais importa (ex.: `modelos de linguagem; resultados medidos em hardware`, ou Enter para usar só as perguntas
de pesquisa). O Candidate dá nota de 0 a 2 pelo título e resumo; o Reviewer pontua uma amostra de 30 para medir a concordância.
O código ordena: 70% aderência e 30% metadados (citações comparadas dentro do mesmo ano, publicado ou preprint, em quantas
consultas apareceu), reservando vagas por pergunta e por ano. O Advisor recomenda quantos manter, e você decide: um número,
`+12` força a entrada, `-7` a saída, `peso 0.8` muda o peso, `0` desfaz, `a` aprova. Nada disso repete as notas. A lista
completa fica em `outputs/<estudo>/selection.html` (e `.csv`). Quem for excluído na leitura completa ou ficar sem PDF abre vaga
para o próximo. Os demais aparecem como **não priorizados** (não são excluídos), e o relatório declara a regra e que a revisão
não é exaustiva. Um resumo pode prometer mais que o artigo: confira a lista logo abaixo do corte.

**Quando são muitos artigos** (mais de 200), o `/auto` para antes das etapas caras, mesmo no modo autônomo. Mostra quantos
sobraram, quantos ficam a partir de cada ano e as chamadas a modelos que faltam. Você segue (`s`), fica com os mais
importantes (`m`), recorta por ano (`a`,
reaproveita o que já foi feito) ou escreve um critério mais restrito (refaz a triagem). O recorte vira uma versão nova do
protocolo e o relatório o declara como mudança feita depois de ver os resultados. O limite é `checkpoint` no `protocol.json`
(0 desliga).

**Quando algo falha**, o `/auto` repete sozinho o que é passageiro (rede, base indisponível). Para o resto, o Advisor explica e
oferece correções numeradas: na busca, uma consulta restrita (já com a contagem de resultados), aumentar o limite, modo piloto ou
retirar a consulta ou a base; nas outras etapas, tentar de novo ou trocar o modelo. Nada muda sem a sua escolha, e mudanças no
protocolo ficam no histórico com o motivo.

Para refazer ou controlar uma etapa específica há `litsynth study` (ou `/study`), descrito a seguir.

**Base comum**
1. `study new --methods review,mapeamento,snowballing "pergunta"`: o Advisor propõe `protocol.json` (perguntas, PICOC, critérios, uma
   consulta booleana por base; na revisão, checklist de qualidade e formulário de extração). Edite, `study count` (piloto) e
   `study approve`; mudar depois exige `--reason`.
2. `study search` baixa **todos** os resultados, com as consultas como aprovadas; acima de `max_per_query` a consulta é recusada, não
   cortada. `study abstracts` completa resumos por DOI. O OpenAlex tem cota diária sem `OPENALEX_API_KEY`.
3. `study screen title`: Candidate e Reviewer decidem separadamente, o Advisor desempata. `study sample title` gera um CSV sem as
   decisões; preencha e `study check title`. Depois `study fetch`, `study screen fulltext` e nova amostra.
4. `study flow`: números do fluxo, concordância (kappa), amostras, iterações do snowballing e limitações.

**Snowballing** (Wohlin): o conjunto inicial são os `known_papers` do protocolo (também triados) e/ou os incluídos das bases.
`study snowball` expande os incluídos por referências e citações; trie os novos e repita até não haver
incluído por expandir. Com chave do Scopus, ele é a fonte primária (o acesso às listas depende da assinatura); Semantic Scholar e
OpenAlex entram quando o artigo ou a lista não estão no Scopus ou o acesso é negado. Falha passageira do Scopus é repetida; se
persistir, você escolhe entre pausar e usar as alternativas (`--force` no modo manual). Sem chave, usa só as duas. O `flow.html`
mostra a fonte de cada expansão. Por padrão exige a decisão por texto completo (`--from-title` dispensa). Incluído sem PDF não é expandido
nesse modo. Acima de `max_per_paper` o artigo fica pendente.

**Relatórios** em HTML: um arquivo só, com as figuras embutidas, que abre no navegador sem internet (o `.md` ao lado é a fonte
gerada pelo programa). Copie o `.html` para outro computador ou imprima em PDF pelo navegador.

**Para ler:** `/open` no chat (ou `litsynth open`) abre o relatório do estudo no navegador, refazendo antes o HTML que estiver
desatualizado; `/open mapeamento`, `/open grafo`, `/open revisao` etc. abrem os outros. Sem tela local (SSH), ele mostra o
caminho do arquivo; para ler em outro computador, copie a pasta `outputs/<estudo>` inteira, e os links entre os relatórios
continuam funcionando.

**No navegador:**

- **Grafo de citações:** passe o mouse num estudo para ver a referência, quem o cita e o que ele cita; clique para fixar o painel
  com DOI e navegar entre os estudos. Zoom com os botões `+`/`−`, pinça, duplo clique, `Ctrl`+rolagem ou, depois de um clique no
  grafo, só rolando; arraste para mover; há busca por autor, título ou ano, opção de esconder os sem ligação e tela cheia.
- **Gráficos do mapeamento:** passe o mouse numa barra ou bolha para ver os estudos; clique para a lista com o trecho conferido
  que justifica cada classificação. Se os dados da pasta não reproduzirem a figura (por exemplo, `facets.json` mudado depois do
  mapeamento), ela aparece como imagem comum.
- **Texto:** a referência aparece ao passar o mouse na citação, com botão para voltar de onde saiu; o menu lateral troca de
  relatório e marca a seção atual; as tabelas ordenam pelo cabeçalho e as longas têm filtro.

A página só executa o script embutido pela ferramenta (autorizado pelo hash na política de segurança) e não carrega nada de
fora. Impressa, ou sem JavaScript, mostra o artigo com as figuras estáticas ou sem os controles.

**Aparência dos relatórios:** o HTML segue o formato de artigo de revista eletrônica, com sumário lateral (seções, figuras e
tabelas), tabelas e figuras numeradas, citações `[1–3,5]` que levam à referência, referências no estilo numérico com DOI, Crossref,
Scopus e Google Scholar, e impressão em A4. Nas revisões e no mapeamento, tabelas com mais de 30 linhas vão para
`<relatório>-supplement.html`. Ele é gerado a partir dos `.md`: depois de atualizar a ferramenta (ou de editar um `.md`),
`study html` refaz todos sem chamar modelos nem mudar o texto (o `/open` faz isso quando preciso).

**Grafo de citações** entre os incluídos: entra no mapeamento e na revisão; `study graph` o (re)gera sozinho em `citations.html`, com
`citations.graphml` (Gephi), `citations.csv` e `citations-outside.csv` (trabalhos de fora citados por vários incluídos). Usa as
listas do snowballing e busca as referências que faltam nas mesmas fontes, sem acrescentar artigos à seleção.

**Rastreabilidade e arquivo.**

O que fica gravado, sem comando nenhum:
- `record/calls.jsonl`: cada chamada a um modelo (inclusive o agente de navegador), com prompts, resposta ou erro, modelo
  pedido, o nome exato quando o provedor o informa, versão do CLI e versão/commit do litsynth.
- `record/responses.jsonl` e `record/http/`: cada resposta das bases, com data, pedido (sem chaves nem e-mail) e SHA-256.
  Buscas, snowballing e listas do grafo apontam para as suas respostas. PDFs entram só pelo hash.
- `record/embeddings.jsonl` e `record/texts.jsonl`: vetores usados na revisão longa e hash do texto extraído de cada artigo.
- No banco: decisões e respostas apontam para as chamadas (coluna `calls`, também nos CSVs); a tabela `history` guarda tudo o
  que foi gravado, inclusive alterações nos registros; cada versão diferente dos relatórios fica em `versions/`.
- `study map` com os mesmos dados repete as respostas às perguntas; `study map --force` pede respostas novas.

Para conferir e relatar:
- **`evidence.html`**: os números dos relatórios são ligações. Cada um abre os artigos por trás dele, com votos, motivos,
  respostas e citações. Números escritos pelo modelo no texto corrido não têm ligação.
- **`prisma.html`**: itens do PRISMA 2020 e do PRISMA-S preenchidos com o que está registrado, estratégias de busca, datas,
  totais e diagrama de fluxo. O que a ferramenta não sabe aparece como “Authors”. É apoio à escrita, não prova de conformidade.
- **`study replay [pacote.zip]`**: sem consultar bases nem modelos, refaz a partir do gravado os registros das buscas e do
  snowballing, as decisões, as respostas e os relatórios, e diz o que saiu igual, diferente ou não verificável (`replay.html`).
  Sem os PDFs, as respostas que dependem do texto completo não são verificáveis. Relatório gerado por outra versão da
  ferramenta, ou antes da última mudança no estudo, aparece como diferente.
- **`study stability FASE [--runs 2] [--sample 20]`**: pede de novo aos modelos as respostas de uma amostra, sem alterar o
  estudo, e mede quanto mudam (`stability.html`). Tem custo. Mede estabilidade, não acerto.
- **`study package [--pdfs]`**: `outputs/packages/<estudo>-<data>.zip` com banco, `record/`, saídas, configuração,
  `manifest.json` (versões da ferramenta e das bibliotecas, protocolo, esquema, modelos, hashes) e `SHA256SUMS`. Anote o SHA-256
  impresso ou deposite o zip (ex.: Zenodo) para provar que não mudou. **O pacote tem o banco inteiro, o chat, trechos dos
  artigos e respostas das bases: confira licenças (os termos do Scopus em especial) e conteúdo pessoal antes de compartilhar.**

Isto permite auditar o estudo e refazer os resultados a partir do gravado. Não garante que executá-lo de novo dê o mesmo:
os modelos variam e as bases mudam. O que foi feito com versões anteriores não tem respostas nem chamadas gravadas e aparece
como não verificável.

**Mapeamento** (Petersen): `study facets` (keywording e proposta) -> edite `facets.json` -> `study facets approve` -> `study classify`
-> amostra `classification` -> `study map`: `mapping.html`, gráficos SVG em `figures/`, `mapping.csv` e `.bib`. As contagens são do
código; só entram em categoria respostas com citação achada no texto.

Na qualidade não há desempate: quando os dois avaliadores divergem, o resumo do relatório informa quanto, a tabela mostra as
duas respostas (ex.: `yes/partial`) e a nota conta a mais baixa.

**Revisão sistemática** (`review`; Kitchenham), só com a triagem por texto completo conferida: `study quality` -> `study extract` -> amostras `quality` e
`extraction` -> `study review`: a revisão longa organizada pelas perguntas, em `review.html`, com metodologia, tabelas de qualidade e
extração e ameaças à validade. Não há metanálise.

Papéis na redação: o Candidate lê os artigos e escreve, o Advisor lê as fichas e o documento e orienta, o Reviewer revisa. Com mais de 30 estudos,
o `/auto` pergunta antes de escrever quantos discutir em detalhe; o Advisor recomenda um número (vendo só as contagens) e você
decide. Entram os de maior nota de qualidade (empate: o mais recente); os outros continuam nas tabelas de qualidade e de
extração, e o relatório declara a regra. Sem passar pelo `/auto`, vale `deep_limit` do `protocol.json` (60; 0: todos).

O fluxo antigo (`/plan`, `/run`) continua.

## PDFs, banco e resultados
- **PDFs:** `pdfs/` (nome = DOI ou `arxiv_<id>`); falhas em `pending.txt`. Baixou à mão? Solte em `inbox/` e rode `litsynth inbox`
  (ou `/inbox` no chat; a etapa `fetch` também importa): o artigo é identificado pelo nome (`<id>.pdf`, DOI com `_`), por DOI/arXiv/título
  no texto da 1ª página; PDFs inválidos ou não identificados ficam na inbox.
- **HTML do arXiv:** para PDFs do arXiv, o `fetch` (ou a revisão, nos já baixados) salva ao lado o HTML da mesma versão
  (`arxiv_<id>.html`), que preserva tabelas e fórmulas em LaTeX; quando existe, é o texto lido. Se o arXiv não tem, fica um
  `.nohtml` (apague para tentar de novo).
- **Como os modelos leem:** HTML do arXiv ou, sem ele, `pymupdf` por página -> trechos de 1200 caracteres -> embeddings (modelo de `[embedding]`) em `chunks` (SQLite; página 0 = HTML).
  O Candidate recebe só os trechos recuperados por campo e devolve valor + citação literal + página; o código reabre o PDF (e o HTML) e confere a
  citação; o Reviewer julga valor x citação. Só texto: sem OCR (PDF escaneado é rejeitado) nem leitura de figuras.
- **Resultados:** `litsynth.db` (candidatos, buscas, PDFs, evidências, revisões, conversa, planos),
  `plan.md`, `outputs/review.md`, `cache/` (respostas brutas das fontes). `litsynth export` (ou `/export`) gera em `outputs/`:
  `candidates.csv`, `evidence.csv`, `search_log.csv`, `references.bib` (include+maybe; o tipo @article/@inproceedings é heurístico) e
  `report.md` (plano, resumo, síntese e tabela de evidências com citação e página). O `.gitignore` do projeto ignora `pdfs/`, `inbox/`,
  `cache/`, `*.db`, `record/` e `outputs/packages/` (projetos criados antes desta versão: acrescente os dois últimos): faça backup
  à parte ou ajuste-o se quiser versionar.

## Diagnóstico e depuração
Princípio: **toda falha deixa evidência suficiente para ser corrigida sem rodar o comando de novo e sem acesso ao projeto.**
- `litsynth debug` gera `debug/bundle-<data>.md`: um pacote autossuficiente e **redigido de segredos** com contexto e comando, exceção com
  traceback, `doctor`, configuração, resumo do banco (PDFs que falharam, referências divergentes, chamadas de LLM recentes), eventos de erro,
  últimos eventos e os artefatos de falha. Em qualquer falha inesperada o pacote é gerado sozinho e o caminho é impresso. No chat: `/debug`.
- `litsynth doctor [--deep]` (`/doctor`) verifica versões, variáveis de ambiente (só presença/tamanho), banco, broker de modelos (e se os
  modelos configurados existem), embeddings, Chrome/CDP e proxy (túnel até IEEE, ACM e Elsevier); `--deep` faz uma consulta real ao Scopus e ao
  Semantic Scholar. `-v` imprime os eventos no stderr.
- `logs/events.jsonl`: um evento por comando, etapa, chamada LLM (modelo, tempo, tamanhos), requisição HTTP (fonte, URL, parâmetros, status,
  cabeçalhos de limite, corpo do erro) e tentativa de download; erros com traceback e contexto.
- `debug/artifacts/<data>-<run>-<nome>/`: o que existia no momento da falha. Download pelo navegador: estado da página (texto, links candidatos,
  screenshot) e o rastro de cada `fetch` dentro da aba (nível, URL, status, tipo, bytes). JSON inválido do modelo: prompts, respostas brutas
  de cada tentativa e o erro de validação.
- Segredos: valores de variáveis sensíveis e de qualquer `.env` carregado, cabeçalhos de autenticação, credenciais em URL e parâmetros de chave
  viram `<REDACTED:...>` antes de gravar. Os pacotes têm permissão 0600. Mesmo assim, revise antes de compartilhar fora da máquina.

## Verificação das referências
A etapa `verify` (`litsynth verify`, `/verify`; roda antes da síntese no `run`) consulta cada artigo include/maybe no **Scopus**
(por DOI ou título) e no **Semantic Scholar** (DOI, arXiv ID ou título) e compara título (similaridade ≥ 0,88), ano (±1, por causa de
preprint x publicação) e DOI. Status: `verified` (achado em ≥1 fonte com título e ano coerentes), `mismatch` (achado, mas diverge) ou
`unverified` (não achado). Erros de rede/limite (p.ex. 429 do Semantic Scholar sem chave) ficam registrados como erro e não contam como
verificação; configure `SEMANTIC_SCHOLAR_API_KEY` para evitar o limite. Só completa DOI/venue/ano vazios quando o título confere
quase exatamente; nunca sobrescreve. O resultado vai para a tabela `refcheck`, `outputs/refcheck.csv`, a coluna `ref_status` de
`candidates.csv`, o campo `note` do `references.bib` e a seção "Verificação das referências" do `report.md` (com contagem de citações
de cada base). Isso confere que a referência existe e os metadados batem; não confere se o conteúdo do artigo sustenta a afirmação.

## Chat com o Advisor

`litsynth chat` abre em tela cheia, com o Markdown do Advisor formatado e a conversa salva do projeto (as 100 últimas; `Ctrl+O`
traz todas).

| Tecla | Faz |
|---|---|
| `Enter` / `Ctrl+J` | envia / quebra a linha (colar vários parágrafos não envia) |
| `Tab` | completa comandos, opções e caminhos do `/read`; repita para alternar |
| `PgUp` / `PgDn` ou mouse | rolam a conversa |
| `Ctrl+F`, `Enter`, `Esc` | busca (da mais recente para a mais antiga) |
| selecionar com o mouse | copia o trecho (no `tmux`, para o buffer dele: cole com `prefixo ]`) |
| `Ctrl+Y` | copia a última resposta inteira |
| `Ctrl+C` | interrompe a resposta ou o comando; ocioso, duas vezes sai |

As perguntas dos comandos (`/run`, `/auto`...) aparecem na própria tela; responda na caixa de baixo. No `/auto`, a opção de editar um
arquivo pede que você o edite em outro terminal. `litsynth chat --plain` usa o modo antigo, em texto simples.

Para a cópia chegar à área de transferência do seu computador por SSH, o terminal precisa aceitar a sequência OSC 52; dentro do
`tmux`, isso também exige `set -s set-clipboard on`. Segurar `Shift` ao selecionar usa a seleção do próprio terminal.

Digitar `/` mostra os comandos. Texto livre vai para o Advisor, que
pergunta, recomenda e aponta riscos. Comandos: `/plan` (consolida a conversa em plano estruturado, rascunho), `/show`, `/approve`,
`/run [etapas] [--force] [-y]` (pede confirmação), `/outline`, `/status`, `/open [relatório]`, `/clear`, `/help`, `/quit`. Novos comandos entram em
`COMMANDS` em `src/litsynth/chat.py` com o decorador `@command`.

**Panorama e decisão:** depois da busca, da triagem das bases, do snowballing e do mapeamento, o `/auto` mostra o resultado e
pergunta para onde seguir: Enter continua, `a` abre o relatório, `p` pausa, ou você escreve o que quer mudar (consultas, anos,
critérios, métodos) e o Advisor ajusta o protocolo para você aprovar. O panorama (`landscape-base.html` e
`landscape-snowball.html`; `/study explore` refaz, `/open panorama` abre) cobre tudo o que cada parte devolveu, não só os
incluídos: anos, o que a seleção fez, mapa interativo de temas, palavras-chave e termos por ano, veículos, tipos de documento,
autores, instituições, países, pares de coautores, mais citados, a rede de citações e um CSV. A **rede de citações** cobre todo o
conjunto: um grafo em espiral com os mais citados no centro (controle do mínimo de citações à mostra, cor por tema ou pelo que a
seleção fez, zoom, busca e referências), citações entre temas, os mais citados que ficaram fora e os trabalhos citados por vários
registros que a busca não trouxe. As listas de referências são pedidas em lote ao Semantic Scholar e ao OpenAlex (só o que
falta; alguns minutos na primeira vez), sem mudar o estudo; preprints recentes muitas vezes não têm lista. Nada disso usa
modelos de linguagem: vem do banco, dessas listas, das respostas do Scopus já gravadas (por isso palavras-chave, afiliações e identificação de autores só cobrem registros do Scopus) e
dos embeddings locais dos resumos. A primeira vez calcula os vetores (na CPU, pode demorar). Temas são agrupamentos
automáticos para orientar a leitura, não uma classificação validada.

**Preprints do arXiv:** o arXiv só serve para obter o artigo. Antes da triagem por título, a ferramenta procura no OpenAlex a
versão publicada (em lote, só com o ID do arXiv) e passa a usar o venue, o ano e o DOI dela, guardando o que havia. Quando nada é
achado, o registro segue como preprint. Num estudo em andamento, `study resolve` faz a troca e mostra quantos mudam de ano,
entram ou saem da faixa de anos e já existem na base com o mesmo DOI; com `--force`, consulta de novo os que seguem preprint. Com
`--merge`, funde os que são o mesmo artigo (preprint e versão publicada com o mesmo DOI): fica o registro com mais trabalho gravado, que
recebe os identificadores e as buscas do outro; o outro deixa os estudos, mas não é apagado.

**Alcance do mapeamento:** por padrão ele cobre os mesmos artigos da análise. Com `/study set alcance todos`, cobre todos os
elegíveis, sem o corte da seleção por prioridade, mais os aceitos por título e resumo que não têm decisão por texto completo
(sem PDF ou não lidos); o relatório diz quantos são. Com `/study set leitura resumo`, classifica só por título e resumo (muito
mais barato); com `leitura trechos`, manda ao modelo o título, o resumo e só os trechos do texto mais parecidos com cada
faceta (embeddings, ~20 mil caracteres; indexar leva cerca de 9 s por artigo na primeira vez; em teste reencontrou 78% das categorias do texto completo, contra 89% do texto completo repetido); o padrão, `texto`, usa o texto completo quando há. Antes de começar o mapeamento, o `/auto` pergunta qual leitura usar e mostra o consumo de cada uma. As leituras são guardadas à parte, e trocar de modo não
apaga nenhuma. `study mapcheck [N]` classifica pelo resumo artigos já classificados pelo texto e mede, por faceta, quanto
concordam (`mapping-reading.html`, `/open comparacao`); rode antes de decidir pela leitura por resumo. No mapeamento que cobre
mais que a seleção, o grafo de citações usa as listas em lote (Semantic Scholar e OpenAlex), sem gastar cota do Scopus.

**Perguntas sobre os artigos:** `/ask <pergunta>` (ou `litsynth ask "..."`) responde com o texto dos artigos incluídos no
estudo. O Advisor recebe só a pergunta e o resumo do protocolo e propõe os termos de busca; o código acha os trechos por
embeddings; o Candidate responde só com eles, com uma citação literal por afirmação; e o código confere se cada citação está no
trecho (a que não estiver aparece como `NÃO CONFERIDO`). Parágrafos da revisão e do mapeamento aparecem à parte, como texto
gerado, e artigos fora da resposta cujo resumo se parece com a pergunta são listados com o motivo (excluído, não priorizado...).
`--check` pede ao Reviewer que confira se as citações sustentam as afirmações; `--new` esquece as duas perguntas anteriores;
`--study NOME` escolhe o estudo. A primeira pergunta indexa os resumos e os artigos que faltam (na CPU, pode demorar; só o que
for novo depois). Com embeddings de um serviço hosted, esse texto é enviado a ele. Achar a citação prova que a frase existe, não
que a conclusão está certa, e a resposta cobre só os trechos recuperados.

**Arquivos:** o Advisor não acessa o disco (recebe texto não confiável, então os modelos rodam sem ferramentas). Para mostrar um
arquivo, use `/read <arquivo> [pergunta]`: texto, Markdown, código ou PDF, até 60 mil caracteres por arquivo; o conteúdo fica na
conversa e é enviado ao provedor do modelo. Arquivos com cara de credencial são recusados, mas confira o que vai enviar.

## Credenciais
Fora do git. Variáveis no `.env` do projeto ou em outros arquivos listados em `[env] files` do `litsynth.toml` (carregados sem copiar
segredos): `ELSEVIER_API_KEY` (apelido `SCOPUS`), `SEMANTIC_SCHOLAR_API_KEY` (apelido `SEMANTIC_SCHOLAR`), `OPENALEX_API_KEY`,
`PROXY_USER`/`PROXY_PASS` (apelidos `PUCRS_USER`/`PUCRS_PASS`), `OPENALEX_EMAIL` (opcional), `ARXIV_CONTACT` (e-mail ou URL que vai no User-Agent das consultas ao arXiv; opcional, reduz bloqueios; o arXiv pede 1 requisição a cada 3 s e a ferramenta espera esse intervalo entre processos e repete com espera quando ele recusa com 403/429/503). Como obter as chaves: passo 4 da
instalação.

## Estado (2026-11-22)
Testado de ponta a ponta com modelos locais (Qwen3.8-27B, Gemma 4, bge-m3) em 5 artigos: plano, OpenAlex/arXiv,
triagem, download (arXiv + IEEE via navegador), índice, extração com citação literal verificada, revisão e síntese citada.
Scopus testado (25 resultados via proxy, cache). Em 2026-11-27: extração, revisão e síntese em três papéis com os modelos hosted
(1 artigo). **Não testado:** lote grande de downloads, ACM no fluxo completo.

## Licença

Copyright (C) 2026 Társio Onofrio.

O litsynth é software livre: pode ser redistribuído e modificado nos termos da GNU Affero General Public License, versão 3 ou
posterior (`AGPL-3.0-or-later`), publicada pela Free Software Foundation. É distribuído sem nenhuma garantia. Texto completo em
[LICENSE](LICENSE). As dependências têm licenças próprias; o PyMuPDF, usado para ler os PDFs, é distribuído sob AGPL ou licença
comercial.
