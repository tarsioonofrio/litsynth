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
2. **Todo o resto (IEEE, ACM, demais editoras):** agente de visão sobre o Chrome já aberto e autenticado (CDP, `tools/fetch/browser.py`).
   Loop screenshot → modelo com visão → ação JSON (goto/click/scroll/type/done/fail), máx. 10 passos, ≥3 s entre passos.
   Quando a página vira um PDF, os bytes são baixados com os cookies da sessão (`context.request`), evitando o visualizador do Chrome.
   Login institucional (CAFe/MFA) é sempre manual; o agente nunca insere credenciais e devolve `pending` se encontrar login/captcha.
3. **Validação** (`validate.py`) depois de cada download: assinatura `%PDF`, tamanho, abre no pymupdf, texto extraível. PDF inválido não entra no índice.
4. Falhas → `pending.txt`; o usuário solta o PDF em `inbox/`.

Os scripts determinísticos de CDP do repo antigo ficam só como referência; não serão portados.

## Pendências
- Confirmar modelo com visão servido pelo broker.
- Escolher o modelo de embedding com um teste de recuperação (recall@k) sobre os seeds.
- Medir taxa de sucesso e tempo do agente de visão em ~10 papers IEEE/ACM; sem baseline determinístico, definir o que é aceitável (ex.: ≥70% sem intervenção).
- Confirmar o modelo com visão no broker e se o formato `image_url` é aceito.
