# Conferência de uma NF-e de importação

**Etapa 7, por NF-e filha.** Em **Definir série e número desta nota**, confira os dados com o ERP e use **Reservar número**. A API reserva exatamente o número informado. Se a próxima numeração disponível na Click for 9, o campo sugere 9, mesmo se a sequência antiga estiver cadastrada como série 001 e o rascunho usar 1. Se o número for inferior ao disponível ou estiver fora do intervalo, a API recusa a reserva. A Click não conhece as autorizações efetuadas em outros emissores.

Repetir a mesma reserva na mesma nota não consome outro número. Mudar série ou número depois da reserva é bloqueado. Um operador pode reservar o próximo número de uma série ativa; iniciar série ou avançar além do próximo exige administrador. A transação só atualiza o rascunho e o contador: a geração do XML numerado/XSD segue em uma ação separada. O download de um rascunho sem número continua disponível antes da reserva.

**ICMS CST 90.** Na regra tributária do cliente, a alíquota destacada é a gravada em `pICMS`. O campo opcional de composição da base “por dentro” usa um percentual distinto somente no denominador do cálculo. Vazio preserva o comportamento anterior. Esta opção não representa `pRedBC` nem `pDif`. Sua aplicação exige orientação fiscal específica para o estabelecimento e a operação. Não existe atualização retroativa de rascunhos ou XMLs.

Na validação, confira os componentes e o rateio de `vOutro` antes de comparar `vBC` e `vICMS` de cada item. Na edição manual, o campo “Base final” recebe o valor que irá para `vBC`. Verifique o XML de trabalho antes de reservar numeração para emissão.

**Separação de ambientes.** Alterar a regra ou reservar uma numeração não assina ou transmite uma NF-e. A homologação da transmissão deve ser feita para a UF do emitente.
