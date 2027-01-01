# LCRs para assinatura por link

O job pode operar antes da compra do e-CNPJ. Não cria convites, não altera o serviço HTTP, não usa banco, A1, Secret Manager ou SEFAZ. A implantação do código por si só não cria recursos. O serviço continua com as opções de assinatura e transmissão por link desativadas por padrão.

## Escopo inicial

Cadeia piloto: **Raiz ICP-Brasil v5 → AC Secretaria da Receita Federal do Brasil v4 → Autoridade Certificadora SERPRORFBv5**. É uma cadeia pública de referência, não uma exigência de compra. O nome da AC emissora do A1 do cliente e do futuro transmissor precisa ser verificado antes de habilitar cada fluxo. Outros emissores não serão aceitos pelo perfil gerenciado atual. Não registrar A1 nem senha para configurar LCR.

Fontes do perfil em `app/services/icp_trust.py`: [ITI — raiz e LCR](https://www.gov.br/iti/pt-br/assuntos/repositorio/repositorio-ac-raiz), [SERPRO — cadeia e LCR da AC](https://www.serpro.gov.br/links-fixos-superiores/pss-serpro/acserprorfb) e [repositório da LCR RFB v4](https://repositorio.serpro.gov.br/lcr/acrfbv4.crl). As três impressões SHA-256 são sobre os certificados em DER. As URLs HTTPS e as impressões são fixadas no código. Nunca seguir URLs indicadas em um certificado de cliente. O conjunto não é o pacote de TLS de conexão à SEFAZ.

## Instalar uma vez no Cloud Shell

1. Integrar o PR, aprovar o Cloud Build da API e conferir que a revisão com o módulo ICP recebe 100% do tráfego. O instalador fixa o digest dessa imagem no job, não importa a configuração do serviço.
2. Baixar `ops/click_icp.py` pelo GitHub (Download raw file) e enviar ao Cloud Shell. Conta administradora do projeto click-nfe-project (881716800915), com acesso para criar contas de serviço, delegar uso dessas contas, habilitar Scheduler, configurar o bucket/IAM, Cloud Run Jobs, Scheduler e ler logs. Não gerar chaves de conta.
3. Executar primeiro o plano (somente leitura) e depois instalar. Há cobrança potencial de Scheduler, armazenamento, logs, tráfego e execuções do job.

```bash
python3 click_icp.py plano
python3 click_icp.py instalar
python3 click_icp.py status
# Após status saudável, testar a leitura com a identidade da API:
python3 click_icp.py testar
```

O instalador provisiona em southamerica-east1:

- Bucket exclusivo `gs://click-nfe-icp-881716800915`, acesso uniforme, prevenção de acesso público e versionamento. Versões não correntes entram na política de exclusão após sete dias; a retenção de exclusão reversível do bucket também pode se aplicar.
- Conta click-icp-writer com storage.objectUser nesse bucket. click-nfe-runtime recebe apenas storage.objectViewer nesse bucket. A conta click-icp-scheduler recebe run.invoker apenas no job. Sem novas permissões de projeto para essas contas.
- Job click-icp-lcr, uma tarefa, uma retentativa, limite de 300 s por tentativa, 1 CPU, 1 GiB. O job usa a imagem da API e o comando independente `python -m app.icp_lcr refresh`.
- Depois do primeiro sucesso e da constatação do objeto publicado, [Cloud Scheduler](https://docs.cloud.google.com/run/docs/execute/jobs-on-schedule) click-icp-30min, minutos 00 e 30 UTC, chamada OAuth ao endpoint do job.

A primeira configuração de IAM pode demorar para propagar. Corrigir a causa indicada no Console e repetir instalar. A instalação nunca apaga recursos automaticamente. Se a atualização de um job já agendado falhar, o agendamento anterior não é removido. Para aplicar versões novas do atualizador, repetir instalar após o deploy. Se a agenda estava pausada, conferir o estado e usar retomar quando apropriado.

## Retomar a primeira instalação e testar a leitura

Se a versão anterior parou em `gcloud run jobs describe` e o Cloud Shell informou `Cannot find job [click-icp-lcr]`, substitua a cópia do instalador e repita `instalar`. O job ainda precisa ser criado. Não é necessário criá-lo manualmente, apagar recursos ou ampliar permissões por essa mensagem. Erros de permissão continuam interrompendo a instalação. O ajuste usa o módulo da imagem do PR #88; não depende de nova versão da API.

Depois da primeira execução, verifique `status` e aguarde os logs se necessário. Só então execute `testar`. O comando exige que a revisão ativa mantenha as opções de convites e transmissão ausentes ou desativadas. Ele cria um job temporário com nome aleatório, sem retentativa, com a imagem publicada por digest e a identidade click-nfe-runtime. A conta que executar o comando precisa poder usar essa identidade e criar, executar e remover jobs. Pode haver custo. O único comando no contêiner é `python -m app.icp_lcr status`, com o projeto e o bucket ICP. Ele não copia configurações da API nem monta segredos. O job é removido ao terminar, inclusive em caso de falha de execução.

`LEITURA_ICP_OK` confirma que o leitor obteve e revalidou o conjunto publicado com essa identidade. Não configura o serviço HTTP, não valida um A1 específico e não é uma assinatura. Repetir `status` depois do próximo ciclo de 30 minutos e conferir se a hora avançou; a geração pode ser a mesma se não houve nova LCR.

## Operar

- `python3 click_icp.py status` verifica agenda, geração ativa e evento mais recente do job. Aceitar ICP_VALIDADA com geração correspondente. Os logs podem levar alguns minutos. Não usar apenas a confirmação HTTP do Scheduler: ela registra o disparo, não a conclusão.
- Para interromper/retomar os disparos: `python3 click_icp.py pausar` / `python3 click_icp.py retomar`. Pausar não estende a validade dos dados. Execução imediata: `gcloud run jobs execute click-icp-lcr --project=click-nfe-project --region=southamerica-east1 --wait`.
- No Logs Explorer: `resource.type="cloud_run_job" AND resource.labels.job_name="click-icp-lcr" AND severity>=WARNING`. ICP_VENCIMENTO_PROXIMO indica menos de 90 minutos de validade restante. ICP_INDISPONIVEL produz saída não zero. Monitorar também ausência de sucesso por 75 minutos. O instalador não cria canal de notificação externo.
- Para diagnóstico no contêiner: `python -m app.icp_lcr check` confere as fontes públicas sem GCS; `python -m app.icp_lcr status` valida o conteúdo publicado sem baixar das ACs. Não registrar material do signatário.

## Integridade e falhas

Publicação em um único objeto icp/serpro-rfb-v5/v1.json, com [precondição de geração](https://docs.cloud.google.com/storage/docs/request-preconditions). Somente ACs e LCRs públicas, sem chave privada. Uma resposta parcial, lista expirada, com emissor ou assinatura inválidos, data futura, redução do número da LCR ou alteração de conteúdo com o mesmo número impede a substituição. Se nenhuma lista mudou, não há nova gravação. Uma revogação autêntica de AC intermediária é publicada e torna a cadeia indisponível de propósito. Investigar a cadeia com a AC antes de qualquer troca de perfil.

O leitor revalida o conjunto, independentemente do job. Cada worker conserva o verificador por até 60 s, nunca além de nextUpdate. Sem acesso a um conjunto válido a assinatura é bloqueada. Não restaurar uma LCR mais antiga para contornar revogação ou vencimento. Se houver corrupção no objeto atual, preservar versões para auditoria, inspecionar o histórico e publicar com controle de geração uma versão integral autenticada, sem regressão. Não remover o objeto ativo para forçar uma primeira carga.

## Piloto futuro (fora desta instalação)

No ambiente isolado, definir apenas `NFE_SIGN_LINK_TRUST_BUCKET=click-nfe-icp-881716800915` (sem gs://), GCP_PROJECT_ID e acesso de leitura. Deixar NFE_SIGN_LINK_TRUST_DIR ausente. Para outra AC, obter fontes e impressões oficiais, validar toda a cadeia, acrescentar um perfil com objeto próprio, testes de revogação e seleção explícita por emissor no leitor antes de usar. Planejar a rotação antes do vencimento dos certificados fixados.

Seguir [o roteiro de assinatura](assinatura-por-link.md) em ambiente isolado. Não habilitar convites na produção nem alterar o fluxo legado por causa da instalação. Antes da transmissão, testar o cliente e o transmissor separadamente. Para desligar o leitor gerenciado, manter os dois interruptores desligados e preservar a configuração necessária para conciliar envios anteriores.
