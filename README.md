# Notícias de Ontem

**Português** | [English](README.en.md)

O **Notícias de Ontem** recupera notícias preservadas pelo [Arquivo.pt](https://arquivo.pt), organiza-as por data e volta a apresentá-las com contexto e ano original, com ligação à captura preservada no Arquivo.pt — como uma edição de jornal sobre o passado, publicada hoje. Candidato ao [Prémio Arquivo.pt 2027](https://sobre.arquivo.pt/pt/premio-arquivo-pt/).

O projeto tem duas frentes ligadas entre si:

- um site bilingue (PT/EN) para explorar notícias por data e por tema, com páginas individuais em URL limpo estilo jornal;
- um fluxo editorial que prepara posts de Instagram e Facebook, classifica a relevância histórica e publica após revisão humana.

A arquitetura é estática por omissão (GitHub Pages) e pode passar a dinâmica (FastAPI + PostgreSQL + Celery + OpenSearch) quando há infraestrutura disponível.

## O que existe no site

- **Início** — notícia principal (carrossel de altura fixa), destaques por nível de relevância (Marcos Históricos, Grande Relevância, Mais notícias) e últimas publicações;
- **Calendário** — duas vistas (**Notícias de Ontem**: notícias importantes do mesmo dia em todos os anos; **Dia exato**: só aquela data precisa) em dois formatos (**Mês** ou **Semana**, de domingo a sábado), com filtro por jornal e até 6 publicações do projeto no topo de cada período;
- **Temas** — evolução de uma pesquisa no índice do Arquivo.pt, com gráfico progressivo, filtro por jornal e exportação PNG/SVG/CSV;
- **Documentação** — como funciona, métricas, método e [níveis de relevância histórica](#relevância-histórica) explicados;
- **Newsletter** — subscrição por mensagem livre com os temas do leitor, com envio semanal interpretado pela IA;
- **Notícia individual** — URL limpo estilo jornal (`/noticia/AAAA/MM/DD/slug-id/`), badge de relevância com pontuação completa, página original preservada (snapshot), módulo "No mesmo dia" e navegação anterior/seguinte.

O português é o idioma predefinido; a versão inglesa usa inglês americano natural (não tradução literal).

## Relevância histórica

Cada notícia recebe um **badge** de relevância com ícone + nome, calculado por pontuação ponderada — a IA propõe as notas, o sistema calcula o nível:

| Nível | Nome | O que significa |
| --- | --- | --- |
| 1 | Marco Histórico | Mudança estrutural e duradoura na História (exige ≥90 nos critérios substantivos + justificação de consequências) |
| 2 | Grande Relevância | Consequências nacionais/internacionais muito significativas |
| 3 | Relevância Regional | Impacto forte numa região ou comunidade |
| 4 | Interesse Público | Grande atenção pública, impacto duradouro limitado |
| 5 | Contexto Histórico | Útil para compreender a época |

Critérios: impacto histórico 30% · dimensão do impacto 20% · consequências 15% · relevância posterior 15% · dimensão/duração 10% · **relevância mediática 5% (nunca determina o nível)** · singularidade 5%. Os destaques (notícia principal e carrossel) saem apenas dos níveis 1-2. Explicação completa na página de Documentação.

## Fontes

As origens acompanhadas (jornais, revistas e perfis da internet) ficam registadas em `pending_posts.json`, o ficheiro editorial do repositório, e não são apresentadas no site: a página de Documentação e o rodapé não têm grelha de fontes, e as páginas individuais não mostram chip de fonte. A fonte verificável apresentada ao leitor em cada notícia é a sua captura preservada no Arquivo.pt.

## Como os dados circulam

1. Os índices CDXJ públicos do Arquivo.pt são filtrados para os jornais e revistas acompanhados (`recolher_cdxj_*.cmd`);
2. O `pregenerator` reúne os artigos disponíveis com publicação confirmada para o dia e mês pedidos em anos anteriores. Elimina duplicados e envia todos os restantes para triagem editorial, com a data da edição explícita.
3. A análise aprofundada começa pelos mais bem classificados. Uma revisão independente compara os factos com a fonte. A redação recebe as opções selecionadas e uma segunda leitura verifica os títulos, descrições, resumos e legendas. O sistema recorre às reservas se faltarem alternativas válidas para formar dois grupos de cinco. Para a pré-visualização, tenta primeiro a fotografia da própria notícia preservada no Arquivo.pt, salvo escolha manual ou pedido de outra imagem.
4. As opções ficam em `pending_posts.json` para revisão (images/`review`, `review_pt.html`) e podem ser aprovadas, ignoradas ou regeneradas;
5. Após aprovação, o sistema prepara os textos finais em português e inglês das opções escolhidas. O `publisher` publica apenas posts aprovados no Instagram e no Facebook e regista os permalinks.
6. `build_site.py` combina posts, métricas, imagens e o índice de eventos em `site/data/news.json`, gera páginas (incluindo snapshots via `collect_snapshots.py`) e analisa cada foto com a Gemini (ponto focal, caras, texto incorporado, adequação a banner/capa); as páginas de rota são geradas a partir da shell principal `site/index.html`, cada uma já com a sua vista ativa, para a página inicial não aparecer no refresh de outra página;
7. O carrossel tem **tempo de permanência** (`carrossel_estado.json`): cada notícia fica ~8 dias e é depois substituída por outra — sem ser apagada do site.

## Relevância do índice CDXJ

Os CDXJ são índices de metadados do Arquivo.pt (endereços, datas de captura, tipos de conteúdo); não contêm o texto integral. Como os CDXJ filtrados se aproximam de 20 GB, **nunca os guardar no GitHub**: o repositório fica com código, site estático, estados pequenos e dados editoriais.

- Espelho completo dos CDXJ no Hugging Face: dataset `MaNmAxImO/arquivo-pt-cdxj` (autenticar com `HF_TOKEN` no `.env`);
- Recolha a partir do Arquivo.pt: `recolher_cdxj_arquivo_pt.cmd 1996 2026` (retomável, guardando offset/âncora em `arquivo_cdxj_state.json`);
- CDXJ brutos já descarregados: `recolher_cdxj_de_pasta_local.cmd <pasta> 1996 2026`;
- Após a primeira recolha: `reconstruir_cobertura_cdxj.cmd` (datas de cobertura por fonte + rebuild do site);
- Coleções concretas: `python -u build_arquivo_cdxj_index.py --collections AWP30.cdxj --start-year 1996 --end-year 2026`;
- Sincronização com S3/R2 (usado pelo worker do backend): `sync_cdxj_storage.py`.

### Cobertura do índice de publicação

Uma captura CDXJ identifica uma visita do arquivo. O dia de captura e as datas no endereço ajudam a encontrar páginas. Só uma data original sustentada pela própria página torna o artigo elegível. Datas contraditórias ficam para revisão. O índice SQLite guarda a prova da data, o título, um excerto factual, entidades, temas, tipo de conteúdo e identificadores de duplicados. A relevância é reavaliada por edição.

Comandos independentes para a pasta local do arquivo

```powershell
python archive_routes.py D:\arquivo_cdxj
python archive_inventory.py D:\arquivo_cdxj
python backfill_archive_news.py D:\arquivo_cdxj --cache arquivo_cache.db
python backfill_archive_news.py D:\arquivo_cdxj --cache D:\arquivo_cdxj\archive_replay_http.sqlite
python archive_scan.py D:\arquivo_cdxj --limit 100 --per-file 10
python archive_index_report.py D:\arquivo_cdxj --verify-inventory
python archive_routes.py D:\arquivo_cdxj --export-indexed
```

`archive_inventory.py` cria o ficheiro local `archive_inventory.sqlite` sem aceder à rede. Guarda uma posição por registo, incluindo repetições, e retoma a construção por ficheiro. O formato do endereço ajuda a ordenar a recuperação das páginas. A contagem de endereços com aspeto de artigo não mede o número de notícias. As repetições de URL e de conteúdo nesta etapa são contadas dentro de cada ficheiro.

`archive_scan.py` consulta o Arquivo.pt por etapas, sem chamadas a modelos remotos. Cada execução retoma a leitura por ficheiro, incluindo endereços sem indicação de data, e volta a tentar falhas transitórias. O limite controla os pedidos por execução e `--per-file` distribui o trabalho por vários períodos. Sem inventário atualizado, o leitor segue a ordem original do ficheiro. Ao mudar de versão do extrator, reprocessa primeiro as duas caches com os comandos acima.

`archive_index_report.py` separa capturas, páginas analisadas e datas de publicação confirmadas. Com `--verify-inventory`, relê todos os CDXJ e confere cada posição. Sem essa opção, verifica as contagens, dimensões e datas de modificação dos ficheiros.

`publication_routes/indexed.gz` contém apenas endereços, instantes de captura e o dia a consultar. Depois de o ficheiro ser atualizado no Hugging Face, uma máquina sem o índice local pode recuperar as mesmas páginas e voltar a validar a publicação. O comando de exportação só grava o ficheiro local.

## Popular o site (geração local)

Tudo passa pelo CLI retomável `popular_site.py` (usa `.env`; 2-3 chamadas NVIDIA por dia gerado):

```cmd
:: gerar ~50 dias (1-2 posts/dia) espalhados pelo ano, usando os blocos locais pt/*.json
python popular_site.py --tudo-ano --source-mode local --limite 50

:: intervalo concreto, com prioridade ao Arquivo.pt
python popular_site.py --start 2026-03-01 --end 2026-03-31 --source-mode arquivo-first

:: só um jornal
python popular_site.py --jornal publico.pt --start 2026-05-01 --end 2026-05-31

:: índice de eventos por dia (Wikipedia "on this day" pontuado por IA) — dá
:: conteúdo ao calendário para os 365 dias; retomável e em cache
python popular_site.py --com-eventos

:: completar posts antigos (relevância, EN, wayback)
python popular_site.py --backfill-relevance
```

Modos de fonte: `local` (blocos `pt/*.json` recolhidos), `local-first`, `arquivo-first`, `arquivo-only`.

## Preparar posts e revisão

A fila é preparada pelo workflow Pregenerate One Review Day, uma data por execução. Antes de acrescentar uma data nova, verifica se há dias futuros iniciados com slots ou opções por completar. Para validar alterações editoriais, começa por um dia e revê o resultado; se estiver alinhado, experimenta um lote curto de 3–7 dias. O agendamento preenche gradualmente uma reserva de até 14 dias. A recuperação verifica edições incompletas a cada seis horas.

Para cada data, a recolha percorre todas as ondas de capturas elegíveis que consegue descobrir nos CDXJ e nos apontadores de datas alternativas. Não existe um corte editorial permanente de 30 notícias por dia nem uma redução dos registos apresentados no site. `ARQUIVO_REVIEW_BATCH_SIZE` controla apenas quantas páginas são recuperadas por onda; `ARQUIVO_REVIEW_CANDIDATES` continua aceite como nome antigo desta configuração. O fluxo avalia todas as ondas recuperadas, confirma a data original e só depois escolhe e redige dez opções. Os CDXJ guardam capturas, não datas editoriais: uma página sem data de publicação já indexada e sem uma pista de data no URL exige uma varredura adicional para ser descoberta.

A seleção dá prioridade a impacto coletivo em Portugal e a histórias com consequências claras. Notícias nacionais ou locais podem entrar com uma dimensão menor quando forem reconhecíveis para o público português; as internacionais precisam de relevo substancialmente superior. Pontuações históricas pré-calculadas e bónus fixos por ano não são reutilizados nesta seleção. Títulos e legendas continuam factuais e proporcionais.

As sugestões externas incluem efemérides verificadas no dia exato e, quando há ligação concreta, notícias históricas da bolsa associadas a acontecimentos atuais. O contexto recente combina feeds de RTP, SIC Notícias e Público com a API DOC do GDELT. A IA identifica a fase e explica a ligação. Ambas aparecem na mesma lista de sugestões por dia. As versões em inglês continuam a ser criadas depois da aprovação da versão portuguesa. A geração usa Gemma e Cloudflare no plano gratuito, com uma alternativa temporária no runner do GitHub. A análise visual usa Gemma. As quotas gratuitas variam. O workflow não introduz um fornecedor pago alternativo nem inicia a geração de um lote de dois meses.

A operação e os modos de aprovação estão descritos em [Operação editorial](docs/EDITORIAL_OPERATIONS.md). O GitHub executa os seus agendamentos na branch predefinida. Na `teste`, um Worker Cloudflare solicita a geração diária, a recuperação e a atualização de contexto.

Alternativa direta ao `popular_site`:

```cmd
python -u pregenerator.py --lang pt --start-date 2026-07-01 --end-date 2026-07-31 --source-mode arquivo-first
```

A análise de fotos de fundo pode ser regenerada individualmente (`python scripts/regenerate_missing_backgrounds.py <post_id> ...`), sempre validada pela Gemini. Estados em `pending_posts.json`: `pending`, `approved`, `published`, `skip`.

## Pesquisa por temas

A página de temas compara até quatro pesquisas, com filtro por fonte e cores próprias. Os valores são verificados por paginação (`dedupValue=0`) com limites de pedidos ao Arquivo.pt; falhas ficam como não verificadas, nunca como zero. Com backend + OpenSearch completos, uma agregação anual substitui a paginação.

## Site dinâmico e análise rápida

`render.yaml` prepara: FastAPI + frontend (Web Service), Celery (worker), atualização de CDXJ/OpenSearch (segundo worker persistente), PostgreSQL, fila Valkey/Redis e OpenSearch opcional. O índice inicial é pesado (dias) e não deve correr em Actions. Manual completo: [`DYNAMIC_DEPLOYMENT.md`](docs/DYNAMIC_DEPLOYMENT.md).

## Gerar e testar o site

```cmd
python -u build_site.py
python -m http.server 8765 --directory site
```

Abrir [http://localhost:8765/inicio/](http://localhost:8765/inicio/). Em desenvolvimento, para não reler os CDXJ:

```powershell
$env:SITE_SKIP_CDXJ_REFRESH='1'; python -u build_site.py
```

## Métricas

Reconstruídas em cada `build_site.py`: notícias cobertas e intervalo temporal (estado dos CDXJ), fontes distintas, publicações acumuladas (`social_metrics.json`) e seguidores das redes configuradas. Quando as credenciais Meta falham, conserva o último valor válido em vez de zerar.

## Workflows principais

- `Pregenerate PT Review Queue` / `Pregenerate PT Interval Review Queue` — fila editorial;
- `Daily Instagram Publisher` — publica posts aprovados no Instagram e no Facebook e reconstrói o site (cron-job.org e agendamento de recuperação do GitHub);
- `Deploy Website` — gera e publica no GitHub Pages;
- `Sync Dynamic Website` — envia o retrato público para a API;
- `Cleanup Used ImgBB Images` — limpeza de imagens usadas;
- `Weekly Data Extraction` — atualiza os arquivos locais complementares.

## Configuração

- `NVIDIA_API_KEY`, `NVIDIA_MODEL` — análise e preparação editorial;
- `GEMINI_API_KEY` — análise de fotos (ponto focal, caras, texto, adequação; com cache em `gemini_photo_cache.json` e fallback OpenCV sem chave);
- `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN` — acesso à Workers AI. A integração exige `CLOUDFLARE_FREE_ONLY=1` após confirmação do plano gratuito;
- `CLOUDFLARE_SCHEDULER_API_TOKEN`, `EDITORIAL_GITHUB_APP_CLIENT_ID`, `EDITORIAL_GITHUB_APP_INSTALLATION_ID`, `EDITORIAL_GITHUB_APP_PRIVATE_KEY` — configuração do agendador da `teste`, descrita na operação editorial;
- `IMGBB_API_KEY` — alojamento de imagens de revisão;
- `IG_ACCESS_TOKEN_PT`, `IG_USER_ID_PT` — publicação no Instagram;
- `SITE_API_URL`, `SITE_SYNC_TOKEN` — sincronização dinâmica;
- `SITE_PUBLIC_URL` — domínio público final (canonical/sitemap/dados estruturados);
- `DATABASE_URL`, `REDIS_URL`, `OPENSEARCH_URL`, `OPENSEARCH_API_KEY`, `OPENSEARCH_INDEX` — infraestrutura dinâmica.

Chaves nunca no repositório: em GitHub Actions, usar **Settings > Secrets and variables > Actions**; localmente, ficheiro `.env` (não commitado) ou `nvidia_api_key.local.txt`.

## Comandos .cmd úteis

- `recolher_cdxj_arquivo_pt.cmd [inicio] [fim]` — construir/retomar o índice CDXJ a partir do Arquivo.pt;
- `recolher_cdxj_de_pasta_local.cmd <pasta> [inicio] [fim]` — indexar CDXJ brutos já descarregados;
- `reconstruir_cobertura_cdxj.cmd` — recalcular cobertura por fonte e regenerar o site;
- `iniciar_historico_nvidia.cmd` — recolha contínua dos perfis de Instagram com NVIDIA em 6 separadores (mensais em `historico_*_nvidia.cmd`; versão leve em `iniciar_historico_nvidia_leve.cmd`).

## Ficheiros importantes

- `build_arquivo_cdxj_index.py` — constrói o índice filtrado;
- `pregenerator.py` — candidatos, IA, grounding e fila de revisão;
- `historical_relevance.py` — critérios, pesos e níveis de relevância;
- `gemini_vision.py` — análise visual de fotos (enquadramento/adequação);
- `popular_site.py` — CLI de população (notícias, eventos, backfill);
- `scripts/collect_snapshots.py` — descarrega snapshots do Arquivo.pt para as notícias;
- `scripts/fetch_logos.py` — descarrega as logos das fontes;
- `publisher.py` — geração/publicação dos posts aprovados;
- `build_site.py` — site, dados, URLs limpos, carrossel de permanência, páginas e métricas;
- `carrossel_estado.json` — estado do carrossel (permanência/rotação);
- `data/eventos_por_dia.json` — índice de eventos por dia para o calendário;
- `pending_posts.json` / `social_metrics.json` / `imgbb_uploads.json` — fila editorial, histórico de publicações e registo de imagens;
- `backend/` — API, base de dados, fila e pesquisa rápida;
- `docs/SITE_AND_POSTS.md` — referência detalhada do site e dos fluxos.

## Newsletter semanal

Os subscritores escolhem os temas **escrevendo uma mensagem livre** na página `/newsletter/`. A IA interpreta a mensagem, mapeia-a para as categorias do site e **agrupa subscritores com perfis idênticos** — o envio é 1 campanha por perfil único, não por pessoa.

- **Email**: minimalista, com as cores do site; cada notícia leva categoria, ano original, resumo e "Ler no site"; botão **"Não foi o que pedi — reconfigurar temas"** que reabre a mensagem de temas; cancelamento pelo próprio Brevo.
- **Serviço externo**: [Brevo](https://www.brevo.com/) (free tier 300 emails/dia). Para ativar:
  1. Cria a conta Brevo, uma lista chamada `Subscritores` e copia o **id** dela;
  2. Cria a **API key v3** (Settings → SMTP & API);
  3. Coloca `BREVO_API_KEY` e `BREVO_LISTA_BASE_ID` no `.env` local e nos **GitHub Secrets**; adiciona também `NEWSLETTER_REMETENTE_EMAIL` (email validado no Brevo);
  4. (Site estático) cria um **formulário alojado** no Brevo e coloca o URL em `NEWSLETTER_FORM_URL` no `.env`/env do build — é o destino do formulário quando não há backend dinâmico.
- **Envio**: workflow `Newsletter Semanal` — domingo 19:00 Lisboa; interpreta mensagens novas (IA), segmenta perfis, gera e envia as campanhas. `workflow_dispatch` com "seco" grava previews sem enviar.
- **Testes locais**: `python scripts/newsletter.py --seco` grava os HTMLs em `newsletter_previews/`.

## Estrutura do repositório

- **Raiz**: pipeline principal (`pregenerator`, `publisher`, `build_site`, `scraper`), módulos partilhados (`nvidia_client`, `gemini_vision`, `historical_relevance`, `social_networks`), CLI de população (`popular_site.py`) e os `.cmd` de recolha;
- **`scripts/`**: utilitários (snapshots, logos, re-backfill de fotos, limpeza de posts, deploys);
- **`docs/`**: manuais de implantação dinâmica, HF e referência do site;
- **`backend/`**, **`tests/`**, **`site/`**, **`pt/`**: API dinâmica, testes, site gerado e blocos locais recolhidos.

## Direitos e proveniência

O projeto aponta para páginas preservadas pelo Arquivo.pt e identifica as publicações de origem. Os conteúdos jornalísticos mantêm os direitos dos respetivos autores e meios de comunicação. O código-fonte original é disponibilizado sob a [Licença MIT](LICENSE); as fontes Montserrat incluídas seguem a [SIL Open Font License 1.1](images/montserrat/OFL.txt).
