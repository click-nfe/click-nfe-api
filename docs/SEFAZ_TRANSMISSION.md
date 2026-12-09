# Checkpoint SEFAZ — NF-e modelo 55

O serviço envia uma NF-e filha assinada por lote síncrono (`indSinc=1`; NT 2025.001, rejeição 452). Cada POST salva uma tentativa antes da chamada externa. Resposta ambígua, falha de rede ou queda do processo bloqueia novo POST: use a consulta de recibo ou da chave para reconciliar. Não há repetição automática da autorização.

## Configuração

A transmissão inicia **desabilitada**. A migration `e62a7b9c104d` cria `sefaz_endpoints` e carrega os 27 cUFs com as três URLs HTTPS de NF-e modelo 55. A carga é um snapshot local da [relação oficial de serviços](https://dfe-portal.svrs.rs.gov.br/Nfe/Servicos) e da [relação de UFs por autorizador](https://www.nfe.fazenda.gov.br/portal/webServices.aspx?tipoConteudo=OUC%2FYVNWZfo%3D), consultadas em 2026-10-01. Ceará usa a SVRS, conforme [SEFAZ-CE](https://nfe.sefaz.ce.gov.br/pages/informacoes/web_services.jsf); Maranhão usa a SVAN. A migration é executada pelo serviço de migração no deploy, antes de ligar a transmissão. Para ajustes posteriores, altere as linhas da tabela ou aplique um override pontual no ambiente. Exemplo opcional para PR:

```dotenv
NFE_SEFAZ_PRODUCTION_ENDPOINTS_JSON={"41":{"authorization":"https://nfe.sefa.pr.gov.br/nfe/NFeAutorizacao4","receipt":"https://nfe.sefa.pr.gov.br/nfe/NFeRetAutorizacao4","protocol":"https://nfe.sefa.pr.gov.br/nfe/NFeConsultaProtocolo4"}}
NFE_SEFAZ_TRANSMISSION_ENABLED=false
```

`NFE_SEFAZ_PRODUCTION_ENDPOINTS_JSON` é opcional e sobrescreve campos dos cUFs ativos no catálogo. Não reutilize endpoints de NFC-e. A API não consulta WSDL automaticamente; confirme o endpoint e o credenciamento da UF antes do primeiro envio real. O A1 ativo vinculado à emissão é resolvido pelo cofre já existente e usado também no TLS mútuo. O XML assinado é verificado novamente antes da transmissão. Para o primeiro envio use o piloto por cliente descrito abaixo.

## Piloto SP: ensaio técnico e primeira emissão pela interface

1. Confirme o **estabelecimento emitente** (UF SP, cUF 35), IE, credenciamento para NF-e modelo 55 no ambiente que será usado e A1 ativo cadastrado na Click para o cliente. Confira com o fiscal a operação e as regras de SP. Desembaraço em SP, sozinho, não define o autorizador. Antes do piloto de produção, confirme que a operação não foi autorizada por outro emissor e alinhe série/próximo número com o ERP. Cancelamento e inutilização ainda não estão disponíveis pela Click; combine o procedimento com o responsável.
2. Para o **ensaio de homologação**, use o XML individual numerado, validado, não assinado da etapa 7. A equipe técnica usa a mesma versão da API, acesso ao cofre já cadastrado e uma pasta privada e persistente (não use o disco efêmero do Cloud Run). O comando altera só uma cópia: numeração de teste, data, chave, ambiente e nome do destinatário. Não altera o original, o rascunho, o contador nem o status da etapa 9. Escolha no ambiente de testes uma combinação de série/número livre, diferente da origem. A API de produção pode continuar desligada durante todo o ensaio.
3. Na configuração **do processo de ensaio** habilite apenas `NFE_SEFAZ_SP_HOMOLOGATION_ENABLED=true`. Exemplo (substitua os UUIDs e a numeração; não informe o certificado nem a senha no terminal):

   ```sh
   flask --app wsgi sefaz-sp-teste preparar --org "$ORG_ID" --cliente "$CLIENTE_ID" --serie 2 --numero 1 origem.xml homologacao.xml
   flask --app wsgi sefaz-sp-teste enviar --org "$ORG_ID" --cliente "$CLIENTE_ID" homologacao.xml
   flask --app wsgi sefaz-sp-teste consultar --org "$ORG_ID" --cliente "$CLIENTE_ID" homologacao.xml
   ```

   O envio aceita somente XML assinado de SP com `tpAmb=2` e usa exclusivamente os [endereços oficiais de homologação paulista](https://portal.fazenda.sp.gov.br/servicos/nfe/Paginas/URL-WEBSERVICES.aspx). O recibo do teste é o resultado exibido com chave e protocolo. Em caso de timeout, guarde a cópia e o marcador de envio na mesma pasta; use apenas `consultar` pela chave. Confira autorização (`cStat=100` ou `150` e protocolo) antes de liberar o piloto.
4. **Produção:** implante a API, verifique o catálogo ativo para cUF 35 e configure, na mesma revisão do Cloud Run, `NFE_SEFAZ_PILOT_IMPORTER_IDS=<UUID do cadastro do cliente>` e `NFE_SEFAZ_TRANSMISSION_ENABLED=true`. **Lista vazia não restringe por cliente** (comportamento anterior); o valor é UUID de cliente, não CNPJ nem ID de processo. Retirar um cliente da lista bloqueia novos envios dele e mantém a consulta de resultados pendentes com a transmissão global ligada.
5. Na Click, etapa 7: gerar XML de produção com número e validar. Etapa 8: assinar com o A1. Etapa 9: um administrador confere a chave, escolhe **Transmitir à SEFAZ** e confirma. Só entregue o XML autorizado (`nfeProc`) e o DANFE definitivo após a confirmação do protocolo. Se a resposta for incerta, use **Consultar resultado**. Em caso de rejeição, guarde código e motivo para correção antes de qualquer nova tentativa.

## Fluxo por filha

- `GET /nfe-drafts/{id}/sefaz`: situação, últimas respostas, orientação e tentativas, sem material do A1.
- `POST /nfe-drafts/{id}/sefaz/transmit`: somente admin e estado `signed`; pode resultar em autorização, rejeição, recibo ou resultado incerto. **Não repetir este POST após erro de comunicação.**
- `POST /nfe-drafts/{id}/sefaz/reconcile`: consulta recibo quando disponível e chave nos demais casos. Uma consulta `217` não autoriza novo envio automático.
- Com o painel aberto por um administrador, um envio pendente dispara consultas de acompanhamento em intervalos crescentes, com limite. Fechar o painel interrompe as consultas; o estado persistido permite retomá-las ao abrir novamente. A consulta manual continua disponível.
- `GET /nfe-drafts/{id}/sefaz/authorized-xml`: `nfeProc` com protocolo, apenas após autorização.
- `GET /nfe-drafts/{id}/sefaz/danfe`: PDF do DANFE por NF-e filha autorizada, com chave e protocolo conferidos com o `nfeProc` persistido. Aceita modelo 55, retrato ou paisagem, produção e emissão normal; responde 400 antes da autorização ou para outro leiaute.

O PDF da etapa de assinatura continua identificado como prévia sem valor fiscal. O DANFE após autorização é renderizado com BrazilFiscalReport 1.1.1 a partir do XML autorizado; as especificações do MOC 7.0, Anexo II, devem ser confrontadas com uma emissão representativa antes do uso operacional. Cancelamento, carta de correção, contingência, inutilização e recuperação de rejeições com uma nova versão fiscal continuam pendentes. O transporte não foi testado contra a SEFAZ real; testes automatizados usam respostas e conexão simuladas. A migration foi criada para revisão; não foi executada neste trabalho.

Referência fiscal: Portal Nacional da NF-e, Documentos > Manuais > MOC 7.0 > Anexo II — Manual de Especificações Técnicas do DANFE e Código de Barras (https://www.nfe.fazenda.gov.br/portal/listaConteudo.aspx?tipoConteudo=ndIjl+iEFdE%3D).

### DANFE em retrato — NT 2026.010, checkpoint 1

O DANFE autorizado e as prévias da NF-e modelo 55 usam o mesmo leiaute de itens e totais em retrato. Gere o PDF a partir do XML existente pelo download habitual; não é necessário gerar outro XML, reservar numeração ou retransmitir. Na etapa 7, o rascunho sem número continua sem chave, código de barras de autorização ou protocolo, e com a indicação de prévia em todas as páginas.

Para conferir uma emissão com IBS/CBS:

- Compare o CRT do emitente e, por item, o NCM, a classificação tributária, as bases, as alíquotas e os valores com o XML.
- Confira o bloco de totais com `IBSCBSTot` e `ISTot`. Um valor explicitamente zerado aparece como zero; um valor ausente fica em branco. O total da nota exibido é `ICMSTot/vNF`; não se adicionam IBS/CBS novamente.
- Mantenha o PDF junto ao XML usado na conferência. Os arquivos fiscais reais de clientes não integram os testes do repositório.

Referência: [NT 2026.010 v1.00, itens 4.1–4.4 e modelo vertical](https://www.nfe.fazenda.gov.br/portal/exibirArquivo.aspx?conteudo=ugn4MYF5PLg%3D). O suporte a impressão em paisagem e a validação do cálculo dos tributos a partir da DUIMP são entregas distintas.


### DANFE em paisagem e casos tributários — checkpoint 2

Na etapa 6, abra **Configurar nota → Dados gerais → Orientação do DANFE**. Retrato é o padrão, inclusive para rascunhos antigos. A escolha pertence à NF-e filha editada. A API aceita `document.print_type` igual a `"1"` (retrato) ou `"2"` (paisagem) e grava a escolha em `ide/tpImp`.

- **Sem número:** salve no rascunho e baixe a prévia na etapa 7. O canhoto em paisagem diz “SEM NÚMERO”. Não há reserva de sequência.
- **Com número:** após editar o rascunho, gere e valide a nova versão do XML na etapa 7. Cada PDF segue a orientação do seu próprio XML. As versões anteriores e as notas já assinadas ou autorizadas são preservadas.
- **Conferência fiscal:** compare o IS do item (base, alíquota e valor) e o total `ISTot/vIS`. Para monofasia, confira os quatro campos de `IBSCBSTot/gMono`, distinguindo `vIBSMonoReten/vCBSMonoReten` de retenção anterior (`...Ret`). Para IBS UF, IBS Município e CBS, confira a alíquota efetiva do respectivo `gRed` quando presente, inclusive zero, ou a nominal quando não houver o grupo. O PDF não recalcula o tributo.
- **Publicação:** disponibilize a API antes do seletor no front-end. Os testes usam documentos sintéticos, incluindo paginação e autorização simulada; a conferência com XMLs fiscais representativos continua necessária.
