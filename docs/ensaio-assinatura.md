# Assinatura por link: ensaio com amostra

Teste dentro da Click, isolado por rotas e dados. Usa o serviço e o banco já existentes. Não cria um segundo projeto de nuvem. Disponível somente a administradores ativos de uma organização explicitamente escolhida. Qualquer usuário com o link e o código pode testar como convidado. Nunca registrar o corpo das requisições ou o fragmento da URL nem habilitar gravação de sessão nas telas de assinatura.

## Publicação e ativação

1. Integrar a API, aprovar o Cloud Build e conferir a migração `aa407964d5e0` após `926a851ec5d4`. A tabela `sign_tests` contém um registro temporário por administrador, sem vínculos a notas, clientes ou sequências. No PostgreSQL usa RLS sem políticas públicas: o backend precisa ser o proprietário da tabela (mesma identidade de banco da migração). Não liberar acesso ao cliente do Supabase.
2. Publicar o painel com a página `/dashboard/configuracoes/assinatura-teste`. A página `/assinar/teste` deve estar acessível sem login no domínio HTTPS da Click. Manter os controles reais `NFE_SIGN_LINK_ENABLED` e `NFE_SIGN_LINK_TRANSMIT` ausentes ou falsos. O ensaio é desabilitado se qualquer um estiver ativo.
3. No Cloud Shell, com o arquivo do [PR 89](https://github.com/click-nfe/click-nfe-api/pull/89), executar `python3 ~/click_icp_89.py testar`. Exigir a revisão nova com 100% do tráfego, a agenda ativa, execução de atualização posterior ao primeiro disparo agendado, listas vigentes, ICP_VALIDADA e LEITURA_ICP_OK. Se necessário, investigar o [agendamento de LCRs](icp-lcr.md) antes de prosseguir. O job do leitor é temporário e pode gerar custo.
4. Confirmar o slug da organização. Para o Grupo Casco, com o bucket do projeto e sem diretório manual de confiança, atualizar somente estas duas variáveis. O comando cria uma revisão do serviço HTTP; esperar a conclusão.

```bash
gcloud run services update click-nfe-api \
  --project=click-nfe-project --region=southamerica-east1 \
  --update-env-vars=NFE_SIGN_LINK_TEST_ORG=casco-group,NFE_SIGN_LINK_TRUST_BUCKET=click-nfe-icp-881716800915
```

## Conferir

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

## Pausar

Encerrar os testes no painel e remover apenas a variável do ensaio:

```bash
gcloud run services update click-nfe-api \
  --project=click-nfe-project --region=southamerica-east1 \
  --remove-env-vars=NFE_SIGN_LINK_TEST_ORG
```

Isso impede novos acessos ao ensaio, sem apagar registros e sem interromper as atualizações de LCR. Confirmar a AC do futuro piloto antes da [validação de A1 real em ambiente isolado](assinatura-por-link.md). O ensaio não valida a cadeia de um cliente e não testa o e-CNPJ do transmissor.
