# Planos e créditos · ativação independente da emissão

A nova migração Alembic `be43a721cd89` sucede a da CC-e. Integre e aprove o Cloud Build da API, confira o job de migração e publique o painel depois. O deploy padrão exibe o catálogo, sem vendas, consumo ou bloqueio. O Cloud Build usa --update-env-vars e --update-secrets, preservando as configurações externas descritas abaixo.

## Catálogo do piloto

| Oferta | Preço | Créditos | Validade |
| --- | ---: | ---: | --- |
| Avulsos | R$ 59 / 249 / 399 | 1 / 5 / 10 | 12 meses |
| Equipe | R$ 299/mês | 10 | até o próximo ciclo |
| Escritório | R$ 599/mês | 25 | até o próximo ciclo |

O saldo é da organização. Somente administradores iniciam e cancelam pagamentos ou renovação. O checkout hospedado aceita Pix ou cartão em pagamentos avulsos e cartão para assinaturas mensais. Cancelar a renovação não estorna a compra. Os créditos já pagos mantêm a validade. Não há cobrança automática de excedente nem troca automática de plano. Não altere o significado dos códigos existentes ao criar novas ofertas. Pedidos preservam os valores originais.

## 1. Antes de abrir as vendas

- Use uma conta/serviço de teste para o sandbox e segredos distintos dos de produção. Não alterne a API que já recebe notificações de produção para sandbox. A tabela de saldos distingue os ambientes.
- Obtenha uma chave de API na conta Asaas do ambiente correto. Gere um token aleatório de webhook (32–255 caracteres, diferente da chave da API). Cadastre os dois diretamente no Secret Manager, sem aspas ou quebra de linha. No exemplo de produção os nomes são `click-asaas-api-key` e `click-asaas-webhook-token`. Confira o número de cada versão antes de executar. Não registre as chaves no repositório, em arquivos de build ou no histórico do terminal.
- Após implantar a API, execute no Cloud Shell para vincular os segredos e consultar a URL. Este bloco mantém **compras e cobrança de créditos desligadas**.

```bash
set -e
project=click-nfe-project
region=southamerica-east1
service=click-nfe-api
runtime="click-nfe-runtime@${project}.iam.gserviceaccount.com"
for item in click-asaas-api-key click-asaas-webhook-token; do
  gcloud secrets add-iam-policy-binding "$item" --project="$project" \
    --member="serviceAccount:$runtime" --role=roles/secretmanager.secretAccessor
done
gcloud run services update "$service" --project="$project" --region="$region" \
  --update-secrets=ASAAS_API_KEY=click-asaas-api-key:1,ASAAS_WEBHOOK_TOKEN=click-asaas-webhook-token:1 \
  --update-env-vars=ASAAS_ENVIRONMENT=production,BILLING_RETURN_ORIGIN=https://www.clicknfe.com,BILLING_CHECKOUT_ENABLED=false,BILLING_ENFORCE_CREDITS=false,BILLING_CREDIT_UNIT=duimp,BILLING_CREDIT_COST=1
api_url=$(gcloud run services describe "$service" --region="$region" --project="$project" --format='value(status.url)')
echo "${api_url}/billing/asaas/webhook"
```

## 2. Webhook e teste

Cadastre no painel Asaas a URL HTTPS retornada acima (diretamente na API, sem barra final). Use v3, envio sequencial, JSON, o token do webhook e eventos:

- CHECKOUT_CREATED, CHECKOUT_PAID, CHECKOUT_CANCELED, CHECKOUT_EXPIRED
- SUBSCRIPTION_CREATED, SUBSCRIPTION_DELETED, SUBSCRIPTION_INACTIVATED
- PAYMENT_CREATED, PAYMENT_CONFIRMED, PAYMENT_RECEIVED, PAYMENT_OVERDUE, PAYMENT_DELETED, PAYMENT_RESTORED, PAYMENT_REFUNDED, PAYMENT_PARTIALLY_REFUNDED, PAYMENT_REFUND_IN_PROGRESS, PAYMENT_REFUND_DENIED, PAYMENT_CHARGEBACK_REQUESTED, PAYMENT_CHARGEBACK_DISPUTE, PAYMENT_AWAITING_CHARGEBACK_REVERSAL

O webhook exige asaas-access-token. Só um pagamento conferido na API Asaas (checkout ou assinatura, ID, valor e situação CONFIRMED/RECEIVED) libera saldo. Não há recarga pelo retorno do navegador. A Click deduplica por evento e por cobrança. O botão Conferir pagamento consulta o pedido pendente sem gerar nova compra. Em caso de timeout na criação, examine externalReference com o ID mostrado no painel e os logs de entrega do webhook antes de abrir outro pedido. Em estornos, inclusive parciais, e disputas, o saldo remanescente do pagamento fica suspenso para revisão. Créditos já consumidos não são cobrados de volta automaticamente. Acompanhe erros 503 na fila do Asaas e reconcilie o pagamento antes de reenviar notificações.

No sandbox valide Pix, cartão, primeira mensalidade, renovação, cancelamento, notificação repetida e reembolso. Confira se a organização compradora vê o saldo e se outra organização continua com o próprio saldo.

## 3. Abrir compras, mantendo as emissões livres

Apenas depois de validar o sandbox, a configuração da conta de produção, o recebimento do webhook e os preços. O comando abaixo permite compras reais e assinaturas recorrentes. A validade passa a contar no pagamento mesmo com emissões liberadas.

```bash
gcloud run services update click-nfe-api --project=click-nfe-project --region=southamerica-east1 \
  --update-env-vars=BILLING_CHECKOUT_ENABLED=true,BILLING_ENFORCE_CREDITS=false
```

Para pausar novas vendas, volte somente BILLING_CHECKOUT_ENABLED para false. Isso não cancela assinaturas já assumidas nem interrompe webhooks. Para testar o sandbox, substitua ambiente, serviço, origem, segredos e URL de webhook pelos correspondentes de teste.

## 4. Consumo futuro (desligado)

Não ativar sem decisão comercial posterior. BILLING_ENFORCE_CREDITS fica false para todas as organizações. Não há débito retroativo. BILLING_CREDIT_COST é o inteiro positivo por unidade, inicialmente 1. BILLING_CREDIT_UNIT=duimp agrupa pelo CNPJ do XML e pela declaração normalizada; se não houver declaração, agrupa pelo processo. O modo alternativo invoice agrupa pela chave. Uma mudança de unidade só deve ocorrer entre ciclos, sem transmissões pendentes, após revisar o histórico de cada escopo.

Quando habilitado em produção, o sistema reserva primeiro o saldo mais próximo do vencimento na mesma transação da intenção de transmissão. A primeira autorização confirma o consumo. Rejeições definitivas liberam a reserva. Retorno incerto mantém a reserva até a consulta. Prévias, testes de conexão, CC-e e outras notas filhas da mesma DUIMP não gastam créditos adicionais no modo padrão.

Referências: [checkout](https://docs.asaas.com/reference/criar-novo-checkout), [assinaturas](https://docs.asaas.com/docs/checkout-com-assinatura-recorrente), [webhooks](https://docs.asaas.com/docs/receba-eventos-do-asaas-no-seu-endpoint-de-webhook), [Cloud Run e Secret Manager](https://docs.cloud.google.com/run/docs/configuring/services/secrets).
