# Assinatura por link e transmissão com o e-CNPJ da Click

## Implantação sem habilitar emissão

1. Integrar a API e conferir o job de migração Alembic (926a851ec5d4, depois de d635e04971ad). Depois publicar o painel. Antes de integrar também o PR de créditos #82, que parte da mesma revisão, atualizar a dependência da migração dele se ainda não foi aplicada, ou preparar revisão de merge caso as duas já tenham sido aplicadas. Deve haver apenas uma head.
2. Manter NFE_SIGN_LINK_ENABLED e NFE_SIGN_LINK_TRANSMIT como false. O fluxo de A1 cadastrado continua separado. O recurso não cria credenciais no cadastro, não gera número, não autoriza documentos e não habilita novas UFs.
3. Em ambiente isolado, montar um diretório somente leitura indicado por NFE_SIGN_LINK_TRUST_DIR com roots.pem (somente ACs raiz ICP-Brasil confiáveis), intermediates.pem (cadeias das ACs dos emitentes e do transmissor) e crls.pem (LCRs PEM concatenadas, inclusive das ACs intermediárias). Não usar o pacote de TLS dos servidores SEFAZ como raiz de assinaturas. Provisionar a partir do [ITI](https://www.gov.br/iti/pt-br/assuntos/repositorio) e das ACs, com revisão da origem, atualização periódica antes de nextUpdate e substituição atômica do conjunto. Não há consulta de URLs enviadas pelo cliente. Sem LCR válida para a cadeia a assinatura falha.
4. Ativar NFE_SIGN_LINK_ENABLED=true no ambiente de teste. Manter NFE_SIGN_LINK_TRANSMIT=false. Mesmo sem o transmissor, concluir uma assinatura fecha a nota para edição. Use dados fictícios até homologar. Não cadastrar o e-CPF do fundador nem usar o certificado do transmissor como A1 de cliente.

## Uso

O administrador gera um link na etapa 8 de uma NF-e numerada, com XML atual e XSD aprovado. Cada filha recebe seu convite. Copiar o link e entregar o código de oito dígitos ao responsável por outro canal. Link e código não podem ser recuperados. Prazo: 30 minutos. Cinco códigos errados revogam o convite. A reemissão revoga o anterior. A alteração de versão, edição ou renumeração impede o uso do link anterior. Desativar o usuário ou remover seu acesso administrativo também impede a assinatura.

O navegador abre /assinar#token e remove o fragmento. Após validar o código, mostra os dados extraídos de infNFe e disponibiliza o XML original e DANFE. A assinatura usa o arquivo .pfx/.p12 no dispositivo. Só a assinatura e o certificado público seguem com os dados do convite para a API. O servidor monta a XMLDSig no XML original, verifica integridade, raiz do CNPJ, chave, cadeia, LCR e XSD antes de gravar. O certificado público integra o XML. Não habilitar captura de corpo, replay de sessão ou scripts externos nas rotas /assinar, /api/sign-links, /sign-links e gestão dos convites.

A etapa 9 exige ação do administrador. A CC-e continua exigindo assinatura própria do emitente pelo fluxo já existente; o e-CNPJ da Click não assina eventos de terceiros.

## Quando o e-CNPJ A1 da Click estiver disponível

Usar certificado ICP-Brasil com autenticação de cliente. [Manual da NF-e, 4.2.3](https://moc.sped.fazenda.pr.gov.br/NFe_NFCe/VisaoGeral.html). Configurar os seguintes valores na API e no job de homologação:

| Variável | Valor |
| --- | --- |
| NFE_SIGN_LINK_SENDER_CNPJ | 14 dígitos do titular exato do transmissor |
| NFE_SIGN_LINK_SENDER_PFX | Caminho absoluto do arquivo binário PKCS#12 montado, ex. /secrets/click-a1/cert.pfx |
| NFE_SIGN_LINK_SENDER_PASSWORD | Caminho absoluto de outro arquivo com a senha exata, sem quebra de linha, ex. /secrets/click-pass/password |
| NFE_SIGN_LINK_TRUST_DIR | Diretório com os três arquivos públicos definidos acima |
| NFE_SIGN_LINK_TRANSMIT | false até concluir o ensaio com dois certificados distintos |

Usar versões específicas de [segredos montados no Cloud Run](https://docs.cloud.google.com/run/docs/configuring/services/secrets). Não colocar arquivo, chave ou senha em variáveis, terminal, Git ou logs. Os caminhos são distintos. Conferir a identidade e o acesso da conta de execução de cada serviço/job.

### Ensaio PR (sem produção)

- Executar `flask --app wsgi.py sefaz status-transmissor --uf PR`. Esperado: 107. Usa apenas o transmissor em homologação; não pede autorização.
- No ambiente de ensaio, seguir [o roteiro de homologação](SEFAZ_TRANSMISSION.md) para preparar uma amostra fictícia com tpAmb=2 e A1 de um emitente de teste cadastrado, diferente do transmissor. Para testar a separação, habilitar NFE_SEFAZ_HOMOLOGATION_ENABLED apenas no job de ensaio e acrescentar `--transmissor-click` aos dois comandos existentes `sefaz enviar` e `sefaz consultar`. A consulta usa a mesma identidade de transmissão. Não repetir o envio em caso de timeout. Verificar autorização e coincidência de protocolo. Esse ensaio não altera a nota da etapa 8 nem converte XML de produção já assinado.
- Conferir também o navegador com o A1 do piloto e as LCRs reais em ambiente isolado. Somente após homologação, habilitar NFE_SIGN_LINK_TRANSMIT=true na API com os controles de UF, piloto e transmissão já existentes. Nenhuma nota sai automaticamente. A etapa 9 verifica o certificado do emitente no XML, autentica com o e-CNPJ do transmissor e registra seu CNPJ para consultas posteriores.

Para pausar, desligar NFE_SIGN_LINK_ENABLED e NFE_SIGN_LINK_TRANSMIT. Isso não cancela notas nem apaga históricos. Revogar convites pendentes; manter a identidade do transmissor e as configurações gerais para reconciliar envios já iniciados. Não reverter a migração com assinaturas gravadas.
