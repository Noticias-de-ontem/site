# Enriquecimento progressivo do arquivo

`archive_progressive_enrichment.py` recupera gradualmente as capturas
representativas do dataset público `MaNmAxImO/arquivo-pt-capture-index`.
Cada execução lê um ou mais prefixos de digest, processa apenas um número
limitado de linhas vencidas e atualiza o shard correspondente em
`processing_state/prefix=XX.parquet`.

O limite de uma execução controla memória, tempo e ritmo das chamadas. O valor
predefinido é 5 000 representantes por execução, com uma pausa de um segundo
entre pedidos de replay. Não é um limite permanente de notícias elegíveis: os
restantes digests continuam no dataset e serão tratados em execuções posteriores.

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
