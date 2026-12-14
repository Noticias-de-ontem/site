# Enriquecimento progressivo do arquivo

`archive_progressive_enrichment.py` recupera gradualmente as capturas
representativas do dataset público `MaNmAxImO/arquivo-pt-capture-index`.
Cada execução lê um ou mais prefixos de digest Base32 (dois caracteres do
alfabeto `234567ABCDEFGHIJKLMNOPQRSTUVWXYZ`), processa apenas um número
limitado de linhas vencidas e publica uma parte imutável em
`processing_state/prefix=XX/part=RUN_ID.parquet`.

O limite de cada prefixo controla memória, tempo e ritmo das chamadas. O workflow
agenda um prefixo, com até 10 000 representantes, a cada quatro
horas. Cada execução
usa até 16 pedidos simultâneos, com um limitador global de 4 inícios de pedido
por segundo. Este teto fica abaixo do limite publicado para as APIs do
Arquivo.pt e bastante abaixo do limite do endpoint de replay ([limites oficiais](https://github.com/arquivo/pwa-technologies/wiki/APIs)).
O cliente lê no máximo 2 MiB por resposta e grava os factos em blocos pequenos, sem guardar os
corpos integrais no cache HTTP. Tipos MIME que identificam claramente imagens,
áudio, vídeo, fontes, CSS ou JavaScript recebem estado `non_news` sem pedido de
replay. PDFs e documentos Office recebem estado `unsupported` porque ainda não
existe um extrator próprio para esses formatos; continuam no índice integral e
podem ser reabertos quando existir esse extrator. Não é um limite permanente de
notícias elegíveis: os restantes digests continuam no dataset e são distribuídos
pelas execuções seguintes.

Cada execução tem um `run-id` estável. O workflow usa o identificador da própria
execução do GitHub e passa-o tanto ao processamento como ao upload posterior.
Quando o script é usado manualmente, pode receber `--run-id`; sem esse argumento
gera um identificador único e guarda-o em `.run-id` dentro de `--output-dir`, para
que uma segunda chamada com `--upload-state` publique exatamente a mesma parte.
As partes anteriores não são sobrescritas nem compactadas automaticamente.
Ao consultar um prefixo, o DuckDB lê todas as partes desse prefixo e considera
apenas o estado mais recente de cada digest pelo campo `updated_at`.
O próximo prefixo e a fila de prefixos com mais linhas vencidas ou novas
tentativas próximas são guardados em `processing_state/prefix_cursor.json`.
O cursor só avança depois da publicação dos shards de estado; execuções
agendadas substituídas ou interrompidas não fazem o ciclo saltar prefixos.

Os estados persistidos incluem `retrieved`, `validated`, `conflict`,
`no_article`, `non_news`, `unsupported` e `unavailable`, o número de tentativas,
a próxima data de repetição e, quando a página é válida, o identificador do
artigo, título, resumo e data original confirmada. O timestamp da captura
continua separado da data original; nunca é usado para inventar a data de
publicação.

O workflow [archive_progressive_enrichment.yml](../.github/workflows/archive_progressive_enrichment.yml)
processa um prefixo por execução, num ciclo persistente de prefixos Base32, e
aceita prefixos explícitos numa execução manual. Lotes que ainda tenham linhas
vencidas e prefixos cuja próxima tentativa já venceu voltam à fila antes de
continuar o ciclo, com rotação entre prefixos em fila para não deixar um lote
grande bloquear os restantes. O índice contém
1 024 prefixos Base32; com seis execuções agendadas por dia, cada prefixo volta
a ser visitado aproximadamente a cada 171 dias num ciclo sem backlog de
repetições. A fila de novas tentativas pode alterar esse intervalo. O dataset ainda
pode não existir durante a preparação inicial; nesse caso o comando termina
sem erro e tenta novamente no agendamento seguinte.

O workflow não precisa dos CDXJ locais. A recuperação usa o endpoint de replay
do Arquivo.pt e o formato `id_` para obter a captura original sem reescrever os
recursos da página. As páginas recuperadas são guardadas em lotes no
`archive_news_metadata.sqlite` temporário, recebem embeddings E5 Small e as
partições alteradas são sincronizadas pelo
mesmo `archive_semantic_index.py` usado no processo diário. O shard de estado
só é publicado depois da sincronização factual; assim, uma falha no upload de
factos deixa os digests elegíveis para a execução seguinte.

A fila deve continuar a ser executada com o `HF_TOKEN` do secret do GitHub para
poder publicar os shards e o índice factual. Os runners standard do GitHub são
gratuitos em repositórios públicos ([documentação do GitHub Actions](https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/choose-the-runner-for-a-job)).
A estimativa de conclusão do arquivo depende da latência do replay, de páginas
inválidas e de tentativas repetidas; o ritmo
sem novas tentativas permite processar até 60 000 referências por dia quando
todas as seis execuções terminam e cada prefixo tem pelo menos 10 000
referências vencidas. À capacidade máxima teórica, os 44,4 milhões de digests
seriam percorridos em cerca de 24 meses; prefixos com lotes parciais, a latência
do replay, a sincronização dos factos e as tentativas repetidas podem prolongar
esse prazo. O total de referências elegíveis continua sem limite fixo.

A execução de validação de 14 de dezembro de 2026 processou 10 000 representantes
do prefixo `22` em 1h48m, incluindo replay, embeddings e publicação; 5 919
ficaram indisponíveis e serão reprocessados segundo a fila e os intervalos de
tentativa. O workflow regista agora o pico de memória por processo
(`/usr/bin/time -v`) para confirmar o orçamento de RAM nas próximas execuções.

O script legado `scripts/popular_indice_diario.py` cria um resumo separado com
25 entradas por dia e não é importado pelo workflow diário de produção. Esse
resumo não é o catálogo do arquivo nem representa o total de registos elegíveis;
todas as capturas continuam no `arquivo-pt-capture-index`.
