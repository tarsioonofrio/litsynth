# lit-review

Pesquisa de estado da arte com modelos open-weight locais.
O usuário conversa só com o **Advisor**; um orquestrador em Python executa o **Candidate**
e o **Reviewer** sobre ferramentas determinísticas. Estado em um SQLite por tópico.

## Fluxo
Advisor (pergunta → `Task` JSON, aprovada pelo usuário) → search (Scopus, OpenAlex, arXiv)
→ screen → fetch (PDFs; IEEE/ACM via Chrome CDP) → index → extract (citação literal verificada)
→ review (gate) → verify → synthesize (revisão de estado da arte em inglês, escrita em partes).

## Princípios
- Somente modelos open-weight (LLMs, embeddings, reranker), todos locais.
- Sem LangGraph/CrewAI: laço próprio, etapas `estado -> estado`, tudo registrado em `runs`.
- Modelos via endpoint OpenAI-compatível (`LLM_BASE_URL`).
- Cada valor extraído precisa de citação literal encontrada no texto do PDF; senão, `null`.
- Download autenticado só com acesso institucional do usuário, em ritmo humano.

Ver `AGENTS.md` e `docs/DESIGN.md`.

## Uso

```bash
uv tool install ~/repos/lit-review        # instala o comando `lit-review`
mkdir meu-topico && cd meu-topico
lit-review init                            # lit-review.toml, .env, plan.md, lit-review.db, pdfs/ inbox/ cache/ outputs/
lit-review chat                           # conversa com o Advisor, estrutura o plano, aprova e roda (recomendado)
lit-review plan "sua pergunta de pesquisa" # alternativa não interativa: Advisor -> plano estruturado (plan.md)
lit-review approve                         # você aprova o plano
lit-review run                             # search -> screen -> fetch -> index -> extract -> review -> verify -> synthesize (retomável)
```

Etapas avulsas: `search <scopus|openalex|arxiv> "query"`, `screen`, `fetch <doi|arxiv|url>` / `fetch --all`, `index`,
`extract`, `review`, `verify`, `status`, `inbox`, `export`. Navegador para IEEE/ACM: `lit-review browser start --proxy host:porta`
(credenciais do proxy em `PROXY_USER`/`PROXY_PASS`).
Se o site do editor falha, o `fetch` procura no arXiv um preprint com o mesmo título (fica marcado nas referências). Scopus: `ELSEVIER_API_KEY` no `.env` do projeto.

## A revisão (etapa `synthesize`)
Documento em inglês em `outputs/review.md` (+ `review.bib` e `review_checks.md`), escrito com todos os artigos include/maybe com PDF:
1. **Ficha** de cada artigo lendo o texto completo; resultados só entram com citação literal achada no PDF ou no HTML. Artigos fora do tema saem
   (listados no Apêndice A).
2. **Sumário** por famílias de método em `outputs/outline.json`. No chat, `/outline` mostra (e `/outline <instruções>` refaz); dá para editar o
   arquivo antes de `/run synthesize`.
3. **Redação** por seção, com citações restritas aos artigos fornecidos ao modelo.
4. O **Reviewer** confere cada parágrafo citado contra as fontes (e o código confere números); há uma rodada de correção, e o que sobrar
   vai para `review_checks.md`.
5. Metodologia, tabelas comparativas, referências e apêndices são montados pelo código.

Demora horas com dezenas de artigos. Tudo fica salvo no banco: interrompeu, rode `/run synthesize` de novo e continua.

## PDFs, banco e resultados
- **PDFs:** `pdfs/` (nome = DOI ou `arxiv_<id>`); falhas em `pending.txt`. Baixou à mão? Solte em `inbox/` e rode `lit-review inbox`
  (ou `/inbox` no chat; a etapa `fetch` também importa): o artigo é identificado pelo nome (`<id>.pdf`, DOI com `_`), por DOI/arXiv/título
  no texto da 1ª página; PDFs inválidos ou não identificados ficam na inbox.
- **HTML do arXiv:** para PDFs do arXiv, o `fetch` (ou a revisão, nos já baixados) salva ao lado o HTML da mesma versão
  (`arxiv_<id>.html`), que preserva tabelas e fórmulas em LaTeX; quando existe, é o texto lido. Se o arXiv não tem, fica um
  `.nohtml` (apague para tentar de novo).
- **Como os modelos leem:** HTML do arXiv ou, sem ele, `pymupdf` por página -> trechos de 1200 caracteres -> embeddings bge-m3 em `chunks` (SQLite; página 0 = HTML).
  O Candidate recebe só os trechos recuperados por campo e devolve valor + citação literal + página; o código reabre o PDF (e o HTML) e confere a
  citação; o Reviewer julga valor x citação. Só texto: sem OCR (PDF escaneado é rejeitado) nem leitura de figuras.
- **Resultados:** `lit-review.db` (candidatos, buscas, PDFs, evidências, revisões, todas as chamadas LLM em `runs`, conversa, planos),
  `plan.md`, `outputs/review.md`, `cache/` (respostas brutas das fontes). `lit-review export` (ou `/export`) gera em `outputs/`:
  `candidates.csv`, `evidence.csv`, `search_log.csv`, `references.bib` (include+maybe; o tipo @article/@inproceedings é heurístico) e
  `report.md` (plano, resumo, síntese e tabela de evidências com citação e página). O `.gitignore` do projeto ignora `pdfs/`, `inbox/`,
  `cache/` e `*.db`: faça backup à parte ou ajuste-o se quiser versionar.

## Diagnóstico e depuração
Princípio: **toda falha deixa evidência suficiente para ser corrigida sem rodar o comando de novo e sem acesso ao projeto.**
- `lit-review debug` gera `debug/bundle-<data>.md`: um pacote autossuficiente e **redigido de segredos** com contexto e comando, exceção com
  traceback, `doctor`, configuração, resumo do banco (PDFs que falharam, referências divergentes, chamadas de LLM recentes), eventos de erro,
  últimos eventos e os artefatos de falha. Em qualquer falha inesperada o pacote é gerado sozinho e o caminho é impresso. No chat: `/debug`.
- `lit-review doctor [--deep]` (`/doctor`) verifica versões, variáveis de ambiente (só presença/tamanho), banco, broker de modelos (e se os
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
A etapa `verify` (`lit-review verify`, `/verify`; roda antes da síntese no `run`) consulta cada artigo include/maybe no **Scopus**
(por DOI ou título) e no **Semantic Scholar** (DOI, arXiv ID ou título) e compara título (similaridade ≥ 0,88), ano (±1, por causa de
preprint x publicação) e DOI. Status: `verified` (achado em ≥1 fonte com título e ano coerentes), `mismatch` (achado, mas diverge) ou
`unverified` (não achado). Erros de rede/limite (p.ex. 429 do Semantic Scholar sem chave) ficam registrados como erro e não contam como
verificação; configure `SEMANTIC_SCHOLAR_API_KEY` para evitar o limite. Só completa DOI/venue/ano vazios quando o título confere
quase exatamente; nunca sobrescreve. O resultado vai para a tabela `refcheck`, `outputs/refcheck.csv`, a coluna `ref_status` de
`candidates.csv`, o campo `note` do `references.bib` e a seção "Verificação das referências" do `report.md` (com contagem de citações
de cada base). Isso confere que a referência existe e os metadados batem; não confere se o conteúdo do artigo sustenta a afirmação.

## Chat com o Advisor
Texto colado com vários parágrafos vira uma única mensagem (Enter envia; Ctrl+J quebra a linha; Ctrl+C interrompe e, duas vezes seguidas, sai).
Digitar `/` mostra os comandos; Tab completa comandos, etapas do `/run` e opções.

`lit-review chat` abre uma conversa (com streaming; o histórico fica no SQLite e é retomado). Texto livre vai para o Advisor, que
pergunta, recomenda e aponta riscos. Comandos: `/plan` (consolida a conversa em plano estruturado, rascunho), `/show`, `/approve`,
`/run [etapas] [--force] [-y]` (pede confirmação), `/outline`, `/status`, `/clear`, `/help`, `/quit`. Novos comandos entram em
`COMMANDS` em `src/lit_review/chat.py` com o decorador `@command`.

## Credenciais
Fora do git. Variáveis no `.env` do projeto ou em outros arquivos listados em `[env] files` do `lit-review.toml` (carregados sem copiar
segredos): `ELSEVIER_API_KEY` (apelido `SCOPUS`), `PROXY_USER`/`PROXY_PASS` (apelidos `PUCRS_USER`/`PUCRS_PASS`), `OPENALEX_EMAIL` (opcional).

## Estado (2026-11-22)
Testado de ponta a ponta com modelos locais (Qwen3.8-27B, Gemma 4, bge-m3) em 5 artigos: plano, OpenAlex/arXiv,
triagem, download (arXiv + IEEE via navegador), índice, extração com citação literal verificada, revisão e síntese citada.
Scopus testado (25 resultados via proxy, cache). **Não testado:** OpenScholar-8B e reranker (não servidos no broker; a síntese usa o modelo
configurado em `models.synth`), lote grande de downloads, ACM no fluxo completo.
