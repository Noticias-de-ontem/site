# Índice semântico local do Arquivo.pt

Este processo opcional calcula vetores semânticos para páginas que já foram recuperadas e cuja data original foi validada. Não percorre nem descarrega os 88 milhões de registos CDXJ, não atribui relevância editorial e não altera as opções diárias.

O resultado fica numa tabela `article_embeddings` adicional dentro de `archive_news_metadata.sqlite`. A tabela separa os vetores dos factos extraídos, guarda um vetor quantizado de 384 dimensões por URL canónico e dia de publicação e pode ser reconstruída sem repetir a extração das páginas. O registo é retomável: cada lote é gravado logo após o cálculo.

Os factos validados são guardados no dataset público [MaNmAxImO/arquivo-pt-news-index](https://huggingface.co/datasets/MaNmAxImO/arquivo-pt-news-index), em partições Parquet por dia e ano. O dataset guarda referências, título, resumo, contexto curto, evidência de data e vetores opcionais. Não contém CDXJ bruto, artigos completos nem fotografias.

## Preparação

Instala as dependências opcionais sem alterar as dependências do site:

```powershell
python -m pip install -r requirements-archive-semantic.txt
```

O modelo Multilingual E5 Small é descarregado de uma revisão fixada e executado localmente em CPU:

```powershell
python archive_semantic_index.py --root D:\arquivo_cdxj --download-model --skip-embeddings
```

## Processamento incremental

Por omissão, calcula até 1 000 vetores por execução, em lotes de 8 e com uma thread. Podes repetir o comando até não haver vetores pendentes. `--max-articles`, `--batch-size` e `--threads` permitem ajustar os limites, com o lote limitado a 32 e as threads a 2.

```powershell
python archive_semantic_index.py --root D:\arquivo_cdxj
```

Para continuar mais depressa, aumenta gradualmente o lote após observares o consumo de memória. A ferramenta não é invocada pelos workflows diários.

## Consulta e exportação

Uma consulta devolve as notícias factuais semanticamente mais próximas, sem guardar uma pontuação editorial:

```powershell
python archive_semantic_index.py --root D:\arquivo_cdxj --skip-embeddings --query "texto para procurar" --top-k 20
```

Para limitar a consulta ao mesmo mês e dia de publicação em todos os anos, acrescenta `--query-day 12-11`.

A exportação Parquet produz uma partição por dia do calendário e ano original, contendo factos verificados, metadados e o vetor quando já calculado. O texto fica limitado a título, resumo e contexto já extraídos.

```powershell
python archive_semantic_index.py --root D:\arquivo_cdxj --skip-embeddings --export-day 12-11 --export-dir D:\arquivo_cdxj\semantic_export
```

Cada exportação é construída em blocos pequenos, com limite de memória DuckDB de 128 MB. Para sincronizar apenas os factos de um dia para o dataset público:

```powershell
$env:HF_TOKEN = "<token com permissão de escrita no Hugging Face>"
python archive_semantic_index.py --root D:\arquivo_cdxj --skip-embeddings --upload --export-day 12-11
```

O workflow [.github/workflows/archive_semantic_index.yml](../.github/workflows/archive_semantic_index.yml) restaura os dados persistentes, calcula vetores pendentes e envia somente as partições atualizadas. Corre semanalmente e também pode ser iniciado manualmente. A geração diária sincroniza os factos do dia que acabou de processar.

## Utilização no triage diário

Quando as dependências opcionais e o modelo fixado estão disponíveis, o triage
diário lê os vetores já publicados para as partições do dia e ano de cada
candidata. Para páginas verificadas que ainda não têm vetor, calcula um vetor
temporário em lotes pequenos. A consulta é construída novamente para cada
edição a partir do perfil editorial e da data-alvo, e cada candidata recebe
apenas um valor transitório `semantic_match` entre a candidata e esse contexto.

Esse valor é uma pista temática fraca: não prova a notícia, não mede a
atualidade ou a importância da pessoa envolvida e não substitui uma fonte de
acontecimentos atuais. É enviado ao triage como contexto auxiliar e serve para
desempatar resultados com a mesma pontuação; não elimina candidatos e não é
guardado como classificação editorial. Os vetores e os seus bytes nunca entram
nos prompts de redação nem nas publicações.

Se o dataset, uma partição, o modelo ou a rede não estiverem disponíveis, o
triage continua com a avaliação editorial habitual. A geração diária prepara
o modelo E5 em CPU e usa cache do GitHub Actions, mas a semântica continua a
ser uma melhoria opcional e limitada por blocos para caber num computador com
8 GB de RAM.

## Limites atuais

- O enriquecimento só cobre artigos já recuperados e com data original validada. O inventário completo de capturas mantém-se separado.
- A deduplicação semântica usa URL canónico e data original. O digest CDXJ não substitui a validação do conteúdo ou da data.
- A proximidade semântica serve como pista auxiliar no triage diário. Preferências editoriais, contexto atual e decisão de publicação continuam a ser calculados por edição; acontecimentos realmente atuais precisam de uma fonte atualizada.
- O processamento semântico funciona no runner gratuito do GitHub Actions e persiste os checkpoints nas próprias partições Parquet. O computador local pode ser usado para execução manual, com limites de memória reduzidos.

## Inventário global de digests

O scanner [archive_digest_index.py](../archive_digest_index.py) percorre os CDXJ locais em streaming, com cache SQLite limitada a 512 MB, tabelas temporárias em memória e lotes de 20 000 registos, e constrói `archive_capture_state.sqlite`. Ordena os digests de cada lote antes de os gravar para reduzir escrita aleatória. Cada captura fica associada ao ficheiro original e ao offset em bytes. Os registos com digest recebem estado `identified` ou `duplicate`; os que não têm digest continuam identificados e os registos sem URL ficam `invalid`. O conteúdo CDXJ não é alterado.

```powershell
python archive_digest_index.py --root D:\arquivo_cdxj
```

O progresso é gravado por ficheiro e offset. Se a execução parar, repete o mesmo comando para continuar. Podes limitar uma passagem inicial com `--max-files 100`; as passagens seguintes escolhem os ficheiros ainda pendentes. Se um CDXJ já inventariado mudar, o scanner interrompe para evitar um representante de digest incorreto. `--rebuild` recria apenas o índice derivado.

O inventário é construído localmente a partir dos CDXJ e os ficheiros originais permanecem a fonte integral das capturas. A fila de enriquecimento progressivo lê os representantes globais de digest e recupera as páginas pelo endpoint do Arquivo.pt. A seleção diária consulta as partições de capturas do dia-alvo em todos os anos e elimina apenas trabalho repetido por digest dentro desse conjunto; os factos já recuperados são lidos do índice factual separado.

Depois de o scanner concluir todos os ficheiros, [archive_capture_export.py](../archive_capture_export.py) exporta o índice em Parquet comprimido, com memória DuckDB limitada a 128 MB e uma partição por ficheiro de origem. Pode publicar estes metadados no dataset público separado [MaNmAxImO/arquivo-pt-capture-index](https://huggingface.co/datasets/MaNmAxImO/arquivo-pt-capture-index):

```powershell
python -m pip install -r requirements-archive-storage.txt
python archive_capture_export.py --db D:\arquivo_cdxj --output D:\arquivo_cdxj\capture_index_export --upload
```

O workflow [`archive_capture_index.yml`](../.github/workflows/archive_capture_index.yml)
faz esta atualização progressivamente nos runners gratuitos. Guarda os CDXJ filtrados
e os checkpoints no cache do GitHub, acompanha um número limitado de coleções remotas
por execução e retoma as restantes sem depender do computador local. Durante a fase
inicial pode publicar um checkpoint com `--allow-incomplete`. O ficheiro
`index_manifest.json` declara quantos ficheiros foram processados e se a cobertura é
integral. Uma exportação final continua a exigir o inventário completo e todas as
contagens verificadas.

O exportador exige correspondência do inventário por ficheiro e valida os totais de capturas, digests, duplicados, inválidos e representantes antes de publicar. Mantém os apontadores e offsets e não envia os CDXJ, artigos completos nem fotografias. O campo `page_state` começa como `pending` (ou `duplicate`/`invalid`); só o índice factual de notícias verificado afirma que uma página foi recuperada e tem data original confirmada. A exportação dá persistência durável aos resultados do inventário; a fila progressiva enriquece esse catálogo em separado e a seleção diária nunca espera que o processamento integral termine.
