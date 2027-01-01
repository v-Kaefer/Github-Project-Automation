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

O workflow valida o número do PR, o repositório de origem e as branches.
Antes de executar código do candidato, verifica se o checkout de
`refs/heads/Q.A` corresponde ao SHA do PR no evento. Se a branch mudou, o
job falha. Revise o commit exato antes de liberar o ambiente `qa`. Restrinja
a escrita em `Q.A` a mantenedores de confiança. Conferir o SHA por si só
não estabelece a confiança no código.

O chamador concede leitura do conteúdo. O job reutilizável obtém a credencial
do [próprio ambiente](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows).

Configure no Environment:

| Tipo | Nome | Valor |
| --- | --- | --- |
| Environment variable | `QA_REPOSITORY` | Repositório descartável dedicado em formato `owner/repository` |
| Environment secret | `QA_PROJECT_SETUP_PAT` | PAT com as permissões de repositório e Project v2 necessárias pela implementação atual |

O workflow mapeia `QA_PROJECT_SETUP_PAT` para `PROJECT_SETUP_PAT` somente dentro do job live. O valor do secret nunca é impresso.

O repositório principal da ferramenta nunca pode ser usado como `QA_REPOSITORY`; workflow e script recusam essa configuração.

Para isolamento mais forte, use uma conta GitHub dedicada de Q.A/bot que seja dona ou tenha acesso apenas ao sandbox e aos Projects temporários. Evite usar um token pessoal amplo de desenvolvedor na automação de Q.A. Se o Environment `qa` exigir reviewers, a credencial live só é liberada depois da aprovação do environment gate.

### Recursos live testados

As cinco etapas cobrem criação e sincronização de labels, milestones e Projects,
metadados de PR, inclusão do PR de implementação no Project, promoção e vínculo
nativo de Development. Elas criam branches, commits, issues e PRs descartáveis,
inclusive um merge de promoção dentro do sandbox. Issues e PRs fechados ficam
no histórico. Os testes removem branches, labels, milestones e Projects
temporários. Confira o `qa-live-gate` e o job separado de limpeza de deployments.
Após um cancelamento, verifique se sobraram recursos no sandbox.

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
