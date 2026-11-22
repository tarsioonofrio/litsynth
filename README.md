# lit-review

Pesquisa de estado da arte com modelos open-weight locais.
O usuário conversa só com o **Advisor**; um orquestrador em Python executa o **Candidate**
e o **Reviewer** sobre ferramentas determinísticas. Estado em um SQLite por tópico.

## Fluxo
Advisor (pergunta → `Task` JSON, aprovada pelo usuário) → search (Scopus, OpenAlex, arXiv)
→ screen → fetch (PDFs; IEEE/ACM via Chrome CDP) → index → extract (citação literal verificada)
→ review (gate) → synthesize (OpenScholar-8B + reranker) → resumo do Advisor.

## Princípios
- Somente modelos open-weight (LLMs, embeddings, reranker), todos locais.
- Sem LangGraph/CrewAI: laço próprio, etapas `estado -> estado`, tudo registrado em `runs`.
- Modelos via endpoint OpenAI-compatível (`LLM_BASE_URL`).
- Cada valor extraído precisa de citação literal encontrada no texto do PDF; senão, `null`.
- Download autenticado só com acesso institucional do usuário, em ritmo humano.

Ver `AGENTS.md` e `docs/DESIGN.md`.
