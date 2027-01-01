# Política de Validação Q.A

## Fluxo de promoção

O fluxo de release é linear:

```text
branch de implementação -> develop -> Q.A -> main
```

- branches de implementação são integradas em `develop`;
- somente `develop` pode abrir promoção para `Q.A`;
- somente `Q.A` pode abrir promoção para `main`;
- `main` não deve receber feature ou hotfix diretamente enquanto esta política estiver ativa.

As restrições são aplicadas por:

- `.github/workflows/qa-source-branch.yml`;
- `.github/workflows/main-source-branch.yml`;
- `project_setup.pr_validation.validate_branch`.

## Bloqueio dos eventos de promoção

A [política padrão para repositórios públicos](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target#default-policy-for-pull_request_target)
pode interromper `pull_request_target` antes da criação de qualquer job.
Confira as anotações da execução em Actions, **Settings → Actions → Policies**
e **Policy insights**. A qualidade em `pull_request` pode passar enquanto a
validação de metadados está bloqueada. Veja o [incidente da 0.2.2](../releases/0.2.2.md#gpa-01-verification).

| Workflow em `.github/workflows/` | O que validar |
| --- | --- |
| `qa-source-branch.yml` e `main-source-branch.yml` | Apenas metadados, sem checkout. Aceitar a origem correta do próprio repositório e rejeitar forks ou branches incorretas. |
| `auto-label.yml` | Aplicar labels a PRs com código confiável da base. Preservar o evento independente `issues`. |
| `pr-metadata.yml` | Executar Autofill e validação na base confiável. Somente a promoção validada de `Q.A` para `main` pode chamar QA live. |
| `pr-sync.yml` | Verificar os eventos de ciclo de vida e o caminho via `workflow_run` após validação bem-sucedida dos metadados. Ignorar PRs sem origem confiável. |

1. Mantenha a promoção suspensa. Revise as versões dos workflows ativas na
   branch padrão, as referências de checkout, os atores permitidos, as
   permissões do token e os segredos do ambiente. Confira quem pode escrever
   nas branches de base e em `Q.A`.
2. Com autorização administrativa separada, configure uma [política de eventos por workflow](https://docs.github.com/en/actions/how-tos/administer/control-workflow-execution)
   apenas para os arquivos revisados que precisam desse evento. Preserve os
   demais gatilhos e mantenha a restrição padrão no restante do repositório.
   Se algum fluxo não for confiável, mantenha-o bloqueado até a revisão da arquitetura.
3. Após aprovação, gere um novo evento de PR do próprio repositório e examine
   todas as execuções no SHA. Exija sucesso nos jobs de qualidade, labels e
   metadados. Confira o PR Sync correspondente. Teste os casos de rejeição em
   sandbox autorizada e confirme que os PRs de implementação pulam o QA live.
4. Antes da publicação, confira ambos os gates de origem e as evidências do
   SHA exato indicadas abaixo. Se houver acesso inesperado a código ou
   credenciais, restaure a política anterior e suspenda a promoção.

## Gate Q.A 1: validação determinística

`.github/workflows/qa-validation.yml` roda em PRs e pushes destinados à branch `Q.A`.

Ele valida:

- `make check` completo em Ubuntu / Python 3.11;
- Python 3.11, 3.12, 3.13 e 3.14 em Ubuntu;
- Python 3.11 e 3.14 em Windows;
- Python 3.11 e 3.14 em macOS;
- GNU Make no runner Windows;
- instalação do pacote e `pip check`;
- todos os entrypoints documentados da CLI;
- testes black-box de instalação e dry-run;
- resolução do `.env` pelo Makefile e overrides pela linha de comando;
- `make doctor` em modo somente leitura;
- build de wheel e source distribution;
- instalação do wheel em ambiente virtual limpo.

Esse workflow não exige credenciais de escrita no GitHub. O job final `qa-gate` agrega repository quality, toda a matriz de compatibilidade e o package artifact em um único check estável para branch protection.

## Gate Q.A 2: validação live em sandbox

O `pr-metadata.yml` chama o `qa-live.yml` somente após a validação de um PR
`Q.A -> main` do próprio repositório. Um push em `Q.A` executa a validação
determinística. A validação live não tem disparo manual independente.

Estas verificações dependem da revisão do workflow na base confiável. A
`main` auditada em `d1e61e8` não comparava o SHA do checkout. Até a ativação
da nova revisão, confira o SHA registrado no log com o do evento ou descarte
a execução como evidência.

O workflow proposto valida o número do PR, o repositório de origem e as branches.
Antes de executar código do candidato, verifica se o checkout de
`refs/heads/Q.A` corresponde ao SHA do PR no evento. Se a branch mudou, o
job falha. Revise o commit exato antes de liberar o ambiente `qa`. Restrinja
a escrita em `Q.A` a mantenedores de confiança. Conferir o SHA por si só
não estabelece a confiança no código.

O chamador concede leitura do conteúdo. O chamador repassa apenas
`QA_PROJECT_SETUP_PAT` pelo nome. Guarde o valor exclusivamente em `qa`.
O job reutilizável obtém a credencial
do [próprio ambiente](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows).

Configure no Environment:

| Tipo | Nome | Valor |
| --- | --- | --- |
| Environment variable | `QA_REPOSITORY` | Repositório descartável dedicado em formato `owner/repository` |
| Environment variable | `QA_APPROVED_SHA` | SHA completo da revisão aprovada por um mantenedor antes de acessar o sandbox |
| Environment variable | `QA_AGGREGATE_AUTHORIZED` | Valor exato `true`, após autorização das fixtures dedicadas |
| Environment variables | `QA_AGGREGATE_REPOSITORY_A`, `QA_AGGREGATE_REPOSITORY_B` | Dois repositórios descartáveis distintos, do mesmo owner, nenhum sendo o GPA |
| Environment variables | `QA_AGGREGATE_ISSUE_A`, `QA_AGGREGATE_ISSUE_B` | Números de issues sintéticas abertas e marcadas com `gpa:qa-fixture` |
| Environment secret | `QA_PROJECT_SETUP_PAT` | Token dedicado ao sandbox: leitura dos repositórios de fixture; escrita em Projects de QA e escrita de Issues/labels/milestones, Contents/branches/commits e Pull requests (incluindo merge no sandbox) no `QA_REPOSITORY` |

O workflow mapeia `QA_PROJECT_SETUP_PAT` para `PROJECT_SETUP_PAT` somente dentro do job live. O valor do secret nunca é impresso.

O repositório principal da ferramenta nunca pode ser usado como `QA_REPOSITORY`; workflow e script recusam essa configuração.

Para isolamento mais forte, use uma conta GitHub dedicada de Q.A/bot que seja dona ou tenha acesso apenas ao sandbox e aos Projects temporários. Evite usar um token pessoal amplo de desenvolvedor na automação de Q.A. Se o Environment `qa` exigir reviewers, a credencial live só é liberada depois da aprovação do environment gate.

### Recursos live testados

As cinco etapas iniciais cobrem criação e sincronização de labels, milestones
e Projects, metadados de PR, inclusão do PR de implementação no Project,
promoção e vínculo nativo de Development. Elas criam branches, commits,
issues e PRs descartáveis, inclusive um merge de promoção dentro do sandbox.
Issues e PRs fechados ficam no histórico. Os testes removem branches, labels,
milestones e Projects temporários. O sandbox original também remove recursos
antigos por prefixo, inclusive Projects do owner com título 'QA validation ...';
reserve esses prefixos em um owner dedicado à QA.

A sexta etapa obrigatória valida a projeção aggregate de dois repositórios
dedicados: dry-run, aplicação inicial, no-op, preservação de campo manual,
atualização direcionada, conflito de arquivamento e limpeza. Essa etapa
remove apenas os Projects que ela cria e não altera as issues de fixture.
Confira o [handoff da candidata](../releases/0.3.0rc1.md#condições-externas-de-qa-ainda-pendentes).
Confira o `qa-live-gate` e o job separado de limpeza de deployments. Após
cancelamento, verifique se sobraram recursos no sandbox.

## Teste manual de geração de issues

A geração de issues ainda não é idempotente e issues do GitHub normalmente não podem ser excluídas. Por isso ela não participa do gate automático.

`.github/workflows/qa-issue-generation.yml` é somente manual e exige a confirmação exata:

```text
RUN_NON_IDEMPOTENT_TEST
```

O workflow cria uma story e uma task com nomes únicos no sandbox, verifica a referência ao parent, fecha ambas como `not_planned` e restaura quaisquer labels alteradas ou criadas temporariamente.

As duas issues fechadas permanecem no histórico do sandbox por decisão consciente.

## Checks recomendados como obrigatórios

Para PRs destinados a `Q.A`, exigir:

- `validate-qa-source`;
- `qa-gate`.

Isso mantém a branch protection estável mesmo quando a matriz de compatibilidade mudar.

Depois que o Environment `qa` estiver configurado e estabilizado, exigir `qa-live-gate` como evidência antes da promoção de `Q.A` para `main`.

Para PRs destinados a `main`, exigir:

- `validate-main-source`;
- checks normais do repositório e metadados de PR;
- evidência de que exatamente o commit promovido em Q.A passou por `qa-gate` e `qa-live-gate`.

## Política de falha

Falha em Q.A bloqueia promoção. A correção volta para branch de implementação ou `develop`; não faça patch direto em `Q.A` salvo mudança explícita da política.
