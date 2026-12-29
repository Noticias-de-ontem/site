# Geração editorial diária

## Fornecedores e custos

O ficheiro `editorial_models.json` define os modelos por etapa. Os Gemma 4 26B e 31B
têm entrada e saída gratuitas na tabela da API, sem modalidade paga indicada.
Nos ensaios de 18 de dezembro, a API Google devolveu erros 503 em vários pedidos.
A rotação inclui a alternativa Cloudflare para texto e imagens. A qualidade editorial
continua a ser validada pelas auditorias de cada edição. As execuções com
`EDITORIAL_PRODUCTION=1` usam Gemma e a Cloudflare quando esta estiver ativa.
As auditorias dão preferência a um modelo diferente do usado na análise, quando disponível.
Gemini 3.8 Flash e 3.5 Flash Lite ficam disponíveis para testes explícitos.
O Flash-Lite tem preço por utilização no plano pago e a API key não permite
confirmar com segurança o escalão do projeto. Por isso, a produção não o usa;
fica limitada aos modelos Gemma 4 sem preço pago publicado e às alternativas
gratuitas ativadas explicitamente. O Gemini 4
Hydrogen apresentou falhas e esgotou a quota no teste, pelo que saiu da rotação.
Não são ativadas funcionalidades pagas de pesquisa ou faturação. Consultar os
[preços do Gemini](https://ai.google.dev/gemini-api/docs/pricing) e os
[limites do projeto](https://ai.google.dev/gemini-api/docs/rate-limits).
O limite local de cada modelo Gemma é de 100 pedidos por dia no fuso do Pacífico, até 200 em conjunto. Os limites de teste dos
outros modelos são 200 pedidos Gemini e 100 NVIDIA por dia UTC. As quotas
efetivas são definidas pelo fornecedor, modelo e projeto.
Durante a migração de contagens antigas, pedidos sem fornecedor identificado
contam para ambos os limites até ao dia seguinte.

O fluxo diário tenta preparar a edição completa numa única tentativa com várias
rondas internas. Cada ronda reutiliza as decisões guardadas e procura candidatos
adicionais quando necessário. O workflow `pregenerate_daily.yml`, em modo `recovery_only`, retoma apenas
edições suspensas cujo prazo de nova tentativa já passou. As verificações de contexto mantêm o seu horário próprio.
Uma suspensão por indisponibilidade temporária ou quota fica registada em
`editorial_runs/`. O workflow guarda o progresso e deixa a auditoria final para
uma execução completa. Falhas de credenciais, erros técnicos e problemas na
auditoria de qualidade continuam a assinalar uma falha no workflow.

O endpoint de desenvolvimento da NVIDIA permanece disponível para testes explícitos.
As execuções editoriais marcadas com `EDITORIAL_PRODUCTION=1` excluem a NVIDIA,
incluindo a geração automática na branch `teste`.
Os termos da NVIDIA distinguem testes de utilização em produção. Ver o
[FAQ de licenciamento](https://docs.api.nvidia.com/nim/docs/product).
MiniMax e Super-VL ficam disponíveis apenas por seleção experimental explícita.

A Cloudflare está configurada para Workers Free, confirmado pelo titular em
16 de dezembro de 2026. A alternativa usa Gemma 4 26B, GPT-OSS 20B e
GPT-OSS 120B. As tarifas por token usadas na reserva constam de
`editorial_models.json`.
Os segredos `CLOUDFLARE_ACCOUNT_ID` e `CLOUDFLARE_API_TOKEN` podem existir sem
ativar a integração. Depois de confirmar o plano no painel da Cloudflare, definir
a variável GitHub Actions `CLOUDFLARE_FREE_ONLY` como `1`. A variável é uma
confirmação manual do plano. Se o plano mudar, retirar a variável antes de voltar
a executar. A Cloudflare reserva até 9 700 neurónios por dia para este projeto,
estimados com o tamanho do pedido e o máximo de saída. O limite é separado dos
limites diários dos restantes fornecedores. Os valores são limites locais,
podem diferir do consumo real e não incluem outros projetos da conta. No plano
Free, a Cloudflare disponibiliza 10 000 neurónios por dia e rejeita o excesso.
O plano Paid pode cobrar excedentes. Consultar os
[preços e limites da Workers AI](https://developers.cloudflare.com/workers-ai/platform/pricing/).
Os pedidos Cloudflare limitam a saída a 3 072 tokens. Nas decisões estruturadas,
o limite e a reserva são ajustados ao número de registos e à etapa. Os pedidos
sem uma contagem reconhecida mantêm o limite completo. A triagem prefere
GPT-OSS 20B. A análise e a redação preferem os modelos Gemma do Google. A auditoria
prefere uma origem diferente da análise quando disponível.
No Gemma da Cloudflare, o raciocínio está desativado para preservar a saída JSON.
O Qwen 3.8 saiu da rotação porque devolveu resultados estruturados inconsistentes
nos ensaios e tem um custo de saída superior.
Na análise de fotografias, o Gemma da Cloudflare é a alternativa aos modelos
Gemma do Google. A reserva inclui uma margem para os tokens da imagem e partilha
o orçamento diário da Cloudflare.
As verificações dos modelos e a análise visual fazem uma nova tentativa breve
perante falhas temporárias do serviço. Erros de credenciais e quotas diárias
mantêm o tratamento próprio.
O GPT-OSS 20B é a primeira alternativa Cloudflare para texto. Os ensaios com
respostas estruturadas mostraram maior consistência do que as alternativas testadas.
O GPT-OSS 120B é usado na auditoria quando os modelos Google estão indisponíveis.
O acesso e uma resposta JSON simples foram verificados, mas a qualidade editorial
desse modelo ainda depende dos ensaios completos.
Após uma resposta com consumo comunicado pela Cloudflare, a reserva é ajustada
ao valor comunicado com margem de 10% e um neurónio adicional. Em caso de falha
ou ausência dessa informação, mantém-se a reserva integral.
Na triagem e análise, ficam reservados 2 700 neurónios Cloudflare e 40 pedidos
Gemma para a auditoria, redação e sugestões. Os limites por modelo reservam
também 20 pedidos. Quando a capacidade remota termina, pode entrar a alternativa temporária.

Se os fornecedores gratuitos falharem, o workflow diário pode usar
`Qwen3-4B-Instruct-2507`
temporariamente na CPU do runner Linux do GitHub. O modelo e o llama.cpp têm
revisões e SHA-256 fixados em `editorial_cpu.py`. São descarregados apenas quando
necessários para a pasta temporária do runner. O processo termina com a execução.
O limite é de 1 500 pedidos por dia UTC e 160 por execução, com até 96 pedidos
de triagem e 48 de análise. O servidor pode ser usado durante até duas horas por
execução diária, orçamento partilhado pelas rondas internas. O limite diário
mantém-se entre execuções. O modelo não é usado na aprovação nem na publicação. Uma verificação
manual sem alterar a fila está disponível em `pregenerate_daily.yml` com
`cpu_smoke=true` na branch `teste`. A qualidade da alternativa exige validação
editorial nas edições de teste.
As decisões por concluir ficam disponíveis para a ronda seguinte. O orçamento
diário da CPU e dos fornecedores remotos é partilhado entre rondas.
A tentativa tem um prazo total de cinco horas e um máximo operacional de 12
rondas. Estes limites não excluem permanentemente candidatos do arquivo.
As auditorias podem avaliar dois registos por pedido na CPU. Se um lote falhar
ou devolver decisões incompletas, os registos restantes são tentados um a um.

As respostas validadas são reutilizadas quando muda apenas a configuração dos
fornecedores. O ficheiro `editorial_cache_compat_v1.json` conserva a identidade
da cache anterior. Alterações aos prompts ou à evidência continuam a produzir
novas avaliações.

O workflow `pregenerate_daily.yml` escolhe uma edição de cada vez. A execução agendada corre na branch predefinida do repositório. Na branch `teste` pode ser executada manualmente com a data pretendida. A execução manual não publica nas redes sociais.

A preparação agendada começa no dia seguinte. Uma edição iniciada antecipadamente
pode ser retomada na própria data, se ainda estiver pendente e o prazo de nova
tentativa tiver passado. As datas anteriores ficam fora da fila automática.

A opção manual `regenerate_pending` exige uma data explícita na branch `teste`.
Preserva publicações e aprovações existentes e só substitui os rascunhos depois
de uma auditoria completa. Uma tentativa incompleta conserva a fila anterior.

As sugestões condicionais pesquisam o catálogo global e cruzam os resultados
com títulos atuais de fontes públicas. Uma ordenação local identifica pares
específicos para análise em pequenos lotes. Uma segunda revisão verifica a
ligação documental antes de apresentar até três sugestões. A revisão exige excertos
literais dos dois registos que identifiquem o mesmo acontecimento, medida ou processo.
O contexto recente
é guardado durante seis horas para permitir retomar a mesma edição. Uma
atualização explícita do contexto ignora essa cópia.
Cada atualização avalia até dois lotes novos de pares. As decisões ficam
guardadas para continuar a pesquisa nas atualizações seguintes. Se o fornecedor
falhar, as ligações já verificadas podem ser combinadas com efemérides
documentadas. Uma edição só é gravada quando contém três sugestões distintas.
As efemérides internacionais com pontuações intermédias podem receber uma
segunda avaliação explícita de relevância excecional antes de serem incluídas.

## Agendamento na main

Os horários são UTC. A seleção diária começa às 00:10. As verificações de recuperação ocorrem às 01:15, 07:15, 08:10, 13:15 e 19:15. O contexto é atualizado às 05:10 e às 11:10. A fila do GitHub pode atrasar estes horários. A recuperação chama o mesmo processo de geração e respeita a exclusão mútua por branch. O Worker de teste ficou sem agendamentos ativos após a integração.

## Agendamento opcional da branch teste

O GitHub só executa eventos `schedule` na branch predefinida. Para manter a
`teste` autónoma antes de integrar a arquitetura na `main`, existe um Worker
opcional em `tools/editorial-test-scheduler`. O Worker apenas solicita a execução
de `pregenerate_daily.yml` na `teste`. Usa horários UTC e não expõe um endpoint
público. A seleção da data, recuperação e validação continuam no GitHub.

O workflow `pregenerate_daily.yml` aceita `scheduler_setup=true` na branch `teste`.
O modo de configuração valida primeiro o envio de uma execução de teste sem alterar
a revisão. Depois publica o Worker com os segredos e verifica os quatro horários UTC.
O Worker solicita a edição diária às 07:15, a recuperação às 00:10, 08:10,
13:10 e 19:10 e a atualização de contexto às 05:10 e 11:10.
Para a retoma pedida em 19 de dezembro de 2026 às 10:00 de Lisboa,
`tools/editorial-test-scheduler/resume.json` suspende a geração automática até essa hora.
O Worker solicita a recuperação às 10:00 desse dia. A hora de início efetiva
depende da fila do GitHub Actions. A pausa termina automaticamente à hora indicada.
O Worker não expõe uma página pública.

Para o ativar no plano gratuito, configurar estes segredos no repositório.

- Recomenda-se uma GitHub App instalada apenas em `Noticias-de-ontem/site`, com
  permissão **Actions** de leitura e escrita. Guardar o identificador de cliente,
  o identificador da instalação e a chave privada nos segredos
  `EDITORIAL_GITHUB_APP_CLIENT_ID`, `EDITORIAL_GITHUB_APP_INSTALLATION_ID` e
  `EDITORIAL_GITHUB_APP_PRIVATE_KEY`. O Worker emite um token de instalação
  temporário para cada execução, limitado ao repositório e à permissão Actions.
  Criar a App em **Settings → Developer settings → GitHub Apps**, desativar o
  webhook, gerar a chave privada e instalar a App apenas neste repositório.
  O identificador de cliente aparece nas definições da App e o identificador
  da instalação na página da instalação. A chave privada pode ser colada com as
  quebras de linha originais. Consultar a [documentação de autenticação](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation).
- Em alternativa, `EDITORIAL_DISPATCH_TOKEN` aceita um token de granularidade
  fina da conta proprietária, limitado a este repositório e com Actions de escrita.
  O GitHub limita a escrita de tokens de granularidade fina em repositórios de
  outros utilizadores.
- `CLOUDFLARE_SCHEDULER_API_TOKEN` deve ter permissão de administração de Workers
  ao nível do produto na conta pretendida para criar o Worker. Pode ser omitido se o segredo
  `CLOUDFLARE_API_TOKEN` já tiver essa permissão. Consultar as [permissões de Workers](https://developers.cloudflare.com/workers/authorization/workers/).

Manter `CLOUDFLARE_FREE_ONLY=1` apenas quando a conta estiver no plano Free.
Executar o workflow na branch `teste` com `scheduler_setup=true`. A execução
`model_smoke=true` verifica os modelos sem alterar a fila de revisão e consulta o
acesso aos metadados do Worker. O acesso aos metadados não garante permissão de criação.
O token de inferência pode permanecer separado do token de implantação.

Os testes locais correm com `node --test tools/editorial-test-scheduler/*.test.mjs`.
Após a integração na `main`, remover o Worker para evitar execuções de teste
desnecessárias. A implantação não ocorre apenas por existir este código.

## Processo

1. Restaura o índice verificado do Hugging Face. Se estiver indisponível, a descoberta pode recuperar capturas e validar a data na página original. O estado da edição fica em `editorial_runs/`.
2. Descobre candidatos no arquivo e ordena-os localmente com sinais de baixo custo. A pesquisa pode alargar-se a outros candidatos quando os primeiros não chegam. O arquivo não tem um limite permanente de notícias elegíveis.
3. Executa a triagem, análise factual, auditoria, redação e revisão. As respostas válidas ficam em cache por data e por identidade da configuração.
4. Prepara dois slots de cinco opções e três sugestões externas. Até duas opções de interesse moderado podem aparecer assinaladas para revisão manual quando existem pelo menos oito opções de interesse elevado e a evidência factual foi validada. A aprovação automática exclui essas opções.
5. A auditoria determinística verifica a edição antes de atualizar a fila. Uma edição incompleta deixa a fila anterior intacta. O mesmo workflow revê as aprovações elegíveis e prepara os textos aprovados em PT e EN e as imagens.

Na branch `teste`, uma alteração humana à fila inicia a preparação através do
workflow diário. As antigas ações manuais de aprovação e de imagens encaminham
o pedido para esse mesmo ciclo. As falhas de preparação guardam o progresso e
voltam a ser tentadas nas execuções seguintes. Na `main`, o ciclo acompanha
as execuções agendadas depois da integração das alterações.

As paráfrases com pouca sobreposição lexical passam por uma verificação separada
da fonte e do texto. Quando a redação falha, um excerto da fonte pode ser
recuperado após as verificações locais. Estas opções aparecem assinaladas na
revisão e ficam excluídas da aprovação automática.

Quando o orçamento de pedidos ou o tempo restante diminui, o processo pode
reavaliar uma reserva antes de continuar a pesquisa. As opções de menor
interesse continuam a exigir validação factual independente e ficam assinaladas
para aprovação manual. Se não houver oito opções fortes e uma reserva segura,
a edição fica pendente de recuperação.

O estado da data guarda o resultado e o relatório de auditoria. As métricas de pedidos, modelos, duração e utilização da cache ficam em `temp_pregen/editorial_runtime/` e são incluídas no artefacto da execução. Os dados intermédios são reutilizados através da cache do GitHub Actions. A concorrência por branch impede duas execuções deste workflow em simultâneo.

## Verificação dos modelos em 19 de dezembro de 2026

Os catálogos autenticados da Google, Cloudflare e NVIDIA listaram os modelos
configurados. A Google anunciou os Gemma 4 como gratuitos. A Cloudflare inclui
10 000 neurónios diários no plano Free. A NVIDIA permanece fora da rotação
automática de produção. Não foi necessário trocar os identificadores.

Os testes visuais com uma imagem sintética devolveram HTTP 503 nos dois Gemma
da Google. A disponibilidade no catálogo não garante uma resposta em cada
pedido. A Cloudflare continua a ser a primeira rota visual e as falhas
temporárias ficam sujeitas à recuperação e aos limites existentes. Os dois
pedidos de teste foram contabilizados no orçamento partilhado.

Consultar os preços da [Google](https://aistudio.google.com/docs/pricing#gemma-4)
e da [Cloudflare](https://developers.cloudflare.com/workers-ai/platform/pricing/).

## Modelos e limites

Os modelos e limites estão em `editorial_models.json`. A ordem dos fornecedores pode mudar na auditoria para privilegiar um fornecedor diferente do usado na análise. Quando isso não é possível, a revisão regista `same_provider_fallback`.

Na verificação de 18 de dezembro de 2026, os três modelos de texto configurados
na Cloudflare devolveram JSON válido. A visão da Gemma na Cloudflare também
respondeu. A Gemma 26B respondeu em texto na Google. A Gemma 31B em texto e os
dois modelos de visão devolveram erros temporários 503. O fluxo passa a tentar
a visão da Cloudflare primeiro quando a opção gratuita está ativa e conserva
a Google como alternativa. A reserva para redação e revisão permanece protegida.
Consultar a [execução de verificação](https://github.com/Noticias-de-ontem/site/actions/runs/50268236811).

Configure as chaves existentes como secrets do GitHub Actions. Cloudflare é opcional. Para o ativar, crie os secrets `CLOUDFLARE_ACCOUNT_ID` e `CLOUDFLARE_API_TOKEN` com acesso a Workers AI e a variável `CLOUDFLARE_FREE_ONLY=1` apenas se a conta estiver no plano gratuito. O código não altera planos nem ativa faturação. Uma conta paga pode cobrar utilização acima da franquia, pelo que a verificação do plano é necessária antes de ativar esta opção.

Erros temporários são repetidos dentro da execução com limites de rondas e tempo. Quotas diárias e limites de orçamento deixam a edição para recuperação posterior. Erros de credenciais ou pedidos inválidos exigem atenção. Consulte `editorial_runs/<data>.json` e o artefacto do workflow para identificar o estágio e a causa.

## Testes locais

Execute `python -m pytest -q`. Para uma execução real, configure as credenciais e restaure previamente o índice verificado no diretório `arquivo_cdxj`. O comando `python scripts/generate_editorial_day.py --date AAAA-MM-DD` altera a fila e os ficheiros locais de revisão. Use uma cópia de trabalho isolada para ensaios.

---

# Operação editorial

## Arquivo e seleção

O inventário de capturas e o índice de artigos verificados são publicados em
datasets separados no Hugging Face. O inventário conserva os apontadores para
as capturas. A data editorial vem da página recuperada e exige evidência própria.
O processo progressivo continua pelos prefixos ainda por processar. Uma captura
inventariada ainda não equivale a uma notícia lida ou avaliada.

O modelo E5 representa cada título distinto com data original confirmada no
GitHub. A ordenação local compara lotes de 120 e propõe até quatro candidatas
de cada lote. A IA aprofunda os títulos propostos em grupos de até 24. Os
restantes mantêm-se na reserva e são avaliados progressivamente quando faltam
opções válidas. A análise e a revisão começam com orçamentos de 36 e 16 notícias
e podem avançar para novos grupos. A comparação global precede a redação
individual. As métricas por edição ficam no relatório da execução diária.

Durante a mesma tentativa, as falhas de fornecedor permitem retomar a pesquisa
já concluída a partir de uma cópia temporária integral. As verificações de título
e data voltam a correr. Se faltarem notícias, o arquivo estiver indisponível ou
a cópia estiver danificada, a pesquisa volta a consultar as fontes. As execuções
seguintes consultam novamente os índices e aproveitam as decisões válidas em cache.

A triagem não desconta pontos pela frequência no perfil. Na comparação global,
a exclusão por repetição exige três referências distintas a publicações dos
30 dias anteriores sobre o mesmo assunto e sob o mesmo ângulo. A aprendizagem de preferências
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

`EDITORIAL_APPROVAL_MODE` aceita `auto`, `manual`, `shadow`, `partial` e `autonomous`.
O valor predefinido é `auto`. Sem validação guardada, acompanha as escolhas humanas.
A recomendação usa a revisão editorial independente.
O relatório compara recomendações com decisões humanas confirmadas durante 30 dias.
Os modos de aprovação exigem pelo menos 90% de concordância, cobertura de 30 dias
e zero erros críticos assinalados. O workflow guarda a validação em
`editorial_runs/approval_activation.json` e passa à aprovação autónoma. Um erro crítico
assinalado suspende o modo automático até revisão da validação guardada.
`EDITORIAL_PUBLICATION_SUSPENDED=true` suspende a aprovação automática e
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
diário escolhe uma edição de cada vez dentro de uma janela de 14 dias. Na `teste`,
o Worker solicita a recuperação nos horários UTC indicados acima. Na `main`, o
workflow de recuperação tem o seu próprio agendamento. Após várias tentativas, o estado assinala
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

A seleção diária consulta também os metadados do índice adicional de capturas
no Hugging Face antes do primeiro lote editorial. A cache factual, por si só, já
não encerra a seleção. A primeira vaga de recuperação compara os metadados
disponíveis por ano e mantém os restantes apontadores elegíveis para novas
rondas. O limite da vaga controla pedidos simultâneos e tempo de recuperação.
A data da captura e as pistas do URL nunca substituem a data original,
confirmada na página. A relevância de uma página ainda não recuperada é apenas
uma estimativa baseada nos metadados disponíveis.

As pistas de publicação de outros dias são consultadas quando existem no índice
adicional. Sem uma pista ou uma página já verificada, uma captura feita noutro
dia pode ainda não ser encontrada para a data original. O enriquecimento
progressivo acrescenta factos verificados à medida que percorre o arquivo.

As opções novas conservam, quando disponível, um vetor E5 quantizado e identificado
pela versão do modelo. O treino semanal reutiliza esse vetor sem exigir acesso
ao computador local. A ausência do vetor permite continuar com os sinais textuais.
O modelo só influencia a seleção depois de existirem decisões humanas confirmadas.

## Fotografias e texto das capas

O gerador tenta primeiro a fotografia da notícia arquivada. Quando a pesquisa
externa não encontra uma imagem, pode usar uma fotografia temática da biblioteca
`assets/editorial_backgrounds`. A legenda identifica-a como ilustrativa e inclui
o autor, a licença e a ligação à fonte. O catálogo guarda as condições de uso e
os termos que permitem selecionar cada fotografia. Sem correspondência, é criada
uma ilustração temática identificada na legenda.

As descrições visuais das capas são limitadas a 110 caracteres. O renderizador
preserva o texto completo ou omite a descrição visual quando esta não cabe.
As verificações de publicação rejeitam texto incompleto ou referências temporais
relativas.
