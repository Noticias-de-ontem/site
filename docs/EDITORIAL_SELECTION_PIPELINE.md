# Arquitetura editorial e operação

As pistas de URL de todos os dias têm uma cópia inicial imutável no Hugging Face,
na revisão `6d59da177003536fcc489ee1f35d9e485aef9d92` do índice de capturas.
O leitor da branch principal consulta essa cópia e as atualizações do índice.
Uma pista de URL nunca substitui a verificação da data na página original.

## Objetivo

A fila diária usa a coleção completa de capturas do Arquivo.pt como universo pesquisável. Não existe um corte editorial permanente de 30, 600 ou 2 400 notícias por dia. Limites numéricos e temporais configuram apenas cada execução; capturas e candidatos não processados mantêm-se elegíveis e o estado de leitura permite continuar em execuções posteriores.

## Seleção das notícias principais

As publicações deslocadas no calendário conservam a identidade original.
A seleção e a auditoria contam apenas os lugares da edição da data pedida.
O mesmo workflow atualiza as sugestões de contexto do dia e recupera edições
incompletas em execuções agendadas separadas.

1. O índice CDXJ guarda URLs, digests e horas de captura. Estes dados identificam páginas a recuperar, mas não determinam a data da notícia. As partições `publication_hints` permitem procurar também URLs com uma data diferente do dia de captura. A elegibilidade editorial exige a data original da página com evidência verificável e separada da data de captura.
2. O código confirma o dia e o mês da publicação original de cada título distinto, exige um ano anterior à edição e exclui endereços sem título real. Uma pista de URL continua disponível para recuperação da página. O modelo multilingue E5 corre no GitHub e representa todos os títulos elegíveis. A pontuação local combina esse sinal com critérios editoriais. Em produção, a seleção aguarda recuperação se o modelo não conseguir representar todos os títulos.
3. Todos os títulos verificados recebem uma triagem inicial da IA em lotes de até 120. A triagem começa logo com os factos cuja data já está confirmada e continua à medida que novas capturas são verificadas; uma falha remota não bloqueia o trabalho já seguro. A ordenação local cria pistas de diversidade por fonte, categoria e década, mas não exclui registos. Até seis candidatos de cada lote entram na ordenação global; os restantes ficam na reserva e podem ser promovidos quando faltam opções válidas. Até 100 finalistas formam a shortlist inicial; a análise detalhada percorre-a por etapas e promove a reserva quando necessário. A seleção final só é concluída depois de a descoberta disponível terminar, mantendo todos os outros títulos verificados na comparação e na reserva. A análise consulta o conteúdo, uma segunda avaliação verifica a relevância e o suporte factual e a seleção global compara as opções aprovadas. A redação trata uma notícia de cada vez. As decisões de triagem ficam guardadas por lote para as retomas. A triagem editorial também compara ocorrências verificadas de todos os anos da data-alvo. Uma ocorrência concluída pode ocupar o primeiro lugar quando o seu início ou ponto decisivo alterou amplamente a vida quotidiana, serviços, direitos ou instituições; a familiaridade posterior ou o fim dos efeitos não anulam o impacto documentado.

Cada lote regista o início e a conclusão no log do workflow. O modelo CPU de reserva é guardado numa cache independente mesmo quando a execução é cancelada, para que uma retoma não tenha de o descarregar novamente.
4. Só na comparação dos finalistas se consulta a frequência de publicação no perfil. A exclusão por repetição exige três publicações distintas sobre o mesmo assunto e sob o mesmo ângulo nos 30 dias anteriores à edição. Usam-se apenas as opções publicadas e a data da edição original, mesmo após uma correção no calendário. Um desenvolvimento distinto continua elegível. A reserva permite substituir exclusões antes da redação. Na escolha final, uma notícia internacional de grande impacto pode ficar em primeiro lugar sem ligação direta a Portugal.
5. A data-alvo é incluída em cada etapa editorial, independentemente do dia em que a execução ocorre. O código verifica a data de publicação original antes da triagem; a data do acontecimento descrito é tratada como informação separada.
6. Cada ficha pendente regista as versões do processo editorial e da seleção. O agendador regenera primeiro as datas pendentes da versão anterior e só substitui os dados antigos depois de gerar uma ficha completa com dois horários de cinco opções e dez histórias distintas. O review esconde opções pendentes desatualizadas e datas passadas, mas mantém todos os registos no JSON para evitar apagar acidentalmente decisões ou histórico.

7. As capturas guardadas ficam disponíveis independentemente do domínio. Um filtro de fontes só é aplicado quando é configurado explicitamente. A lista de jornais conhecidos serve como apoio à pesquisa complementar.
8. A seleção exige pontuações mínimas de relevância e de interesse do público. Os mínimos de relevância para validação são 35 para notícias nacionais de interesse forte e 65 para internacionais. As opções de interesse moderado exigem 25 e 55, respetivamente. A geração internacional mantém critérios adicionais de impacto histórico.
9. Os títulos têm um máximo de 70 caracteres, com preferência por 60. A revisão verifica a integridade dos metadados e procura mudanças indevidas de acontecimentos previstos para resultados concluídos. A recomendação independente fica vinculada à opção selecionada: o facto tem de partilhar evidência concreta com o título ou a fonte dessa opção. Comparações com as restantes opções não podem trazer factos emprestados para a justificação do vencedor.
10. Uma fotografia escolhida automaticamente precisa de uma avaliação visual favorável para os dois formatos. Se a avaliação falhar ou estiver indisponível, é utilizada uma ilustração identificada na legenda.
11. Uma tentativa diária pode executar várias rondas de recolha, triagem e revisão no mesmo workflow. Se uma API de IA interromper a seleção, a ronda seguinte reutiliza os registos e decisões guardados e repete as verificações de elegibilidade. Uma falha temporária do arquivo mantém a descoberta marcada como incompleta; não é apresentada como pesquisa concluída. Se uma ronda não acrescentar factos ou decisões editoriais, o workflow guarda o estado e cede a nova tentativa para depois do intervalo do arquivo, em vez de repetir pedidos durante horas. A edição só substitui a fila após validar os dois slots e as três sugestões. O prazo total e as quotas gratuitas continuam a ser respeitados. Se uma indisponibilidade, uma quota esgotada ou a falta de progresso impedir a conclusão, o estado e a cache ficam guardados para retoma automática ou diagnóstico.

## Sugestões

As sugestões de efemérides usam a Wikipédia como uma fonte de candidatos e pedem à IA que proponha acontecimentos próprios. Uma proposta própria só entra com URL direta, data histórica exata e evidência consultável. As sugestões ligadas a acontecimentos atuais pesquisam um catálogo lexical das partições verificadas de todo o calendário. O catálogo é atualizado por partição a partir do Hugging Face e guardado na cache do GitHub Actions. Se a atualização falhar, mantém os dados anteriores e tenta novamente numa execução posterior. As propostas ficam dentro da ficha de sugestões do dia.

As três sugestões do dia são partilhadas pelos dois slots para poderem ser usadas em qualquer um deles. Cada conjunto é verificado para evitar sugestões repetidas.

A verificação das fontes de efemérides decorre em pequenos grupos, com um prazo por grupo e uma ordem de resultados estável. A revisão editorial das efemérides também tem um limite por execução. As sugestões sem prova suficiente continuam excluídas.

## Preferências e aprovação

Apenas escolhas que a pessoa confirma explicitamente alimentam preferências futuras. Opções não escolhidas não são rótulos negativos e o estado `published` por si só não prova quem escolheu a notícia. O ficheiro [Decisões editoriais a confirmar](EDITORIAL_DECISIONS_TO_CONFIRM.md) lista 75 escolhas desde o lançamento em 23 de outubro de 2026; todas estão por confirmar.

O modo predefinido acompanha as escolhas humanas. Após 30 dias cobertos, concordância mínima de 90% e zero erros críticos, o workflow regista a validação em `editorial_runs/approval_activation.json` e passa à aprovação autónoma. Cada escolha continua sujeita a uma revisão atualizada. Um erro crítico assinalado suspende a aprovação automática até revisão da validação guardada. A suspensão imediata está disponível através de `EDITORIAL_PUBLICATION_SUSPENDED`. Ver [Operação editorial](EDITORIAL_OPERATIONS.md).

## Execução sem computador local

A geração diária, a recuperação de dias incompletos, a recuperação progressiva de capturas e a criação de vetores executam em GitHub Actions. Hugging Face conserva os índices factuais, vetores e estado de recuperação. O modelo semântico E5 é opcional para a triagem; quando não está disponível, a ordenação local e a procura lexical continuam funcionais.

A geração processa um dia por edição. Cada execução pode tentar recuperar até 12 000 capturas, com um orçamento de dez minutos para essa pesquisa. Estes são limites operacionais para respeitar APIs e quotas gratuitas. O estado guardado permite retomar a pesquisa. A geração diária tem verificações adicionais para retentar apenas edições cujo prazo de recuperação já passou. Os prompts usam pausas, modelos de recurso e validação de respostas para lidar com limites da Google e da Cloudflare. A alternativa temporária em CPU corre no runner do GitHub quando necessária.

A pesquisa complementar ao vivo no Arquivo.pt tem um prazo de cinco minutos por execução. O índice guarda o ponto de continuação por dia. As tentativas seguintes avançam pelos anos, termos e páginas, incluindo após falhas temporárias. As capturas guardadas continuam elegíveis.

## Limites que continuam visíveis

- O índice factual cobre artigos que já foram recuperados e verificados; ainda não representa o texto de cada captura CDXJ. A varredura progressiva continua a aumentar essa cobertura.
- Uma edição procura completar as opções em várias rondas da mesma tentativa. Uma quota esgotada ou uma falha temporária pode exigir retoma automática posterior. A fila conserva a versão anterior enquanto a nova edição não passar a auditoria.
- URLs sem uma data no caminho só chegam ao dia editorial correto depois de a recuperação progressiva confirmar a data na página. A cobertura depende desse processo e da disponibilidade das páginas.
- O relatório de qualidade regista a completude de cada data sem alterar a fila.
- A unidade local e `D:\arquivo_cdxj` servem para inspeção e testes iniciais. A operação normal futura não depende de um computador local ligado.

## Trabalho manual necessário

1. Rever a lista de escolhas publicadas desde 23 de outubro e marcar apenas as que reconhece como escolhas suas. Não é necessário marcar as restantes.
2. Rever as novas fichas no `review_pt.html` e aprovar ou rejeitar cada opção como habitualmente.
3. Manter configurados no GitHub os segredos de acesso ao arquivo e aos fornecedores ativos, incluindo `HF_TOKEN`, `GEMINI_API_KEY`, `CLOUDFLARE_API_TOKEN` e `IMGBB_API_KEY`. A configuração Cloudflare exige também `CLOUDFLARE_ACCOUNT_ID` e a variável `CLOUDFLARE_FREE_ONLY=1` para a conta gratuita. O `.env` local não é copiado para Actions.
4. Não é necessário contactar o Arquivo.pt/FCT para esta implementação.
