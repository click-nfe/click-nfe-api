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

## Pausar

Encerrar os testes no painel e remover apenas a variável do ensaio:

```bash
gcloud run services update click-nfe-api \
  --project=click-nfe-project --region=southamerica-east1 \
  --remove-env-vars=NFE_SIGN_LINK_TEST_ORG
```

Isso impede novos acessos ao ensaio, sem apagar registros e sem interromper as atualizações de LCR. Confirmar a AC do futuro piloto antes da [validação de A1 real em ambiente isolado](assinatura-por-link.md). O ensaio não valida a cadeia de um cliente e não testa o e-CNPJ do transmissor.
