# apyb-bot

## Automações

### Notificando novas mensagens no APyB/Comunidade por e-mail

A APyB se comunica com seus associados por meio de dois canais principais: o repositório [APyB/Comunidade](https://github.com/apyb/comunidade) e uma lista de e-mails gerenciada pelo Google Groups.

Para manter a lista de e-mails atualizada com as mensagens enviadas no repositório, é possível utilizar o comando `github:new-discussion-notification`.

Veja um exemplo de uso:
```bash
export GITHUB_TOKEN="*****"  # Token da API do Github
export EMAIL_NO_REPLY_PASSWORD="*****"  # Senha do e-mail usado para notificação
$ apyb-bot github:new-discussion-notification --id 43 --send-to lista-de-email@apyb
```

No exemplo acima, o comando utiliza a API do Github para buscar os detalhes da mensagem [#43](https://github.com/apyb/comunidade/discussions/43) no repositório APyB/Comunidade e envia um e-mail para o Google Groups da associação. Para que o comando funcione corretamente, é necessário fornecer o token da API do Github e a senha do e-mail utilizado para a notificação.

### Declarações de associação

Pessoas associadas pedem a declaração no site (apyb.python.org.br/associados/declaracao/) informando o e-mail da assinatura. O serviço confere a Stripe, gera o PDF com QR code, assina e envia por e-mail. Quem recebe o documento confere a autenticidade em apyb.python.org.br/declaracoes/verificar/, pelo QR code ou pela chave de verificação impressa no documento, e só por eles. A verificação exige o captcha (Cloudflare Turnstile): o QR code abre a página, que na maioria dos casos completa o captcha sozinha e mostra o resultado. A declaração não tem número de documento: a diretoria a encontra pelo e-mail da pessoa (veja "Operação pela diretoria"). Não existe lista pública de associados: sem a chave (o token do QR), nenhum documento é acessível. Quem protege contra um arquivo editado é a assinatura digital do PDF (PAdES/ICP-Brasil).

#### Como funciona

- **Pedido** (`POST /declaracoes`): e-mail + captcha (Cloudflare Turnstile). A resposta é sempre a mesma, seja a pessoa associada ou não; o trabalho segue em segundo plano (a Lambda invoca a si mesma).
- **Limites de pedidos**, por dia no fuso de São Paulo (os contadores expiram sozinhos). Valem só para os pedidos; a verificação passa apenas pelo limite da API.
  - **Por rede** (`LIMITE_POR_IP_DIA`, padrão 20): conta todo pedido com captcha válido vindo do mesmo endereço IPv4 (ou do mesmo /64 no IPv6), seja qual for o e-mail. Pedido com captcha inválido não conta. Acima do limite, a resposta é um `429` genérico (`{"erro": "limite"}`).
  - **Por e-mail** (`LIMITE_POR_EMAIL_DIA`, padrão 1): conta cada pedido de um e-mail bem formado que passou pelo limite da rede, e é conferido no processamento, em segundo plano. O limite é silencioso: acima dele, nada é feito, e a resposta já foi o mesmo `202` de sempre. Ele não é conferido no próprio pedido porque um pedido repetido terminaria mais rápido que um novo, e o tempo de resposta revelaria que alguém pediu por aquele e-mail no dia.
  - **Falha do serviço devolve a cota**: se o processamento termina sem gravar nenhuma declaração por um problema do nosso lado (Stripe ou SMTP fora do ar, certificado vencido, dados incompletos na Stripe, nome que o PDF não consegue desenhar ou longo demais, endereço ou situação cadastral da instituição), os usos daquele pedido (na rede e no e-mail) voltam, e a pessoa pode pedir de novo no mesmo dia. Se nem o despacho para o processamento der certo, o uso da rede volta na hora.
  - **Sem associação ativa, volta só o uso do e-mail**: quem acabou de assinar pode pedir de novo quando a busca da Stripe passar a enxergá-lo (ela costuma levar menos de um minuto). O uso da rede continua contando, e é ele que segura abusos.
  - **Nada volta quando a declaração foi gravada** e um passo seguinte falhou (o envio do e-mail, por exemplo): outro pedido emitiria uma segunda declaração, e a diretoria reenvia com `declaracoes:reenviar` (o aviso traz o comando).
  - **0 desliga o limite**: o contador nem é gravado.
  - **Em produção**, os valores vêm dos parâmetros `LimitePorEmailDia` e `LimitePorIpDia` do `template.yaml` (padrões 1 e 20). Para mudar, edite-os no `samconfig.toml` e rode `sam build` e `sam deploy`.
  - **Limite da API**: além disso, o API Gateway aceita no máximo 10 requisições por segundo em cada rota, com picos de 20, somando todo mundo (`ThrottlingRateLimit` e `ThrottlingBurstLimit` no `template.yaml`). Acima disso, ele mesmo responde um `429` genérico, sem chegar à função.
- **Associação ativa**: assinatura `active` na Stripe. A validade da declaração é o fim do período pago.
- **Data de entrada**: a mais antiga entre a primeira fatura paga na Stripe, a base legada mínima e um ajuste manual da diretoria.
- **Assinatura**: `SIGNING_MODE=ecnpj` assina na hora com o e-CNPJ A1 da APyB (recomendado); `SIGNING_MODE=manual` manda o PDF à diretoria, que assina no gov.br e publica com `declaracoes:publicar`. O serviço não assina com o certificado vencido (a emissão falha e a diretoria é avisada). O certificado é conferido a cada emissão e todo dia, junto com a retenção: nos 30 dias antes do vencimento, o log registra `alerta: certificado e-CNPJ vence em N dias` e, vencido (ou se o segredo não puder ser lido), uma linha `falha ao ...`; as duas disparam o alarme.
- **Verificação** (`GET /declaracoes/{token}?captcha=<token do Turnstile>`): exige o captcha, validado antes de qualquer consulta (ausente ou inválido: `400 captcha_invalido`); depois, token inválido ou desconhecido dá `404`. Só pela chave (o token do QR); não há verificação por hash nem por arquivo. Mostra o que o documento declarava e a situação dele (emitida, vencida ou revogada). Nunca mostra se a pessoa continua associada hoje. A resposta traz também `pdf_url`, um link de download do PDF (S3, válido por `URL_PDF_SEGUNDOS`, padrão 300) presente só quando o PDF está disponível: não há rota separada para o PDF, porque o token do Turnstile vale uma única vez.
- **Retenção**: todo dia, as declarações vencidas há mais de `RETENCAO_ANOS` (padrão 5) perdem o PDF, o original sem assinatura (caminho manual), o nome, o e-mail e o motivo de uma revogação; o hash (guardado só para auditoria) e as datas ficam, para que uma verificação antiga continue explicável. Sem o e-mail, a declaração retida sai do índice `por_email` e não aparece mais nos comandos da diretoria. **Exceção**: os ajustes de data de entrada (registros `ajuste#…` na tabela) e as evidências deles (`evidencias/` no bucket) não passam pela retenção, porque toda declaração futura da pessoa precisa da data corrigida. Eles ficam enquanto a pessoa for associada, e a diretoria os apaga a pedido, com `declaracoes:remover-ajuste`. O que é apagado ainda fica um pouco mais nas cópias: até 35 dias na recuperação pontual (PITR) do DynamoDB e 30 dias nas versões antigas do S3.
- **Endereço da instituição**: toda segunda-feira o serviço confere o endereço no cadastro do CNPJ (BrasilAPI e, se falhar, CNPJ.ws; grafia pelo ViaCEP). Se mudou, a diretoria recebe um e-mail e as declarações continuam com o endereço aprovado até `apyb-bot instituicao:aprovar-endereco` (ou aplicam na hora, com `ENDERECO_AUTO_APLICAR=true`). Um endereço definido à mão nunca é trocado sozinho. Com o CNPJ fora da situação ATIVA, a emissão fica suspensa e a diretoria é avisada. Três falhas seguidas das fontes geram um aviso.
- **Falhas e alarmes**: o processamento em segundo plano nunca é repetido, porque uma repetição emitiria outra declaração. Uma falha vira um aviso por e-mail à diretoria e uma linha `falha ao ...` no log. Se a declaração já tinha sido gravada, o aviso diz isso, com a data de emissão e o comando para reenviá-la (`declaracoes:reenviar --email ... --emitida-em ...`). As linhas `falha ao ...` e `alerta: ...` disparam um alarme por e-mail (SNS), que não depende do SMTP. Um parâmetro SSM que falta não derruba o serviço: os eventos agendados continuam, sem o segredo do Turnstile os pedidos e as verificações são recusados, e sem a chave da Stripe ou a senha do SMTP o processamento falha e dispara o alarme.

Infraestrutura (AWS, `template.yaml`): uma Lambda Python 3.12 atrás de uma API HTTP, uma tabela DynamoDB, um bucket S3 privado (só aceita HTTPS), parâmetros no SSM e, no modo `ecnpj`, um segredo no Secrets Manager. No volume esperado, o custo fica no nível gratuito ou em centavos; no modo `ecnpj`, o segredo do Secrets Manager custa cerca de US$ 0,40 por mês.

#### Configuração (uma vez)

Crie os segredos **antes do primeiro deploy**: os três parâmetros SSM e, no modo `ecnpj`, o segredo do e-CNPJ. Segredo não vai em arquivo do repositório nem na linha de comando (ficaria no histórico do shell): os comandos abaixo pedem cada valor sem mostrá-lo, gravam num arquivo com modo 0600, passam o arquivo com `file://` e o apagam no fim. A chave da Stripe é uma chave restrita, só com leitura de Customers, Subscriptions e Invoices; a senha do SMTP é uma senha de app do noreply@.

```bash
( umask 077
  for nome in stripe-key turnstile-secret email-no-reply-password; do
    printf '%s: ' "$nome"; read -rs valor; echo; printf %s "$valor" > "$nome.txt"
  done )
aws ssm put-parameter --type SecureString --name /apyb/declaracoes/stripe-key --value file://stripe-key.txt
aws ssm put-parameter --type SecureString --name /apyb/declaracoes/turnstile-secret --value file://turnstile-secret.txt
aws ssm put-parameter --type SecureString --name /apyb/declaracoes/email-no-reply-password --value file://email-no-reply-password.txt
rm stripe-key.txt turnstile-secret.txt email-no-reply-password.txt
```

Só no modo `ecnpj` (certificado A1, arquivo `.pfx` ou `.p12`; a senha vai para o Python pela entrada padrão, nunca como argumento):

```bash
( umask 077
  printf 'Senha do certificado: '; read -rs senha; echo
  printf %s "$senha" | python3 -c 'import base64, json, sys
print(json.dumps({"pkcs12_b64": base64.b64encode(open(sys.argv[1], "rb").read()).decode(), "senha": sys.stdin.read()}))' certificado.pfx > ecnpj.json )
aws secretsmanager create-secret --name apyb/declaracoes/ecnpj --secret-string file://ecnpj.json
rm ecnpj.json
```

Deploy, com a configuração de produção de `samconfig.example.toml`:

```bash
cp samconfig.example.toml samconfig.toml
sam build
sam deploy
```

Antes do `sam deploy`, edite o `samconfig.toml`, que fica fora do git: `PresidenteNome`, o preço do plano Estudante em `CategoriasPorPreco` e, quando o segredo do e-CNPJ existir, `SigningMode="ecnpj"`. Os limites de pedidos por dia (`LimitePorEmailDia` e `LimitePorIpDia`) também ficam lá. Para trocar a presidência, edite `PresidenteNome` no `samconfig.toml` e rode `sam build` e `sam deploy` de novo.

A saída `ApiUrl` vai para `DECLARACOES_API_URL` no `source/conf.py` do wiki, e `NomeDoBucket` é o bucket usado nos comandos abaixo. Depois do primeiro deploy, a AWS manda um e-mail para `EmailAlertas` pedindo a confirmação da inscrição nos alarmes: confirme, para receber os avisos de falha mesmo quando o SMTP estiver fora do ar. Os logs da função ficam 90 dias.

Endereço da instituição (impresso no rodapé): a primeira sincronização (na primeira emissão, ou com `apyb-bot instituicao:sincronizar --aplicar`) grava o endereço do cadastro do CNPJ. Para conferir:

```bash
apyb-bot instituicao:mostrar
```

**Rotação de segredos.** A função lê cada segredo no primeiro uso e o guarda enquanto o contêiner viver. Depois de trocar um valor (`aws ssm put-parameter --overwrite ... --value file://...`, ou `aws secretsmanager put-secret-value --secret-id apyb/declaracoes/ecnpj --secret-string file://ecnpj.json` para o e-CNPJ, com os arquivos criados como acima), faça os contêineres já ativos recarregarem:

```bash
aws lambda update-function-configuration --function-name <função> --description "rotação $(date +%F)"
```

`<função>` é `apyb-declaracoes-funcao` com o `stack_name` do exemplo. Um `sam deploy` sem mudanças não recarrega nada.

**Variáveis opcionais.** Têm padrão e normalmente não são definidas. Na função, acrescente-as em `Environment.Variables` no `template.yaml`; nos comandos da diretoria, uma variável de ambiente local vale mais que a configuração da função.

| Variável | Padrão | Para quê |
|---|---|---|
| `LIMITE_POR_EMAIL_DIA` | `1` | Pedidos por e-mail por dia; `0` = sem limite (na função, vem do parâmetro `LimitePorEmailDia`). |
| `LIMITE_POR_IP_DIA` | `20` | Pedidos por rede por dia (no IPv6, por /64); `0` = sem limite (na função, vem do parâmetro `LimitePorIpDia`). |
| `DIRETORIA_EMAIL` | `diretoria@python.org.br` | Recebe os avisos e os PDFs para assinar. |
| `VERIFICAR_URL` | `https://apyb.python.org.br/declaracoes/verificar/` | Página de verificação, impressa no PDF e no QR code. |
| `URL_PDF_SEGUNDOS` | `300` | Validade da URL temporária de download do PDF. |
| `RETENCAO_ANOS` | `5` | Anos depois da validade até a retenção (na função, vem do parâmetro `RetencaoAnos`). |
| `DECLARACOES_FUNCAO` | `apyb-declaracoes-funcao` | Só nos comandos: a função de onde eles leem a configuração e pela qual emitem no modo `ecnpj`. |

#### Instalação

Os comandos `declaracoes:*`, `instituicao:*` e `legado:*` ficam num extra opcional. Na máquina da diretoria:

```bash
pip install "apyb-bot[declaracoes] @ git+https://github.com/apyb/apyb-bot.git"
# ou, num clone do repositório
poetry install --extras declaracoes
```

Para `legado:exportar` use os dois extras: `pip install "apyb-bot[declaracoes,legado] @ git+https://github.com/apyb/apyb-bot.git"` ou `poetry install --extras "declaracoes legado"`.

A instalação simples (`pip install git+https://github.com/apyb/apyb-bot.git`, a que o `apyb/comunidade` usa para a notificação por e-mail) continua como antes: só traz as dependências do `github:new-discussion-notification`, e o `apyb-bot` não lista os comandos de declarações.

#### Operação pela diretoria

Os comandos usam as credenciais AWS de quem roda (com a região configurada) e leem a configuração da função implantada (`DECLARACOES_FUNCAO`); variáveis de ambiente locais têm precedência. No modo `ecnpj`, `declaracoes:emitir` não emite na máquina de quem roda: invoca a função na AWS (síncrono, sem nova tentativa), que emite e assina lá, e assim a chave privada do e-CNPJ nunca chega a um notebook. A política IAM de quem opera precisa de leitura e escrita na tabela (incluindo `dynamodb:Query` no índice `por_email`) e no bucket (incluindo `s3:ListBucket` e `s3:DeleteObject`), leitura dos parâmetros SSM, `lambda:GetFunctionConfiguration` e, no modo `ecnpj`, `lambda:InvokeFunction` na função; não precisa ler o segredo do e-CNPJ. Quem fez cada alteração fica registrado (o ARN da AWS, junto do `--autor` quando informado).

**Como apontar uma declaração.** Declarações não têm número: `publicar`, `revogar` e `reenviar` recebem o e-mail da pessoa (`--email`) e agem sobre a única declaração dela que serve à operação. Para `publicar`, é a que aguarda assinatura; para `revogar`, qualquer uma ainda não revogada; para `reenviar`, uma emitida que não passou pela retenção. Se houver mais de uma, o comando não faz nada: lista as candidatas ("emitida em dd/mm/aaaa hh:mm (status)") e pede `--emitida-em`, com a data (`AAAA-MM-DD`) ou, se forem do mesmo dia, com a data e a hora (`AAAA-MM-DDTHH:MM`), sempre na hora de Brasília. `declaracoes:buscar` mostra a emissão de cada declaração nesse formato. A chave de verificação (o token) nunca aparece na saída dos comandos, nos avisos ou nos logs, e os logs identificam a pessoa só por um prefixo do hash do e-mail.

| Comando | Para quê |
|---|---|
| `apyb-bot legado:exportar --dsn postgresql://localhost/associadosdb` (ou `LEGADO_DSN`) | Extrai a base legada mínima do dump restaurado (veja "Backup site associados" no wiki) e grava direto na tabela do serviço, sem passar por arquivo nem bucket. Mostra a tabela e quantas pessoas serão gravadas e pede confirmação (`--sim` pula a pergunta). Exige os extras: `poetry install --extras "declaracoes legado"`. O e-mail não é gravado, só o hash dele (chave `legado#<hash>`), mais nome, categoria e datas. Rodar de novo sobrescreve e nunca apaga: quem sumiu de um dump mais novo continua na tabela. Para tirar uma pessoa, use `legado:remover`. Se o banco não responder, mostra o traceback e o destino (host, porta e banco, nunca a senha). |
| `apyb-bot legado:remover --email pessoa@exemplo.org --motivo "..." [--autor ...]` | Apaga o registro de uma pessoa na base legada mínima (`legado#<hash>`). Mostra se há registro, com nome, categoria e datas, e pede confirmação (`--sim` pula a pergunta). A diretoria recebe um aviso por e-mail com o autor, o motivo e só o prefixo do hash do e-mail. Se a pessoa ainda estiver no dump, o próximo `legado:exportar` a grava de novo. |
| `apyb-bot declaracoes:emitir --email pessoa@exemplo.org` | Emite sem passar pelo site e mostra o status e a data e hora de emissão. No modo `ecnpj`, quem emite é a função na AWS. |
| `apyb-bot declaracoes:publicar --email pessoa@exemplo.org assinado.pdf [--emitida-em 2026-12-04]` | Caminho manual: publica o PDF assinado no gov.br e o envia. Confere que é o mesmo documento e que a assinatura está íntegra. O e-mail com o PDF para assinar ("Declaração de <nome> aguardando assinatura") traz o comando pronto. |
| `apyb-bot declaracoes:publicar --email pessoa@exemplo.org assinado.pdf --forcar --motivo "..."` | Saída de emergência, para quando as conferências recusarem um arquivo legítimo do gov.br (elas nunca foram testadas com um arquivo real). Confira o PDF à mão antes. Pula as duas conferências, mas o arquivo ainda precisa ser um PDF com assinatura; a diretoria recebe um aviso com o autor e o motivo. |
| `apyb-bot declaracoes:buscar --email pessoa@exemplo.org` | Uma linha por declaração do e-mail (data e hora de emissão, status e validade) e o ajuste de data da pessoa, se houver. Serve para rastrear um envio que falhou e para achar o valor de `--emitida-em`. |
| `apyb-bot declaracoes:pendentes` | Declarações aguardando assinatura (caminho manual), com e-mail, nome e data e hora de emissão. |
| `apyb-bot declaracoes:ajustar-data --email pessoa@exemplo.org --desde 2019-04-03 --evidencia email.eml --motivo "..."` | Registra uma data de entrada mais antiga, com evidência guardada no bucket. |
| `apyb-bot declaracoes:remover-ajuste --email pessoa@exemplo.org --motivo "..."` | Apaga, a pedido, o ajuste de data e todas as evidências dele (veja "Retenção"). Pergunta antes (`--sim` pula) e avisa a diretoria. |
| `apyb-bot declaracoes:revogar --email pessoa@exemplo.org --motivo "..." [--emitida-em 2026-12-04T10:30]` | Revoga, depois de mostrar o nome, o status, a emissão e a validade e pedir confirmação (`--sim` pula a confirmação); a verificação passa a mostrar "revogada". Quem revogou fica gravado na declaração. |
| `apyb-bot declaracoes:reenviar --email pessoa@exemplo.org [--emitida-em 2026-12-04]` | Reenvia o PDF emitido ao e-mail da pessoa (por exemplo, quando o envio falhou). |
| `apyb-bot instituicao:mostrar` | Endereço em uso, complemento e histórico. |
| `apyb-bot instituicao:sincronizar [--aplicar]` | Consulta o cadastro do CNPJ agora e mostra o que mudaria, sem gravar, avisar nem aplicar (mesmo com `ENDERECO_AUTO_APLICAR=true`); `--aplicar` aplica o endereço do cadastro. |
| `apyb-bot instituicao:aprovar-endereco` | Aplica o endereço novo pendente. |
| `apyb-bot instituicao:atualizar-endereco ... [--forcar]` / `instituicao:complemento "..."` | Corrige o endereço ou o complemento à mão. O CEP é conferido no ViaCEP; `--forcar` grava mesmo que não confira. |

#### A data de entrada no sistema legado

A consulta documentada no wiki ("Backup site associados") usa a transação mais antiga de **qualquer** status (`payment_transaction.date`). O próprio sistema legado (`Member.get_first_payment`) usava o pagamento mais antigo cuja **última** transação foi paga (status 3 ou 4), pela data do pagamento (`payment_payment.date`). A base mínima guarda as duas; `LEGACY_FIRST_PAYMENT` escolhe qual vale: `confirmed` (padrão) segue o sistema legado (`Member.get_first_payment`); `any` reproduz a consulta documentada no wiki, na página "Backup site associados".

#### Desenvolvimento

```bash
poetry install --all-extras
poetry run pytest
poetry run ruff check .
poetry run cfn-lint template.yaml --non-zero-exit-code error
```

Os testes não usam serviços reais: Stripe e AWS são simulados, e o certificado de assinatura é gerado no próprio teste. O CI também importa a Lambda num ambiente só com `requirements-lambda.txt` e boto3, para pegar uma dependência que falte no pacote da função.
