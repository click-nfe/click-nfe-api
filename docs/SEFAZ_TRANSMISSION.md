# Checkpoint SEFAZ — NF-e modelo 55

O serviço envia uma NF-e filha assinada por lote síncrono (`indSinc=1`; NT 2025.001, rejeição 452). Cada envio salva uma tentativa antes da chamada externa. Resposta ambígua, falha de rede ou queda do processo bloqueia novo envio: use a consulta de recibo ou da chave para reconciliar. Não há repetição automática da autorização.

## Teste na etapa 9, antes da liberação

Com a emissão assinada e sem tentativa de transmissão, um administrador pode usar
**Consultar serviço · Homologação** e **Consultar serviço · Produção**. O endpoint
`POST /nfe-drafts/<id>/sefaz/connection/<homologacao|producao>` confere a assinatura,
o A1 ativo, o XSD e os pagamentos localmente. Usa apenas a UF do emitente para
selecionar a rota de status. Só envia `consStatServ` com ambiente, UF e serviço.
Não consome número, não cria tentativa, não habilita transmissão e não envia NF-e.
Um retorno 107 não substitui o ensaio de autorização e consulta em homologação.

No pagamento, `99` exige descrição (2–60 caracteres); os demais meios não podem
enviar `xPag` (NT 2020.006, YA02a-10/20). Com `90`, o valor deve ser zero.
Essas verificações bloqueiam novos envios, sem impedir consultas de tentativas anteriores.

### HTTPS da SEFAZ-SP e da SEFAZ-PR

O cliente SOAP acrescenta as duas ACs públicas de `app/resources/sefaz/sp-icp-brasil.pem`
ao conjunto padrão do Requests apenas em HTTPS na porta 443 nestas combinações:

| cUF | Produção | Homologação |
| --- | --- | --- |
| 35 (SP) | `nfe.fazenda.sp.gov.br` | `homologacao.nfe.fazenda.sp.gov.br` |
| 41 (PR) | `nfe.sefa.pr.gov.br` | `homologacao.nfe.sefa.pr.gov.br` |

Os dois ambientes do Paraná apresentaram a mesma raiz e a mesma AC intermediária
de SP em 16/12/2026. O A1 identifica o cliente e
fica separado. Não há instalação global, download em execução ou nova tentativa de envio.
Se houver política explícita de confiança (`REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` ou
caminho em `Session.verify`), ela prevalece e deve incluir as ACs necessárias.

Origem: cadeia vigente do ITI, conferida em 15/12/2026. Para renovar, conferir a
cadeia apresentada em cada ambiente, a situação das ACs no ITI e as assinaturas
antes de atualizar os dois certificados públicos em PEM e seus SHA-256 (DER) nos testes.

- [Raiz ICP-Brasil v10](https://acraiz.icpbrasil.gov.br/credenciadas/RAIZ/ICP-Brasilv10.crt)
- [AC SOLUTI SSL EV G4](https://acraiz.icpbrasil.gov.br/credenciadas/SOLUTI/v10/p/AC-SOLUTI-SSL-EV-G4.crt)

Após publicar a imagem, consultar **somente o status com o A1**, primeiro em homologação
e depois em produção. Uma sondagem sem A1 pode receber um alerta TLS do servidor
que exige autenticação mútua. O retorno 107 indica serviço em operação, sem autorizar NF-e.
Em `tls_server` sem resposta HTTP, `verify_code:19` indica uma cadeia que termina em
certificado autoassinado sem âncora confiável; `verify_code:20` indica emissor não localizado.
Se persistir, conferir a revisão ativa, o domínio, a configuração de ACs e a cadeia
de cada servidor a partir da rede da API. Não desabilitar a validação HTTPS.

## Cobertura e migração

O autorizador é escolhido pelo **estado do emitente** do XML (cUF e prefixo da chave), independentemente do local de desembaraço e do destinatário. Em 10/12/2026, as 81 URLs versionadas de autorização, retorno de recibo e consulta por chave em produção coincidiam com a [relação oficial da SVRS](https://dfe-portal.svrs.rs.gov.br/Nfe/Servicos). A distribuição das UFs segue o [Portal Nacional da NF-e](https://www.nfe.fazenda.gov.br/portal/webServices.aspx?tipoConteudo=OUC%2FYVNWZfo%3D).

| Autorizador | UFs de emissão normal |
|---|---|
| Próprio | AM, BA, GO, MG, MS, MT, PE, RS, **SP** |
| SVRS | AC, AL, AP, CE, DF, ES, PA, PB, PI, RJ, RN, RO, RR, **SC**, SE, TO |
| SVAN | MA |
| Paraná | PR (41) — autorizador próprio; exige grupo ZD, identificador e hash do CSRT. |

A revisão Alembic `634d29af41ce` adiciona a tabela `sefaz_authorizer_services`, com os endereços de homologação e de consulta de status dos 11 autorizadores originais. A revisão `a7d14e03796c` inclui o Paraná como 12º autorizador, totalizando 27 UFs. Preserva as linhas de produção, overrides e inativações existentes. Não há fallback entre produção e homologação. O deploy precisa aplicar a migration antes de usar o novo catálogo. Para conferir o banco efetivo, sem fazer chamada externa:

```sh
flask --app wsgi sefaz catalogo
flask --app wsgi sefaz catalogo --uf SC
flask --app wsgi sefaz catalogo --uf SP
```

## Responsável técnico e CSRT do Paraná

Para AM, MS, PE, PR, SC e TO (ZD01-10 da NT 2018.005), configure o grupo
`infRespTec` com os dados do **fornecedor do software**. A API usa a UF do
emitente e não aceita esse cadastro a partir do rascunho. As demais UFs não
recebem esse grupo. No PR, confira antes:

1. Cadastro da fornecedora e do sistema para emissão de NF-e modelo 55 no Receita/PR.
2. No UPD → Sistema → CSRT, consultar os tokens ativos. Identificador com dois dígitos.
3. O estabelecimento (ou representante) solicita uso em UPD → Autorização de Uso →
   Cadastro de Autorização de Uso. A fornecedora confere e reconhece o estabelecimento
   em UPD → Sistema → Reconhecimento do Usuário. Confirmar o vínculo antes da operação real.
4. [Regras de credenciamento](https://sped.fazenda.pr.gov.br/NFe/Pagina/Regras-de-Credenciamento),
   [CSRT](https://sped.fazenda.pr.gov.br/NFe/Pagina/CSRT) e
   [perguntas e respostas do UPD](https://atendimento.fazenda.pr.gov.br/sacsefa/portal/assuntosReferente/25).

No Secret Manager, criar um segredo de aplicação (ex.: `click-nfe-resp-tec`).
Gravar um objeto JSON com estes campos, todos como strings; nunca colocar a
credencial literal em Git, em comandos do shell ou no frontend:

| Campo | Valor |
| --- | --- |
| cnpj | CNPJ da fornecedora conforme cadastro da Receita/PR |
| contato | nome da pessoa de contato |
| email | e-mail técnico |
| fone | DDD e telefone, somente dígitos |
| id_csrt | identificador ativo, dois dígitos (apenas PR) |
| csrt | segredo do fornecedor, de 16 a 36 caracteres alfanuméricos (apenas PR) |

Para as demais UFs que exigem o grupo, os dois últimos campos podem ser omitidos.
Conceder à conta de execução leitura apenas deste segredo e vincular uma versão
específica como `NFE_RESP_TEC_JSON` na API e no Job isolado de homologação.
Não é necessário alterar o Job de migrações. O token não vai no XML.
O hash é Base64(SHA-1(CSRT + chave)), sobre o digest binário. A cópia de
homologação recalcula o hash com a nova chave antes de assinar. Uma nota antiga
com grupo ausente ou divergente não segue para autorização. Antes de rotacionar
o CSRT, concluir notas assinadas e verificar se há pendências. Não editar XML assinado.

### Encerrar o piloto de uma nota

Na conta autorizada do projeto, conferir a revisão e o catálogo após a migração:
`flask --app wsgi sefaz catalogo` no ambiente da API com acesso ao banco.
A lista a seguir é a **cobertura técnica**, não um registro de homologações.
Retirar UFs não liberadas pela operação. Para usar todas, após as conferências:

```bash
gcloud run services update click-nfe-api \
  --project=click-nfe-project --region=southamerica-east1 \
  --remove-env-vars=NFE_SEFAZ_PILOT_IMPORTER_IDS,NFE_SEFAZ_PILOT_DRAFT_ID \
  --update-env-vars='^@^NFE_SEFAZ_TRANSMISSION_ENABLED=true@NFE_SEFAZ_PRODUCTION_UFS=AC,AL,AM,AP,BA,CE,DF,ES,GO,MA,MG,MS,MT,PA,PB,PE,PI,PR,RJ,RN,RO,RR,RS,SC,SE,SP,TO' \
  --update-secrets=NFE_RESP_TEC_JSON=click-nfe-resp-tec:1
```

Ajustar nome e versão do segredo para os efetivamente provisionados.
O comando cria uma revisão e libera todos os administradores habilitados em
suas organizações, sem enviar notas. Continuam valendo a ação manual, as
rotas ativas e as verificações fiscais. Para pausar novos envios sem bloquear
consultas pendentes, deixar a chave global ligada e remover
`NFE_SEFAZ_PRODUCTION_UFS` do serviço. Não abrir o envio de teste no serviço web.

## Homologar por UF e estabelecimento

1. Usar um estabelecimento emitente da UF correspondente, com IE, credenciamento para NF-e modelo 55 e A1 cadastrado na Click. O desembaraço em SP de uma importadora catarinense continua indo pela SVRS. A configuração fiscal e a numeração da NF-e devem ser conferidas com o emitente.
2. Consultar **status**, sem enviar NF-e, reservar número ou alterar emissão. Os comandos usam UUIDs de organização/cliente e o certificado do cofre. `107` indica serviço em operação; não comprova credenciamento nem autorização de uma nota. Repetir com o emitente de SP. A opção explícita `--ambiente producao` consulta **somente status**, mesmo com a transmissão desligada.

   ```sh
   flask --app wsgi sefaz status --ambiente homologacao --uf SC --org "$ORG_ID" --cliente "$CLIENTE_ID"
   ```

3. Em uma pasta privada e **persistente** do ambiente técnico, preparar uma cópia do XML individual **numerado, não assinado e validado** da etapa 7. Definir série e número livres de teste, distintos da origem. O comando altera a cópia, recalcula chave e DV, assina e valida o XSD. O rascunho original e o contador fiscal não são alterados.
4. Apenas no processo de homologação, usar `NFE_SEFAZ_HOMOLOGATION_ENABLED=true` para o envio. Os destinos vêm da tabela de homologação, com `tpAmb=2`. O comando guarda um marcador antes do POST; manter o XML e o marcador juntos. Em caso de falha de comunicação, consultar a chave; não reenviar de outra pasta ou de outra instância.

   ```sh
   flask --app wsgi sefaz preparar --org "$ORG_ID" --cliente "$CLIENTE_ID" --serie 2 --numero 1 origem.xml homologacao.xml
   flask --app wsgi sefaz enviar --org "$ORG_ID" --cliente "$CLIENTE_ID" homologacao.xml
   flask --app wsgi sefaz consultar --org "$ORG_ID" --cliente "$CLIENTE_ID" homologacao.xml
   ```

5. Registrar por UF e estabelecimento: ambiente, cStat, data/hora, chave e protocolo da nota de teste. Para avançar, exigir autorização do XML de teste e confirmação da mesma chave pela consulta. As demais UFs seguem o mesmo roteiro.

## Produção pela etapa 9

O deploy **não libera novos envios** por padrão. São necessários: chave global ligada, sigla da UF em `NFE_SEFAZ_PRODUCTION_UFS`, rota ativa e, para piloto, cliente em `NFE_SEFAZ_PILOT_IMPORTER_IDS`. A lista de UFs vazia bloqueia novos envios; a lista de clientes vazia **não** limita por cliente. Não há curinga. Exemplo **somente depois da homologação**: começar com `NFE_SEFAZ_PRODUCTION_UFS=SC` e o UUID do cliente piloto; para incorporar SP após seu ensaio, usar `SC,SP`. A flag global é `NFE_SEFAZ_TRANSMISSION_ENABLED`. Conferir a série e a última numeração utilizada nos demais sistemas e escolher uma operação ainda não autorizada. O primeiro envio real exige ação explícita de um administrador na etapa 9.

Para o primeiro envio, restrinja também `NFE_SEFAZ_PILOT_DRAFT_ID` ao UUID de **um** rascunho.
O controle é cumulativo com UF e cliente e vale para a exibição e o POST de transmissão.
Vazio não restringe por rascunho. Para suspender novos envios de uma UF, retire-a da lista e mantenha a chave global ligada para reconciliar tentativas pendentes. O override legado `NFE_SEFAZ_PRODUCTION_ENDPOINTS_JSON` vale somente para as rotas de produção e não libera UFs fora da lista.

### Reassinar uma versão afetada pela canonicalização antiga

Em um processo de manutenção com transmissão desligada, confira o SHA-256 do XML
original **não assinado** em uma fonte independente (por exemplo, o registro do ensaio).
O comando confere o par de XMLs e o evento da assinatura. Não executa chamadas à SEFAZ.

```bash
flask --app wsgi sefaz reparar-assinatura --org "$ORG_ID" --cliente "$CLIENTE_ID" \
  --rascunho "$DRAFT_ID" --chave "$CHAVE" --versao "$VERSAO" --sha256-origem "$SHA256_ORIGEM"
```

Por padrão apenas inspeciona. Somente para divergência do digest anterior ao primeiro envio,
repita com `--aplicar` para gerar o próximo par de versões com os mesmos dados fiscais,
chave e certificado. A emissão e sua identidade original são mantidas. A operação usa
uma transação com bloqueio e registra a execução do Job no evento. Não é um fluxo para
rejeições de produção. Se a operação for interrompida, confira a versão mais recente.
Antes de abrir a etapa 9, valide o novo XML, o credenciamento de produção e a ausência
de emissão em outro sistema. O protocolo de homologação não acompanha a NF-e real.

## Fluxo por filha

- `GET /nfe-drafts/{id}/sefaz`: situação, últimas respostas, orientação e tentativas, sem material do A1.
- `POST /nfe-drafts/{id}/sefaz/transmit`: somente admin e estado `signed`; pode resultar em autorização, rejeição, recibo ou resultado incerto. **Não repetir este POST após erro de comunicação.**
- `POST /nfe-drafts/{id}/sefaz/reconcile`: consulta recibo quando disponível e chave nos demais casos. Uma consulta `217` não autoriza novo envio automático.
- Com o painel aberto por um administrador, um envio pendente dispara consultas de acompanhamento em intervalos crescentes, com limite. Fechar o painel interrompe as consultas; o estado persistido permite retomá-las ao abrir novamente. A consulta manual continua disponível.
- `GET /nfe-drafts/{id}/sefaz/authorized-xml`: `nfeProc` com protocolo, apenas após autorização.
- `GET /nfe-drafts/{id}/sefaz/danfe`: PDF do DANFE por NF-e filha autorizada, com chave e protocolo conferidos com o `nfeProc` persistido. Aceita modelo 55, retrato ou paisagem, produção e emissão normal; responde 400 antes da autorização ou para outro leiaute.

O PDF da etapa de assinatura continua identificado como prévia sem valor fiscal. O DANFE após autorização é renderizado com BrazilFiscalReport 1.1.1 a partir do XML autorizado; as especificações do MOC 7.0, Anexo II, devem ser confrontadas com uma emissão representativa antes do uso operacional. Cancelamento, carta de correção, contingência, inutilização e recuperação de rejeições com uma nova versão fiscal continuam pendentes. O transporte não foi testado contra a SEFAZ real; testes automatizados usam respostas e conexão simuladas. As migrações do catálogo foram testadas em banco local; isso não atesta implantação em produção.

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
