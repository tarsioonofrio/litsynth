# Design

## Papéis
| Papel | Modelo (padrão) | Função |
|---|---|---|
| Advisor | Qwen3.8-27B | Converte a pergunta do usuário em `Task` estruturada; resume o resultado em português. |
| Candidate | Qwen3.8-27B | Executa search/screen/extract usando ferramentas. |
| Reviewer | Gemma 4 26B-A4B | Somente leitura; confere citações e aponta defeitos materiais. |
| Síntese | OpenScholar-8B + reranker | Escreve a síntese com citações a partir dos top-k trechos. |
| Fallback de download | modelo com visão (a definir) | Assume a página quando o script determinístico falha. |

Etapas são agrupadas por modelo para minimizar trocas no broker.

## Política open-weight
Todos os modelos usados têm pesos publicados e rodam localmente. Nenhum serviço hosted de modelo, embedding ou reranking.

| Função | Modelo | Licença dos pesos |
|---|---|---|
| Advisor / Candidate | Qwen3.8-27B | verificar no model card |
| Reviewer | Gemma 4 26B-A4B | termos do Gemma (pesos abertos, não OSI) |
| Síntese | OpenScholar-8B (base Llama 3.1) | licença Llama 3.1 (pesos abertos, não OSI) |
| Embeddings | BGE-M3 (padrão); alternativa Qwen3-Embedding-0.6B | MIT / Apache-2.0 (confirmar no card) |
| Reranker | OpenScholar_Reranker (0,6B); alternativa bge-reranker-v2-m3 | verificar |
| Fallback visual | a definir | — |

Embeddings na CPU ou em servidor pequeno (≤1 GB de VRAM), para não disputar a GPU com o 27B.
O nome do modelo de embedding fica registrado na tabela `meta`; trocar de modelo exige reindexar.
Não há benchmark próprio ainda: comparar BGE-M3 e Qwen3-Embedding num conjunto de perguntas do tópico antes de fixar.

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
