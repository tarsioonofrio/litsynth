"""Pacote de diagnóstico autossuficiente (redigido de segredos): permite corrigir o código sem rodar o comando de novo
e sem acesso ao projeto. Gerado por `lit-review debug` e automaticamente em qualquer falha inesperada."""
import json
import os
import platform
import sys
import time
import traceback
from pathlib import Path

from . import doctor, obs


def _db_section(root: Path) -> list[str]:
    from .db import connect
    out: list[str] = []
    con = connect(root / "lit-review.db")
    q = lambda sql, *a: con.execute(sql, a).fetchall()  # noqa: E731
    out.append("### Contagens")
    out.append("```json\n" + json.dumps({t[0]: con.execute(f"SELECT count(*) FROM {t[0]}").fetchone()[0]
                                       for t in q("SELECT name FROM sqlite_master WHERE type='table'")}, indent=1) + "\n```")
    out.append("### Etapas concluídas e plano")
    out.append("```json\n" + json.dumps({"meta": {r[0]: r[1] for r in q("SELECT key,value FROM meta")},
                                        "tasks": [dict(r) | {"json": r["json"][:1500]} for r in q("SELECT id,approved,json FROM tasks ORDER BY id DESC LIMIT 2")],
                                        "candidatos_por_status": {r[0]: r[1] for r in q("SELECT status,count(*) FROM candidates GROUP BY status")}},
                                       ensure_ascii=False, indent=1) + "\n```")
    out.append("### PDFs que falharam (últimos 20)")
    out.append("```json\n" + json.dumps([dict(r) for r in q(
        "SELECT p.candidate_id, c.title, c.doi, c.arxiv_id, p.source, p.status, p.error FROM pdfs p JOIN candidates c ON c.id=p.candidate_id "
        "WHERE p.status!='ok' ORDER BY p.rowid DESC LIMIT 20")], ensure_ascii=False, indent=1) + "\n```")
    out.append("### Verificação de referências com erro/divergência")
    out.append("```json\n" + json.dumps([dict(r) for r in q(
        "SELECT candidate_id, source, found, title_match, year_ok, doi_ok, note FROM refcheck WHERE found IS NULL OR found=0 OR note!='' LIMIT 20")],
        ensure_ascii=False, indent=1) + "\n```")
    out.append("### Evidências: verificadas / descartadas por motivo")
    out.append("```json\n" + json.dumps({"total": q("SELECT count(*) FROM evidence")[0][0],
                                        "verificadas": q("SELECT count(*) FROM evidence WHERE verified=1")[0][0],
                                        "notas_mais_comuns": [dict(r) for r in q("SELECT substr(note,1,60) AS nota, count(*) AS n FROM evidence WHERE note IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 8")]},
                                       ensure_ascii=False, indent=1) + "\n```")
    out.append("### Últimas 12 chamadas de LLM (tabela runs; prompt e resposta truncados)")
    out.append("```json\n" + json.dumps([{"id": r["id"], "stage": r["stage"], "model": r["model"], "secs": round(r["seconds"] or 0, 1),
                                          "prompt": (r["prompt"] or "")[:500], "response": (r["response"] or "")[:700]}
                                         for r in q("SELECT * FROM runs ORDER BY id DESC LIMIT 12")], ensure_ascii=False, indent=1) + "\n```")
    return out


def build(root: Path | None, cfg: dict | None, exc: BaseException | None = None, n_events: int = 150,
          out_path: Path | None = None, deep: bool = False) -> Path:
    L: list[str] = [f"# Pacote de diagnóstico do lit-review — {time.strftime('%Y-%m-%d %H:%M:%S')}", "",
                    "Autossuficiente e redigido de segredos: contém o necessário para diagnosticar e corrigir sem rodar o comando de novo.", ""]
    L += ["## 1. Contexto", "```json", json.dumps({"comando": " ".join(sys.argv), "cwd": os.getcwd(), "run_id": obs.RUN_ID,
                                                  "plataforma": platform.platform(), "projeto": str(root) if root else None},
                                                 ensure_ascii=False, indent=1), "```", ""]
    if exc is not None:
        L += ["## 2. Exceção que motivou este pacote", "```", "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)), "```", ""]
    try:
        L += ["## 3. Doctor (ambiente, broker, embeddings, Chrome, proxy, banco)", "```", doctor.render(doctor.run(root, cfg, deep)), "```", ""]
    except Exception as e:  # noqa: BLE001
        L += ["## 3. Doctor falhou", f"```\n{type(e).__name__}: {e}\n```", ""]
    if root:
        toml = root / "lit-review.toml"
        L += ["## 4. Configuração (lit-review.toml)", "```toml", toml.read_text() if toml.exists() else "(ausente)", "```", ""]
        try:
            L += ["## 5. Banco de dados"] + _db_section(root) + [""]
        except Exception as e:  # noqa: BLE001
            L += ["## 5. Banco de dados", f"```\nnão foi possível ler: {type(e).__name__}: {e}\n```", ""]
        for fname in ("pending.txt",):
            f = root / fname
            if f.exists():
                L += [f"## 6. {fname}", "```", "\n".join(f.read_text().splitlines()[-30:]), "```", ""]
        inbox = root / "inbox"
        if inbox.exists():
            L += ["## 7. inbox/", "```", "\n".join(f"{p.name}  {p.stat().st_size} B" for p in sorted(inbox.iterdir())[:50]) or "(vazia)", "```", ""]
    events = obs.read_events(n_events)
    errors = [e for e in events if e.get("kind") == "error"]
    L += [f"## 8. Eventos de erro ({len(errors)}) com traceback completo", "```json", json.dumps(errors[-12:], ensure_ascii=False, indent=1), "```", ""]
    L += [f"## 9. Últimos {min(len(events), 100)} eventos", "```json",
          "\n".join(json.dumps(e, ensure_ascii=False) for e in events[-100:]), "```", ""]
    arts = sorted((obs.debug_dir() / "artifacts").glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)[:6] if (obs.debug_dir() / "artifacts").exists() else []
    L += ["## 10. Artefatos de falha (mais recentes)"]
    for a in arts:
        L.append(f"### {a}")
        for f in sorted(a.iterdir()):
            if f.suffix in (".png", ".jpg"):
                L.append(f"- {f.name} (imagem, {f.stat().st_size} B): {f}")
            else:
                txt = f.read_text(errors="replace")
                L.append(f"- {f.name} ({len(txt)} caracteres):\n```\n{txt[:3500]}\n```")
    L += ["", "## 11. Como usar este pacote",
          "- Procure o `where` do erro na seção 8 (p.ex. `fetch.direct`, `http.scopus`, `llm.chat`) e o módulo correspondente em `src/lit_review/`.",
          "- Respostas brutas de modelo, páginas do navegador e tentativas de HTTP estão nos artefatos (seção 10) e eventos (seção 9).",
          "- O comando que falhou está na seção 1; a causa raiz costuma estar no evento imediatamente anterior ao primeiro erro."]
    text = obs.redact("\n".join(L))
    out_path = out_path or (obs.debug_dir() / f"bundle-{time.strftime('%Y%m%d-%H%M%S')}-{obs.RUN_ID}.md")
    out_path.write_text(text, encoding="utf-8")
    out_path.chmod(0o600)
    obs.event("bundle", path=str(out_path), had_exception=exc is not None)
    return out_path
