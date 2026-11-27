# Design

## Papéis
| Papel | Modelo (padrão) | Função |
|---|---|---|
| Advisor | Claude Sonnet (hosted) | Conversa com o usuário e converte a pergunta em `Task` estruturada. |
| Candidate | DeepSeek V4.1 Flash via OpenCode Go (hosted) | Triagem e extração. |
| Reviewer | GPT-6 Luna, esforço alto, via Codex (hosted) | Confere se cada citação sustenta o valor. |
| Navegador | Qwen3.8-27B (local) | Só quando o download direto falha. |

Síntese (nov/2026; substitui o plano de usar OpenScholar-8B): revisão longa em inglês (`agents/survey.py`). O Candidate lê os
artigos e redige, o Advisor edita cada parte e o documento inteiro, o Reviewer confere parágrafo a parágrafo e os defeitos voltam
ao Advisor (até 3 conferências). Tabelas, metodologia e referências são geradas pelo código.

## Política de modelos
Desde nov/2026, modelos **hosted são permitidos**, inclusive embeddings (antes: somente open-weight local). Cada papel é
configurável (`provedor:modelo[@esforço]`) e o modelo usado em cada chamada fica registrado (`runs`, eventos).

Hosted passa pelo CLI oficial (`backends.py`), sem criar harness: o orquestrador continua sendo o nosso. Isolamento: pasta
temporária, sem ferramentas (Claude: `--tools ""` e `--safe-mode`; Codex: todas as features desligadas, falhando se não for
possível garantir; OpenCode: agente com `deny` em tudo e configuração global vazia), sem chaves de API no ambiente.

Embeddings: BGE-M3 local por padrão; hosted via `[embedding]`. Trocar de modelo exige reindexar (verificado na busca).

## Orquestrador
Máquina de estados lendo a etapa atual do SQLite (retomável). Gate: `synthesize` só roda com
`review.status = pass`; reprovação devolve a lista de defeitos ao Candidate, máx. N rodadas.

## Fontes
Scopus (descoberta primária; cache por hash, ≤2 req/s, backoff em 429), OpenAlex, arXiv, Semantic Scholar.

## PDFs
1. **arXiv:** HTTP direto (`tools/fetch/arxiv.py`, ≥3 s entre requisições).
2. **Editoras (IEEE, ACM, ...), no Chromium dedicado com CDP e proxy institucional:**
   1. *Caminho direto, sem LLM:* o DOI é resolvido em Python, a página abre numa aba e um `fetch()` dentro da aba
      (mesmo proxy e cookies) segue links/iframes de PDF até 3 saltos. Testado: IEEE e ACM, ~20-35 s por PDF.
   2. *Fallback com agente* (`browser-use` + LLM local): só se o caminho direto falhar; o agente navega e informa URLs de
      PDF, e o código baixa e valida. (No teste, o agente sozinho salvou o HTML do visualizador em vez do PDF.)
   O login institucional manual (CAFe/MFA) só é necessário se o proxy não bastar; no ACM bastou o proxy.
   **Proxy:** `tools/proxy.py` é um encaminhador local que injeta a autenticação (sem extensão no navegador: o Cloudflare
   do ACM bloqueava com "incompatible browser extension"); `challenges.cloudflare.com` sai direto (`--proxy-bypass-list`).
   Atenção: um perfil do Chromium que já rodou com extensão de proxy guarda essa configuração e ignora `--proxy-server`
   (sintoma: `ERR_INVALID_AUTH_CREDENTIALS`); use um perfil novo.
3. **Validação** (`validate.py`) depois de cada download: assinatura `%PDF`, tamanho, abre no pymupdf, texto extraível. PDF inválido não entra no índice.
4. Falhas → `pending.txt`; o usuário solta o PDF em `inbox/`.

Os scripts determinísticos de CDP do repo antigo ficam só como referência; não serão portados.

## Pendências
- Confirmar modelo com visão servido pelo broker.
- Escolher o modelo de embedding com um teste de recuperação (recall@k) sobre os seeds.
- Medir taxa de sucesso e tempo do agente de visão em ~10 papers IEEE/ACM; sem baseline determinístico, definir o que é aceitável (ex.: ≥70% sem intervenção).
- Confirmar o modelo com visão no broker e se o formato `image_url` é aceito.
