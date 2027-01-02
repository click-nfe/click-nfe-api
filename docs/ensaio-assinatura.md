# Assinatura por link: ensaio com amostra

Teste dentro da Click, isolado por rotas e dados. Usa o serviço e o banco já existentes. Não cria um segundo projeto de nuvem. Disponível somente a administradores ativos de uma organização explicitamente escolhida. Qualquer usuário com o link e o código pode testar como convidado. Nunca registrar o corpo das requisições ou o fragmento da URL nem habilitar gravação de sessão nas telas de assinatura.

## Publicação e ativação

1. Integrar a API, aprovar o Cloud Build e conferir a migração `4be812856f13` após `aa407964d5e0`. A tabela `sign_tests` contém um registro temporário por administrador, sem vínculos a notas ou sequências. A coluna opcional `pilot_cnpj` é nula nas demonstrações anteriores. No PostgreSQL usa RLS sem políticas públicas: o backend precisa ser o proprietário da tabela (mesma identidade de banco da migração). Não liberar acesso ao cliente do Supabase.
2. Publicar o painel com a página `/dashboard/configuracoes/assinatura-teste`. A página `/assinar/teste` deve estar acessível sem login no domínio HTTPS da Click. Manter os controles reais `NFE_SIGN_LINK_ENABLED` e `NFE_SIGN_LINK_TRANSMIT` ausentes ou falsos. O ensaio é desabilitado se qualquer um estiver ativo.
3. No Cloud Shell, com o arquivo do [PR 89](https://github.com/click-nfe/click-nfe-api/pull/89), executar `python3 ~/click_icp_89.py testar`. Exigir a revisão nova com 100% do tráfego, a agenda ativa, execução de atualização posterior ao primeiro disparo agendado, listas vigentes, ICP_VALIDADA e LEITURA_ICP_OK. Se necessário, investigar o [agendamento de LCRs](icp-lcr.md) antes de prosseguir. O job do leitor é temporário e pode gerar custo.
4. Confirmar o slug da organização. Para o Grupo Casco, com o bucket do projeto e sem diretório manual de confiança, atualizar somente estas duas variáveis. O comando cria uma revisão do serviço HTTP; esperar a conclusão.

```bash
gcloud run services update click-nfe-api \
  --project=click-nfe-project --region=southamerica-east1 \
  --update-env-vars=NFE_SIGN_LINK_TEST_ORG=casco-group,NFE_SIGN_LINK_TRUST_BUCKET=click-nfe-icp-881716800915
```

## Conferir a demonstração com certificado fictício

1. Como administrador, abrir Configurações → Assinatura por link. Aguardar “Leitura validada pela API”. A verificação do conjunto de LCRs é independente da assinatura. A ausência do conjunto válido impede criar e assinar a amostra.
2. Gerar convite, guardar o código de oito dígitos e abrir a visão do cliente em outra aba ou colar o link em janela anônima. Não enviar credenciais reais. O convite é de uso único, dura 30 minutos e bloqueia após cinco códigos errados. Recarregar a tela de gestão oculta os dados de acesso.
3. Usar o código e conferir prévias do DANFE e XML, UF PR, série 77, nº 1, R$ 100,00, tpAmb=2. A assinatura usa um PKCS#12 fictício gerado e aberto no navegador. O teste não pede A1 nem senha. A API só aceita a amostra do convite e o perfil de certificado temporário de teste. Não há envio à SEFAZ, inclusive em homologação.
4. Confirmar “Teste concluído” e “Assinatura verificada” no painel. Baixar o XML assinado e encerrar o teste para apagar o registro. O prazo de 30 minutos invalida o acesso do convidado, mas não apaga por si só o resultado do operador. Revogar interrompe um convite pendente.

## Identificar a certificadora do piloto

Com o ensaio já ativado, a seção **Conferir a certificadora do piloto** é apresentada apenas aos administradores da organização de teste. O painel recebe da API o certificado público da AC emissora e as datas das listas do mesmo conjunto validado, sem números de série de titulares. A geração identifica a versão publicada no bucket: uma nova execução com listas idênticas pode conservar a mesma geração.

- Use somente a cópia pública X.509 RSA da empresa, em .cer ou .crt (DER ou PEM, até 32 KB). Exporte sem a chave privada. Não peça arquivo .pfx/.p12 nem senha. Os dados do arquivo selecionado são tratados localmente no navegador e não são enviados à API.
- A triagem compara a vigência pela hora do dispositivo, a emissora e a assinatura do certificado com a AC do perfil. Se outra emissora aparecer, encaminhe à equipe apenas o nome em “Emitido por”. É preciso homologar a cadeia correspondente antes de usar esse perfil.
- Um resultado compatível não valida a revogação individual, o vínculo do CNPJ nem a posse da chave. Não habilita o fluxo de produção, não testa o A1 real e não assina documentos.
- A data de emissão da LCR é da autoridade certificadora. Para confirmar o disparo, cruze os registros do Scheduler com os resultados de atualização do Cloud Run. Comando somente de leitura para os últimos ciclos:

```bash
gcloud logging read '(resource.type="cloud_scheduler_job" AND resource.labels.job_id="click-icp-30min" AND resource.labels.location="southamerica-east1") OR (resource.type="cloud_run_job" AND resource.labels.job_name="click-icp-lcr" AND resource.labels.location="southamerica-east1" AND jsonPayload.acao="refresh")' \
  --project=click-nfe-project --freshness=3h --order=desc --limit=24 \
  --format='table(timestamp,resource.type,severity,httpRequest.status,jsonPayload.status,jsonPayload.resultado,jsonPayload.alterado,jsonPayload.geracao)'
```

Correlacione o início e a conclusão do disparo com um refresh bem-sucedido em seguida. O aceite do pedido pelo agendador não basta para demonstrar a publicação. Confira ainda o resultado de `python3 ~/click_icp_89.py status`. Não é necessário reinstalar o job.

## Consultar clientes com certificado cadastrado

Em **Configurações → Assinatura por link → Consultar clientes**, o administrador da organização de teste vê os clientes ativos com cadastro de certificado de produção. A consulta é manual e não é repetida a cada atualização do convite. Publicar a API antes do painel; esta consulta não requer nova migração, IAM, variável ou mudança no agendador.

- A API escolhe o certificado ativo ou, na falta dele, informa o estado do cadastro mais recente. Procura o último XML assinado vinculado ao certificado, cliente e organização. Só reconhece a emissora se o certificado público do XML tiver exatamente a impressão SHA-256 cadastrada. Não lê o cofre do A1. O painel recebe nome, CNPJ, emissora, validade e resultado, sem XML ou impressões digitais.
- **Compatível com o teste** exige a mesma validação do A1 do ensaio, incluindo o CNPJ exato, a política A1, a cadeia e as listas de revogação. A consulta não prova posse da chave. A assinatura pelo titular é validada novamente.
- **Sem XML correspondente** não exclui o cliente. Pode ser um certificado novo ou uma empresa sem emissão anterior. Conferir a cópia pública conforme a seção anterior. **Outra certificadora** indica o nome declarado no certificado, sem validar essa outra cadeia. Para priorizar uma ampliação, anotar só os nomes das emissoras e as quantidades. Se as listas estiverem indisponíveis, corrigir a leitura e repetir a consulta.
- **Usar este CNPJ** apenas preenche o formulário de teste quando não há convite pendente ou concluído. O convite só é criado no botão **Gerar convite com A1**.

## Ensaio com o A1 real do cliente

Se a demonstração já está ativa, basta publicar a migração e a API antes do painel. Não reinstalar o agendador. Manter desativadas as duas opções de produção por link. Não é necessário o certificado do transmissor. O teste não consulta nem transmite à SEFAZ, mesmo em homologação.

1. Escolher um estabelecimento ativo na organização de teste, com CNPJ numérico de 14 dígitos e e-CNPJ A1 emitido pela AC SERPRO RFB v5. A conferência pública acima é opcional. Outras cadeias exigem perfil e LCRs próprios; não importar raízes do arquivo do titular. Política A1: 2.16.76.1.2.1.10 ([DPC SERPRO RFB, seção 7.1.2](https://repositorio.serpro.gov.br/docs/dpcacserprorfb.pdf)).
2. Encerrar ou revogar o ensaio anterior. Em **Configurações → Assinatura por link**, selecionar **A1 real do cliente**, informar o CNPJ do titular e clicar em **Gerar convite com A1**. O código e o link devem seguir por canais distintos. O prazo, o limite de códigos incorretos e a revogação são os mesmos da demonstração.
3. No dispositivo do titular, conferir o CNPJ e a amostra (PR, nº 1, série 77, R$ 100,00, tpAmb=2). Apenas o CNPJ do emitente é real; os outros dados comerciais são fictícios. A chave é calculada localmente pela API, sem uma reserva. Um identificador único integra a amostra de cada convite.
4. O titular seleciona o próprio .pfx/.p12 protegido por senha (até 2 MB) no navegador, confere a prévia, registra o consentimento e assina. Não fornecer o arquivo ou a senha ao operador. O navegador confere o modelo e o CNPJ antes de assinar. O POST final contém apenas token, código, certificado público e assinatura.
5. A API recompõe o documento original e valida a política, o CNPJ completo do estabelecimento (inclusive filial), a cadeia, a vigência, as LCRs, a assinatura XML e o XSD. Com **Assinatura verificada**, o painel exibe a confirmação e o horário. O XML assinado é descartado, sem download neste modo. O registro do teste contém o CNPJ, os metadados do convite e o resultado, sem certificado, chave privada ou senha. Usar **Encerrar e apagar teste** para removê-lo.

Ao alterar `app/resources/sign_test.xml`, atualizar e testar também a impressão SHA-256 do infNFe canônico (com o marcador original) em `lib/test-nfe-sign.ts` no painel. Mudanças inesperadas na amostra impedem o uso do A1. Para reverter, encerrar os ensaios e voltar primeiro o painel; a reversão da migração descarta os registros de piloto.

## Pausar

Encerrar os testes no painel e remover apenas a variável do ensaio:

```bash
gcloud run services update click-nfe-api \
  --project=click-nfe-project --region=southamerica-east1 \
  --remove-env-vars=NFE_SIGN_LINK_TEST_ORG
```

Isso impede novos acessos ao ensaio, sem apagar registros e sem interromper as atualizações de LCR. A [homologação com o e-CNPJ do transmissor](assinatura-por-link.md) é uma etapa separada.
