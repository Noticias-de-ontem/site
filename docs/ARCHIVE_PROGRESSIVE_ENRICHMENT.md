# Enriquecimento progressivo do arquivo

`archive_progressive_enrichment.py` recupera gradualmente as capturas
representativas do dataset público `MaNmAxImO/arquivo-pt-capture-index`.
Cada execução lê um ou mais prefixos de digest, processa apenas um número
limitado de linhas vencidas e publica uma parte imutável em
`processing_state/prefix=XX/part=RUN_ID.parquet`.

O limite de uma execução controla memória, tempo e ritmo das chamadas. O valor
predefinido é 5 000 representantes por execução, com uma pausa de um segundo
entre pedidos de replay. Não é um limite permanente de notícias elegíveis: os
restantes digests continuam no dataset e serão tratados em execuções posteriores.

Cada execução tem um `run-id` estável. O workflow usa o identificador da própria
execução do GitHub e passa-o tanto ao processamento como ao upload posterior.
Quando o script é usado manualmente, pode receber `--run-id`; sem esse argumento
gera um identificador único e guarda-o em `.run-id` dentro de `--output-dir`, para
que uma segunda chamada com `--upload-state` publique exatamente a mesma parte.
As partes anteriores não são sobrescritas nem compactadas automaticamente.
Ao consultar um prefixo, o DuckDB lê todas as partes desse prefixo e considera
apenas o estado mais recente de cada digest pelo campo `updated_at`.

Os estados persistidos incluem `retrieved`, `validated`, `conflict`,
`no_article` e `unavailable`, o número de tentativas, a próxima data de
repetição e, quando a página é válida, o identificador do artigo, título,
resumo e data original confirmada. O timestamp da captura continua separado
da data original; nunca é usado para
inventar a data de publicação.

O workflow [archive_progressive_enrichment.yml](../.github/workflows/archive_progressive_enrichment.yml)
processa um prefixo por dia, por ordem determinística baseada no número da
execução, e aceita prefixos explícitos numa execução manual. O dataset ainda
pode não existir durante a preparação inicial; nesse caso o comando termina
sem erro e tenta novamente no agendamento seguinte.

O workflow não precisa dos CDXJ locais. A recuperação usa o endpoint de replay
do Arquivo.pt através de `publisher.fetch_archive_page`. Durante a execução, as
páginas recuperadas são guardadas no `archive_news_metadata.sqlite` temporário,
recebem embeddings E5 Small e as partições alteradas são sincronizadas pelo
mesmo `archive_semantic_index.py` usado no processo diário. O shard de estado
só é publicado depois da sincronização factual; assim, uma falha no upload de
factos deixa os digests elegíveis para a execução seguinte.

A fila deve continuar a ser executada com o `HF_TOKEN` do secret do GitHub para
poder publicar os shards e o índice factual.

O script legado `scripts/popular_indice_diario.py` cria um resumo separado com
25 entradas por dia e não é importado pelo workflow diário de produção. Esse
resumo não é o catálogo do arquivo nem representa o total de registos elegíveis;
todas as capturas continuam no `arquivo-pt-capture-index`.
