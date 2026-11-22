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
- Testar taxa de sucesso (script vs. agente) em ~10 papers IEEE/ACM.
