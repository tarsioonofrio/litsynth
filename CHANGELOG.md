# Versões

Para ver o que está instalado: `lit-review --version`. Para atualizar: `lit-review update`.

## Não lançado

- arXiv: intervalo de 3 s também entre processos, nova tentativa com espera quando recusa (403/429/503) e `ARXIV_CONTACT` no User-Agent.
- `/auto` não retira mais uma base por erro de acesso ou cota: pausa sem mudar o protocolo.
- O Advisor passa a ver a saída dos comandos de diagnóstico que você rodou (`/doctor`, `/status`, `/show`, `/study show|quota|count|resolve|select|set`...), sem segredos e limitada a 8 mil caracteres.
- Antes do mapeamento o `/auto` pergunta o tamanho da base dele (todos os aceitos ou só os selecionados da revisão, com os números de cada um); antes da revisão, o tamanho da base dela (corte por prioridade). Com os dois métodos, o número da parada do mapeamento deixa de mexer na revisão.
- Download dos PDFs: o que já falhou não é tentado de novo na mesma execução nem na seguinte (`study fetch --force` repete); uma editora (prefixo do DOI) com 5 falhas seguidas e nenhum PDF fica de lado na rodada; os que faltam vão para `outputs/<estudo>/pdfs_faltando.csv` (título, DOI, link e nome do arquivo para `inbox/`).
- Mudar pergunta, perguntas de pesquisa, inclusão ou exclusão descarta a triagem: a tela de aprovação do plano mostra o que mudou e quantas decisões se perdem, pede "refazer" para confirmar e oferece `r` (voltar ao aprovado); `study revert` faz o mesmo. O Advisor passou a avisar disso e a propor caminhos que preservam a triagem, e o ajuste do plano em linguagem comum não reescreve os critérios depois da triagem.
- Leitura do mapeamento aceita `completo`.
- Preprints do arXiv passam a ter venue, ano e DOI da versão publicada (OpenAlex, em lote), e o ID do arXiv fica só para achar
  o PDF. Em estudo novo isso acontece antes da triagem por título; num estudo em andamento, `study resolve` troca e mostra quantos
  registros mudam de ano, entram ou saem da faixa e já existem na base com o mesmo DOI. O arXiv também passa a trazer o DOI que os
  autores informam. `study resolve --merge` funde o preprint e a versão publicada que já estavam na base como dois registros
  (fica o que tem mais trabalho gravado; o outro sai dos estudos sem ser apagado).
- Antes de começar o mapeamento, o `/auto` pergunta como ler os artigos (`t` texto completo, `e` só trechos escolhidos por
  embeddings, `r` só título e resumo) e mostra o consumo de cada modo lado a lado. Novo `study set leitura trechos`; as respostas de
  cada modo ficam à parte e o relatório declara qual foi usado.
- Projeto novo com Claude e Codex, sem OpenCode: Advisor `claude:sonnet`, Candidate `codex:gpt-6-luna@high` e Reviewer
  `claude:haiku` (antes o Haiku escrevia e o Luna revisava).
- O mapeamento pode ter alcance próprio (`study set alcance todos`) e classificar só por título e resumo
  (`study set leitura resumo`); novo `study mapcheck` compara as duas leituras por faceta.
- Panorama de cada parte do levantamento (`study explore`, `/open panorama`) com tabelas, gráficos interativos e mapa de temas, e
  parada no `/auto` depois da busca, da triagem, do snowballing e do mapeamento para decidir para onde seguir.
- No panorama, rede de citações de todo o levantamento: grafo interativo, citações entre temas, mais citados fora da seleção e
  trabalhos que a busca não trouxe.
- Novo `/ask` (`litsynth ask`): perguntas sobre os artigos incluídos, respondidas pelo Candidate com orientação do Advisor, a
  partir de trechos recuperados por embeddings, com citações literais conferidas pelo código e `--check` para o Reviewer.
- Relatórios interativos: no grafo de citações, referências ao passar o mouse, painel com quem cita e o que é citado, zoom,
  arrastar, busca e tela cheia; nos gráficos do mapeamento, os estudos de cada barra ou bolha com o trecho conferido; citações
  com a referência ao passar o mouse, menu entre os relatórios, seção atual no sumário e tabelas com ordenação e filtro.
- Novo `/open` (`litsynth open`): abre o relatório no navegador, refazendo o HTML desatualizado.
- Uma mudança só de formatação do HTML não cria mais uma versão em `versions/`.
- A pausa por cota passa a valer também para o Codex (no limite da janela e na recusa) e para o OpenCode Go (na recusa, com
  nova tentativa a cada 15 minutos). Limite que não volta na janela de 5 h para a etapa, em vez de marcar itens como falhos.
- `study html` não refaz mais o `slr.html` antigo quando já existe `review.md`, e diz qual é a revisão atual.
- Ajustes pedidos na reorganização passam a ser aplicados trecho por trecho, e a linguagem de rascunho ("the notes",
  "the supplied material") é reescrita no fim, sem mudar números nem citações.
- Corrige a redação que duplicava seções (e podia copiar uma linha de tabela cortada) quando a reorganização pedia texto
  novo: reescritas da própria seção agora ficam de fora, com aviso, e o contexto não é mais cortado no meio da linha.
- Relatórios no padrão de revista eletrônica: sumário lateral, tabelas e figuras numeradas, citações em faixas, referências
  no estilo numérico com links de busca e tabelas longas em material suplementar.
- Relatórios em HTML com aparência de artigo: citações ligadas às referências, DOI e arXiv clicáveis, códigos internos
  ("P21") trocados pelo número da referência e impressão em A4. Novo `study html` refaz o HTML sem chamar modelos.
- Licença AGPL-3.0-or-later.
- Repositório renomeado para `litsynth` e aberto; o histórico foi reescrito para retirar artigos em PDF versionados por engano.
  Clones antigos precisam ser refeitos.
- Opção sem revisor (`reviewer = "none"`), oferecida ao criar o projeto quando só um programa de modelos está pronto: uma
  avaliação por artigo, citações conferidas pelo Advisor e a ausência do segundo avaliador declarada nos relatórios.
- Quem só tem o Codex passa a usar o `gpt-6.1-terra@high` como Advisor (Candidate e Reviewer continuam no `gpt-6-luna`).
- Vários comandos colados no chat rodam um por linha, parando no primeiro erro e antes de aprovar facetas recém-propostas.
- A revisão passa a se chamar `review`: método `review`, comando `study review` e arquivos `review.md/.html`. `slr` continua
  aceito, e estudos antigos mantêm o `slr.html` até a revisão ser escrita de novo.
- **A ferramenta passa a se chamar litsynth** (comando `litsynth`; arquivos `litsynth.toml`, `litsynth.db`,
  `~/.config/litsynth/env`; variáveis `LITSYNTH_*`). Projetos, credenciais, modelos baixados e variáveis do nome `lit-review`
  continuam sendo lidos, sem renomear nada. Quem já tinha instalado: depois de atualizar, na pasta do clone,
  `uv tool uninstall lit-review && uv tool install --editable .`.
- `study set` edita qualquer campo do `protocol.json` e do `facets.json`, com validação, versão e motivo; o Advisor pode
  propor a mudança no chat, que mostra o antes e depois e pede confirmação.
- Grafo de citações circular: os mais citados ao centro, um anel por número de citações; a figura se ajusta à largura da página.
- A parada com estimativa passa a valer também antes das triagens por título e por texto completo, mostra o consumo para outras
  quantidades de artigos e aceita um número para limitar quantos seguem (seleção por prioridade).
- As estimativas (`study quota` e a parada antes de cada etapa) passam a dizer quanto da janela de 5 horas cada assinatura
  deve consumir (Claude, Codex e OpenCode Go), com o já usado onde dá para consultar sem gastar tokens.
- Antes de começar a busca em bases, cada rodada de snowballing, o mapeamento e a revisão, o `/auto` mostra o consumo estimado e
  espera o Enter, também no modo autônomo.
- Relatório único `report.html`, com seções separadas para busca em bases, snowballing, mapeamento e revisão.
- `study quota [N ...]`: estima a cota do Claude que falta para diferentes quantidades de estudos (janelas de 5 h, pausas e
  semanas). A estimativa também aparece na parada de volume e na seleção por prioridade.
- Cota do Claude: ao chegar a 80% da janela de 5 horas (`[quota] five_hour` no `lit-review.toml`), as chamadas esperam a
  renovação e continuam sozinhas; se a janela acabar no meio, a chamada é repetida depois. Com a cota semanal esgotada, a etapa
  para com a data de renovação.
- Só com o Claude, o Reviewer padrão passa a ser `claude:haiku`, o mesmo modelo do Candidate: gasta menos cota e perde a
  independência entre os dois (o programa avisa).
- Qualidade sem desempate pelo Advisor: quando os dois avaliadores divergem, o relatório informa (resumo, tabela com as duas
  respostas e limitações) e a nota conta a mais baixa. Desempates feitos antes são substituídos pela mesma regra, sem custo.
- Troca de modelo fica no histórico, com o motivo, e aparece nas limitações dos relatórios. O `study replay` usa os modelos
  que de fato responderam (e os de quando o relatório foi escrito), não os do arquivo atual.
- `study set` muda anos, limite de volume, estudos em detalhe e tamanho da seleção. No chat, o Advisor propõe o comando e o
  programa só executa se você confirmar.
- `/status` e o Advisor do chat passam a ver o estudo do `/auto` (registros, incluídos por fase, próximo passo); antes
  viam só o fluxo antigo e diziam não haver plano.
- O Advisor do chat recebe o que cada comando faz e as ações do `/study`, para orientar com o comando certo (ele não executa).
- Seleção por prioridade (`m` na parada de volume, ou `study select`): notas pelo título e resumo, ordem e corte por regra
  declarada (com metadados e citações do Semantic Scholar), quantidade recomendada pelo Advisor e decidida por você, com entrada
  e saída forçadas. Os relatórios separam “não priorizados” de excluídos e declaram a revisão como não exaustiva.
- Redação: o Advisor não escreve mais. Ele lê as fichas e as dúvidas do Candidate e orienta, depois lê o documento inteiro e pede
  mudanças no texto e na estrutura, que o Candidate aplica; as correções pedidas pelo Reviewer também são do Candidate.
- A busca do fluxo antigo (`/run`) envia a chave do OpenAlex; recusa de acesso ou cota esgotada dizem como configurá-la.
  O modelo de `.env` (projeto e `.env.example`) lista as chaves atuais, e o `doctor` confere a do OpenAlex.
- README: como obter as chaves do Scopus, do Semantic Scholar e do OpenAlex, para a pessoa e para o agente.
- Correções do protocolo (como uma base retirada por falha) aparecem nas limitações da SLR, do mapeamento e do fluxo.
- Com mais de 200 artigos, o `/auto` para antes das etapas caras: mostra o volume por ano e as chamadas que faltam, e permite
  seguir, recortar por ano ou restringir os critérios. A mudança fica declarada no relatório da SLR.
- Antes de redigir uma SLR com mais de 30 estudos, o Advisor recomenda quantos discutir em detalhe e você decide; os demais
  (de menor nota de qualidade) ficam nas tabelas.
- As fichas de leitura são pedidas 4 de cada vez, e a passagem final do Advisor é pulada, com aviso, se o documento for grande demais.
- Respostas das bases gravadas com data e SHA-256 (`record/`), ligadas a cada busca e expansão; embeddings e hash do texto
  extraído também; o pacote do estudo passa a incluí-los, com as versões das bibliotecas.
- `study replay`: refaz o estudo a partir do gravado, sem bases nem modelos, e compara com os resultados.
- `study stability`: repete uma amostra com os modelos e mede quanto as respostas mudam.
- `evidence.html`: os números dos relatórios abrem os artigos, decisões e citações por trás deles.
- `prisma.html`: apoio ao relato pelo PRISMA 2020 e PRISMA-S, com diagrama de fluxo.
- Rastreabilidade: toda chamada a modelo fica em `record/calls.jsonl` (prompts, resposta, modelo e versões); decisões e
  respostas apontam para ela; o que é refeito fica na tabela `history` e os relatórios anteriores em `versions/`.
- O mapeamento repete as respostas às perguntas quando os dados não mudam (`study map --force` pede novas).
- `study package`: zip arquivável do estudo com manifesto e SHA-256.
- Relatórios em HTML (arquivo único, figuras embutidas, sem scripts); o Markdown continua ao lado.
- Grafo de citações entre os incluídos no mapeamento e na SLR, e `study graph`: figura, GraphML, CSV, mais citados e
  trabalhos de fora citados por vários incluídos.
- Snowballing com o Scopus como fonte primária (se houver chave); Semantic Scholar e OpenAlex como alternativas. O fluxo
  (`flow.md`) mostra a fonte de cada expansão.
- O `/auto` infere do texto a coleta (bases, snowballing) e a análise (mapeamento, revisão sistemática), reconhece a sua string
  de busca e mostra tudo, marcando o que você pediu e o que é sugestão, para confirmação.
- `/auto` pede um texto só: artigos citados nele (título, DOI ou arXiv) são reconhecidos e entram na triagem em qualquer método.
- `/auto` funciona como uma pesquisa automática: poucas perguntas, confirma o plano e entrega o relatório, sem conferência artigo
  por artigo; o relatório declara que não houve verificação humana. A conferência por amostra é opcional (`c` no plano).

## 0.3.0
- Uso mais simples: `lit-review` sozinho prepara e abre tudo; plano resumido em português, ajustado escrevendo o que se quer
  mudar; etapas numeradas; `/help` mostra só o principal (`/help tudo` traz o fluxo manual).
- Chat em tela cheia: Markdown formatado (negrito, tabelas, código), histórico com rolagem e busca, cópia da última resposta.
  O chat em texto simples continua em `lit-review chat --plain`. Selecionar com o mouse copia.
- `/auto`: falhas passageiras são repetidas sozinhas; para as demais, o Advisor propõe correções que você só escolhe.

## 0.2.0
- Estudos com método (mapeamento, revisão sistemática, snowballing), conduzidos por `/auto`; fluxo manual mantido.
- Revisão longa em inglês com três papéis; modelos hosted por papel; HTML do arXiv.
- Embeddings embutidos por padrão (sem servidor).
- Instalação: `lit-review setup`, escolha de modelos conforme os programas logados, diagnóstico com a correção, `update`.
- Antes de aprovar o protocolo: tamanho do trabalho estimado e modo piloto.
- `/read` põe um arquivo escolhido por você na conversa.
