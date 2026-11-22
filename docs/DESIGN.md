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
1. Abertos: arXiv/Unpaywall/OpenAlex.
2. IEEE/ACM: Playwright via CDP no Chrome já autenticado (módulo determinístico por editora).
3. Fallback: agente de visão atrás de `BrowserAgent.fetch(url)`.
4. Falhas → `pending.txt`; usuário coloca o PDF em `inbox/`.

## Pendências
- Confirmar modelo com visão servido pelo broker.
- Escolher o modelo de embedding com um teste de recuperação (recall@k) sobre os seeds.
- Testar taxa de sucesso (script vs. agente) em ~10 papers IEEE/ACM.
