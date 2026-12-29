# Carta de correção da NF-e (110110)

Aplique a migração d635e04971ad antes da nova API (etapa migrate do Cloud Build). A tabela nfe_corrections contém as tentativas e documentos fiscais. Preserve-a nos backups. Para reverter a aplicação após registros reais, mantenha a tabela.

A entrega se destina ao modelo 55 autorizado em produção (SP, PR, MG e RJ/SVRS). Reutiliza o A1 ativo, a verificação TLS, as UFs liberadas e os filtros de piloto da emissão. Nenhum endpoint aceita XML ou endereço de serviço fornecido pelo navegador.

- GET /nfe-drafts/{draft}/sefaz/corrections: nota, próxima sequência, histórico e eventuais bloqueios.
- POST na mesma rota com action=send, access_key, sequence, correction e confirmed=true: somente administrador. Confere autorização na SEFAZ, assina, valida o lote e grava a intenção antes de enviar. A NF-e e a numeração permanecem intactas.
- POST com action=reconcile, access_key e id: consulta a chave sem repetir o envio; exige o mesmo evento assinado e o protocolo de registro.
- GET /nfe-drafts/{draft}/sefaz/corrections/{id}/xml ou /pdf: apenas eventos registrados e vinculados. Arquive o XML processado com a NF-e original. O PDF é uma representação da Click.

Uma nova CC-e substitui a anterior; o texto deve consolidar as correções. Não usar para alterações vedadas pelo MOC. A consulta pode não devolver eventos antigos ou registrados por outro emissor. Confira o histórico externo. Divergência, duplicidade (573), falta de vínculo (136), ausência de resposta ou uma consulta sem o evento não liberam outro envio. Se a consulta continuar inconclusiva, encaminhe chave, sequência e horário ao suporte para conciliação junto à SEFAZ. Não exclua registros nem incremente a sequência manualmente.

## Validação

Execute python -m pytest tests/unit/test_nfe_cce.py tests/unit/test_nfe_sefaz.py tests/unit/test_nfe_xml_signer.py. Os testes usam A1 fictício e transporte simulado. Não use uma nota de produção como teste. A autorização da NF-e não testa o serviço de recepção de eventos.

Referências: MOC 7.0, seções 5.8 e 5.10; catálogo de serviços do Portal Nacional da NF-e (NFeRecepcaoEvento4). XSDs do pacote fiscal em app/resources/cce: espelho [PL_010_V1.30](https://github.com/nfephp-org/sped-nfe/tree/master/schemes/PL_010_V1.30). A declaração de uso é extraída do esquema local.
