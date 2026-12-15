# Operação editorial

## Arquivo e seleção

O inventário de capturas e o índice de artigos verificados são publicados em
datasets separados no Hugging Face. O inventário conserva os apontadores para
as capturas. A data editorial vem da página recuperada e exige evidência própria.
O processo progressivo continua pelos prefixos ainda por processar. Uma captura
inventariada ainda não equivale a uma notícia lida ou avaliada.

A classificação local começa com os pesos 25/20/15/15/10/10/5. A triagem distribui
aproximadamente 65% pelos melhores sinais, 20% pela cobertura de fontes, décadas
e temas e 15% pela exploração. O histórico de triagem ajuda a recuperar artigos
anteriormente pouco valorizados. Os grupos de 120, 36 e 16 são orçamentos iniciais
de triagem, análise e revisão. O processo pede mais grupos quando necessário.
As métricas por edição ficam no relatório da execução diária.

A originalidade considera publicações reais recentes. A aprendizagem de preferências
usa apenas escolhas humanas confirmadas desde 23 de outubro de 2026 e rejeições
explícitas. Uma seleção deliberada pode fornecer comparações relativas entre opções.
As alternativas não escolhidas ficam sem classificação negativa. O modelo semanal
ajusta os pesos com regularização quando existem dados suficientes para comparar.
Os eventos de edição de títulos, mudança de imagem e pedido de regeneração ficam
registados para inspeção. As contagens desses eventos acompanham o modelo.

## Contexto

Os feeds de RTP, SIC Notícias e Público são combinados com GDELT. São aceites
registos observados ou publicados nos últimos três dias. A pesquisa consulta o
índice de artigos verificados sem restringir o mês da notícia histórica. Compara
acontecimentos individuais e guarda a fase e as fontes usadas na ligação. As
sugestões de contexto e as efemérides da Wikipédia e da IA partilham três lugares.
O contexto das opções pendentes do próprio dia é atualizado duas vezes por dia.
A cobertura cresce com a recuperação do arquivo. O conteúdo de todas as capturas
ainda não foi recuperado.

## Aprovação e publicação

`EDITORIAL_APPROVAL_MODE` aceita `manual`, `shadow`, `partial` e `autonomous`.
O valor predefinido é `shadow`. A recomendação usa a revisão editorial independente.
O relatório compara recomendações com decisões humanas confirmadas durante 30 dias.
Os modos de aprovação exigem pelo menos 90% de concordância, cobertura de 30 dias
e zero erros críticos assinalados. Uma alteração explícita da variável ativa esses
modos. `EDITORIAL_PUBLICATION_SUSPENDED=true` suspende a aprovação automática e
bloqueia a publicação de opções aprovadas automaticamente.

Na data da edição, uma nova revisão verifica a evidência e a relevância. Uma opção
sem evidência, imagem atribuída ou revisão válida é substituída por outra da reserva.
A preparação produz os textos PT e EN. Uma revisão independente verifica a sua
correspondência factual e guarda uma assinatura dos textos. Se a revisão rejeitar
uma tradução, a opção volta à fila e fica registada para não ser escolhida de novo.
Falhas temporárias do fornecedor permitem nova tentativa.

O publicador guarda uma intenção e a confirmação de cada publicação na branch
`editorial-operations`, criada no primeiro uso em GitHub Actions. Depois de uma
interrupção, procura a legenda no fornecedor quando existe uma consulta segura.
Se o resultado continuar incerto, mantém a operação por reconciliar. As stories
sem identificação recuperável exigem confirmação no fornecedor antes de uma nova
tentativa. A auditoria diária assinala operações incertas. A branch precisa de
permissão de escrita para o token do workflow. Esta solução usa GitHub como estado
durável e evita exigir uma conta D1.

## Agendamento e recuperação

Os workflows de recuperação do arquivo, vetores, contexto, geração, preparação,
aprovação, publicação e auditoria têm grupos de concorrência próprios. O agendamento
diário preenche lacunas nos próximos 14 dias. A recuperação volta a verificar
edições incompletas a cada seis horas. Após várias tentativas, o estado assinala
atenção e aumenta o intervalo para 48 horas. Datas passadas permanecem no histórico.
O agendamento nativo do publicador serve de recuperação quando o agendador externo
falha. Os horários do GitHub podem sofrer atrasos.

O funcionamento normal usa runners e serviços remotos. As quotas gratuitas e as
condições dos fornecedores podem mudar. A auditoria diária publica um relatório
como artefacto e falha quando encontra problemas. O funcionamento automático
precisa de workflows ativos na branch principal e dos segredos existentes.

## Comparação de modelos

`scripts/compare_archive_encoders.py` compara E5 e MiniLM em amostras limitadas.
O parâmetro `--download-minilm` descarrega a revisão fixada para o diretório do
arquivo indicado por `--root`. A medida de recuperação de um título abreviado
avalia a pesquisa e precisa de validação editorial própria.
`scripts/compare_editorial_ranking.py` compara a ordenação com e sem vetores em
sete edições. As escolhas não confirmadas não contam como avaliação humana.

Esta implementação não contacta o Arquivo.pt nem a FCT para pedir colaboração.

## Resultados dos testes de 15 de dezembro de 2026

Em 128 títulos abreviados, o E5 recuperou o artigo de origem nos cinco primeiros
resultados em 99,2% dos casos e o MiniLM em 95,3%. O tempo observado foi de 37,67 s
para E5 e 10,51 s para MiniLM. Mantivemos E5 pela recuperação superior nesta
amostra. A medida avalia recuperação do próprio artigo e não a sua qualidade editorial.

A comparação de ordenação usou 128 artigos por edição de 5 a 11 de dezembro.
A sobreposição das dez primeiras posições entre a ordenação sem e com vetores
foi, por dia, 2, 2, 5, 3, 4, 4 e 6. Não havia escolhas humanas confirmadas nessas
edições para medir qual ordenação foi preferida. A comparação deve ser repetida
quando existirem decisões confirmadas.

Após 12 respostas consecutivas de limitação ou timeout do Arquivo.pt, a recuperação
interrompe a ronda e usa os artigos já verificados. As tentativas ficam registadas
para execuções futuras. A interrupção não elimina capturas do índice.

## Disponibilidade dos modelos

No teste real, o modelo Nemotron Lightning concluiu a triagem de 120 artigos.
O modelo MiniMax configurado no ambiente local excedeu o tempo de resposta e o
Gemini devolveu erros 503 e 429. O modelo predefinido do código passou a ser
Nemotron Lightning. Uma configuração explícita de `NVIDIA_MODEL` continua a
prevalecer. As tentativas incompletas são retomadas a partir dos resultados
validados guardados. Uma falha temporária do Gemini durante a pausa normal da
NVIDIA permite aguardar o próximo pedido NVIDIA.

## Revalidação e continuidade

Antes de publicar uma edição nova com evidência, o publicador volta a pedir uma
revisão independente. Uma falha do fornecedor adia a publicação e regista o motivo.
A aprovação automática pode recuperar candidatas adicionais do arquivo quando as
opções apresentadas falham. A recuperação tem um limite de rondas por execução e
retoma em execuções posteriores. As entradas manuais antigas sem metadados de
evidência mantêm a compatibilidade anterior.

O índice global de capturas é atualizado pelo workflow `archive_capture_index.yml`.
A rotação das coleções guarda um cursor e reserva tentativas para fontes em falha.
A exportação bloqueia checkpoints com cobertura inferior à já publicada. O cache
do GitHub pode ser removido pelo serviço e a reconstrução pode demorar várias
execuções. O manifesto declara sempre a cobertura disponível.

As opções novas conservam, quando disponível, um vetor E5 quantizado e identificado
pela versão do modelo. O treino semanal reutiliza esse vetor sem exigir acesso
ao computador local. A ausência do vetor permite continuar com os sinais textuais.
O modelo só influencia a seleção depois de existirem decisões humanas confirmadas.
