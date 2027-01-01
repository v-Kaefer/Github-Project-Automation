[![Repository quality](https://github.com/v-Kaefer/Github-Project-Automation/actions/workflows/repo-quality.yml/badge.svg?branch=develop)](https://github.com/v-Kaefer/Github-Project-Automation/actions/workflows/repo-quality.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-green.svg)](LICENSE)
[![Status: beta](https://img.shields.io/badge/status-beta-orange.svg)](https://github.com/v-Kaefer/Github-Project-Automation)
[![Agent Ready](https://img.shields.io/badge/Agent-Ready-6f42c1.svg)](AI_SETUP_GUIDE.md)

# GitHub Project Setup

[English](README.md) · [Setup assistido por IA](AI_SETUP_GUIDE.md) · [Início rápido](#2-início-rápido) · [Documentação](#6-documentação)

O `project_setup` é uma ferramenta autocontida para instalar e operar automações reutilizáveis em repositórios GitHub. Ela combina Makefile, CLI Python, workflows do GitHub Actions, manifests e scripts de validação para que repositórios possam ser configurados manualmente, por automação ou com auxílio de IA sem esconder o que será alterado.

O foco é configurar com segurança labels, milestones, issues, sub-issues, guardrails de pull request, **PR Sync**, descoberta de repositório e GitHub Projects v2. Comandos remotos mutáveis usam dry-run por padrão e exigem modo live explícito antes de escrever no GitHub.

Se uma IA for realizar ou conduzir o setup, forneça a ela o arquivo [`AI_SETUP_GUIDE.md`](AI_SETUP_GUIDE.md). Esse guia orienta o agente a inspecionar padrões existentes antes de perguntar, parar em checkpoints manuais/de credenciais/live, verificar novamente alterações feitas pelo usuário e evitar criação duplicada de recursos.

### Perfis do manifesto

Use `python -m project_setup config validate` para validar a configuração local.
O perfil padrão `core` aceita manifestos antigos. O perfil opcional `aggregate`
declara a autoridade de cada origem e suspende a escrita de status pelo PR Sync.
Veja o [guia de migração e consulta de autoridade](docs/repo/manifest.pt-BR.md).

Consulte o [handoff da candidata de piloto](docs/releases/0.3.0rc1.md) para comandos, resultados e rollback.

## 1. Visão geral

O GitHub Project Setup foi pensado para ser incorporado ao repositório-alvo e operado a partir dele. O pacote instalado continua legível e editável, sem depender de um serviço remoto opaco.

Usos típicos:

- instalar workflows reutilizáveis e templates de issue/PR;
- sincronizar labels e milestones a partir de manifests JSON versionados;
- gerar stories e tasks estruturadas;
- opcionalmente vincular tasks como sub-issues;
- criar e sincronizar GitHub Projects v2 pertencentes a uma conta pessoal ou GitHub Organization;
- validar metadados de pull request e convenções do repositório;
- sincronizar PRs de implementação com suas tasks vinculadas e, opcionalmente, com o ciclo de vida no Project v2 através da PR Sync;
- inspecionar um projeto e recomendar um fluxo de setup antes de aplicar alterações;
- disponibilizar as mesmas operações para pessoas, scripts e agentes de IA através de comandos previsíveis em Make/CLI.

A segurança faz parte da interface: arquivos existentes no alvo são preservados por padrão, mutações de API não são repetidas automaticamente após falhas de transporte, credenciais não são exibidas e qualquer execução real precisa ser solicitada explicitamente.

## 2. Início rápido

### Requisitos

- Python 3.11+;
- Git;
- GNU Make para usar a interface do Makefile;
- permissão de acesso ao repositório-alvo;
- `PROJECT_SETUP_PAT` somente quando forem necessárias operações reais em GitHub Projects v2.

O Makefile detecta Windows através de `OS=Windows_NT`: usa `python` por padrão no Windows e `python3` em ambientes POSIX. O executável pode ser sobrescrito, por exemplo:

```powershell
make PYTHON=py check
```

### Preparar o ambiente

PowerShell:

```powershell
Copy-Item .env.example .env
```

Linux, macOS, Git Bash ou WSL:

```bash
cp .env.example .env
```

Configure o alvo uma vez:

```dotenv
PROJECT_SETUP_TARGET=../meu-projeto
GITHUB_REPOSITORY=owner/meu-projeto
PROJECT_SETUP_OWNER_TYPE=user
PROJECT_SETUP_CONFIG=project_setup.json
PROJECT_SETUP_PROJECT_NUMBER=
```

`PROJECT_SETUP_TARGET` é o caminho local no sistema de arquivos. `GITHUB_REPOSITORY` é o identificador `owner/repository` no GitHub. `PROJECT_SETUP_OWNER_TYPE` seleciona quem é o proprietário do GitHub Projects v2: use `user` para uma conta pessoal ou `organization` para uma empresa/equipe representada por GitHub Organization. Ele pode ficar vazio para autodetecção durante operações autenticadas. Quando um Project v2 já existir, `PROJECT_SETUP_PROJECT_NUMBER` pode guardar o número utilizado por `make project-sync` e também é o valor que a PR Sync espera como variável de repositório do Actions quando a sincronização de Project estiver habilitada.

Se a ferramenta já estiver incorporada no próprio repositório-alvo e for executada de dentro dele, use:

```dotenv
PROJECT_SETUP_TARGET=.
```

O Makefile resolve esses valores usando o mesmo parser de `.env` da CLI Python. Assim, normalmente você configura o alvo uma vez em vez de repetir `TARGET=` e `REPO=` em todos os comandos.

### Validar antes do setup

```bash
make doctor
make check
```

`make doctor` é somente leitura e informa ambiente local, `.env`, origem do token, estado do `gh auth` e arquivos de configuração referenciados. `make check` valida a estrutura do repositório, compila o código Python e executa os testes sem escrever no GitHub.

### Inspecionar e instalar

Com o `.env` configurado, o fluxo normal fica:

```bash
make discover
make init-dry
make setup
```

- `discover` inspeciona o alvo local configurado e recomenda um setup seguro.
- `init-dry` mostra os arquivos que seriam instalados sem criar o diretório-alvo.
- `setup` instala os arquivos locais ausentes e em seguida executa a fase configurada do GitHub em dry-run. Ele **não** aplica alterações remotas.

Após revisar a saída, a execução completa real continua explícita:

```bash
make setup-live
```

A configuração persistente é apenas uma conveniência. Um override pontual continua funcionando e tem precedência sobre o `.env`:

```bash
make setup TARGET=../outro-projeto REPO=owner/outro-projeto OWNER_TYPE=organization
```

`OWNER_TYPE=user|organization` sobrescreve apenas o tipo do proprietário do Project v2 naquela execução. `LIVE=1` e `FORCE=1` continuam propositalmente fora do `.env`, para que escrita real e sobrescrita nunca sejam habilitadas de forma persistente por acidente.

## 3. Autenticação

| Uso | Credencial | Setup |
| --- | --- | --- |
| Operações do próprio repositório dentro do GitHub Actions | `${{ github.token }}` exposto como `GITHUB_TOKEN` | [Automático — sem secret personalizado](#token-automático-do-repositório) |
| Labels, milestones, issues, comentários e operações similares executadas localmente | `gh auth` válido, `GITHUB_TOKEN`, `GH_TOKEN` ou `PROJECT_SETUP_PAT` | [Manual/configurado](#autenticação-local) |
| GitHub Projects v2 localmente | `PROJECT_SETUP_PAT` no `.env` | [PAT manual/configurada](#autenticação-do-projects-v2) |
| GitHub Projects v2 pelo Actions / PR Sync | secret de repositório `PROJECT_SETUP_PAT` mais variável de repositório `PROJECT_SETUP_PROJECT_NUMBER` | [PAT + configuração do Actions](#autenticação-do-projects-v2) |

### Token automático do repositório

O GitHub cria `github.token` automaticamente para cada job do Actions. Os workflows do próprio repositório o expõem ao Python assim:

```yaml
GITHUB_TOKEN: ${{ github.token }}
```

Não crie um secret personalizado `GITHUB_TOKEN` para os workflows normais. O acesso efetivo é controlado pelo bloco `permissions:` de cada workflow.

### Autenticação local

Uma execução local pode usar uma sessão autenticada da GitHub CLI:

```bash
gh auth login
gh auth status
```

ou um dos tokens suportados no ambiente/`.env`. `make doctor` informa qual origem está disponível e reporta separadamente um `gh auth` inválido sem imprimir credenciais. Uma sessão quebrada do `gh` não bloqueia a execução quando outro token válido estiver configurado.

### Autenticação do Projects v2

Criação e sincronização reais de Project v2 exigem `PROJECT_SETUP_PAT` explícita; o token padrão do repositório não é usado como fallback silencioso.

Para a implementação GraphQL atual, crie um **personal access token classic**:

1. foto do perfil no GitHub → **Settings**;
2. **Developer settings** → **Personal access tokens** → **Tokens (classic)**;
3. **Generate new token (classic)**;
4. escolha validade e marque os escopos `repo` e `project`;
5. gere e copie o token.

Para uso local:

```dotenv
PROJECT_SETUP_PAT=ghp_seu_token_aqui
```

Para Actions: **Settings** do repositório → **Secrets and variables** → **Actions** → **New repository secret** → `PROJECT_SETUP_PAT`.

Quando a PR Sync também deve atualizar o Project v2, crie a variável de repositório do Actions `PROJECT_SETUP_PROJECT_NUMBER` com o número do Project. `PROJECT_SETUP_OWNER_TYPE` pode opcionalmente ser criada como variável de Actions com `user` ou `organization`; sem ela, permanece a autodetecção autenticada existente.

O tipo do owner é independente da autenticação. Configure `PROJECT_SETUP_OWNER_TYPE=user` ou `PROJECT_SETUP_OWNER_TYPE=organization`, ou deixe vazio para autodetecção. Consulte [Tipo de proprietário do Project v2](docs/repo/project-owner-type.pt-BR.md).

Nunca versione o `.env`. Consulte a documentação do GitHub sobre [personal access tokens](https://docs.github.com/pt/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) e [automação de Projects](https://docs.github.com/pt/issues/planning-and-tracking-with-projects/automating-your-project/automating-projects-using-actions).

### PR Sync em repositórios instalados

O instalador core agora inclui `.github/workflows/pr-sync.yml` e o módulo reutilizável `project_setup.pr_sync`. A PR Sync roda após a validação confiável de metadata/Guardrails e trata diretamente transições de draft/closed sem executar código do head não confiável do PR.

Em um PR de implementação, use uma referência de fechamento no body:

```text
Closes #123
```

A task vinculada pode então fornecer as famílias configuradas de labels, milestone e assignees do PR, a relação pai/sub-issue e, opcionalmente, o Status no Project v2. A sincronização dentro do repositório usa `${{ github.token }}`. A parte de Project v2 é opcional e exige a configuração de PAT/Project descrita acima. PRs de promoção `develop -> Q.A` e `Q.A -> main` são ignorados por padrão.

Consulte [PR Sync](docs/repo/pr-sync.pt-BR.md) para o contrato completo de comportamento e configuração.

## 4. Comandos principais

O caminho local e o repositório remoto são normalmente lidos do `.env`. Dry-run continua sendo o padrão para operações remotas mutáveis. Use `LIVE=1` somente depois de revisar a simulação.

| Comando | Modo padrão | O que faz |
| --- | --- | --- |
| `make help` | Somente leitura | Mostra plataforma detectada, defaults resolvidos do `.env`, tipo do owner do Project, comando Python e targets disponíveis. |
| `make doctor` | Somente leitura | Verifica `.env`, origem dos tokens, `gh auth`, SO/Python, configuração e manifests referenciados. |
| `make check` | Validação local | Executa quality checks, compilação e testes unitários. |
| `make discover` | Somente leitura | Detecta a stack do alvo configurado e imprime um comando recomendado seguro. |
| `make init-dry` | Dry-run | Mostra quais arquivos locais seriam instalados sem criar o diretório-alvo. |
| `make init` | Escrita local | Instala arquivos ausentes preservando os já existentes. |
| `make setup` | Instalação local + dry-run remoto | Instala arquivos ausentes e depois simula a fase configurada da API. |
| `make plan` | Dry-run | Simula a fase completa configurada da API do GitHub. |
| `make apply` | Dry-run | Executa a fase configurada sem escrita. Use `LIVE=1` para aplicar. |
| `make labels` | Dry-run | Simula sincronização de labels. |
| `make milestones` | Dry-run | Simula sincronização de milestones. |
| `make issues` | Dry-run | Simula geração de stories/tasks. |
| `make project-create` | Dry-run | Simula criação de Project v2 usando o owner configurado ou autodetectado. |
| `make project-sync` | Dry-run | Usa `PROJECT_SETUP_PROJECT_NUMBER`; sem PAT, pode mostrar o preview offline da definição. |
| `make clean` | Escrita local | Remove apenas artefatos Python/build gerados. |

Exemplos de escrita explícita:

```bash
make labels LIVE=1
make issues LIVE=1
make project-create LIVE=1
make apply LIVE=1
```

Se o número do Project ainda não estiver salvo no `.env`:

```bash
make project-sync PROJECT_NUMBER=1
```

Qualquer alvo/repositório persistente pode ser sobrescrito para apenas uma execução:

```bash
make plan TARGET=../outro-projeto REPO=owner/outro-projeto
make project-create OWNER_TYPE=organization
```

Na CLI, o equivalente é `--live`; `--no-dry-run` permanece apenas como alias de compatibilidade.

## 5. Segurança e modelo de execução

A ferramenta é deliberadamente conservadora porque o setup mistura arquivos locais, recursos REST, recursos GraphQL, credenciais e operações potencialmente destrutivas.

- **Dry-run primeiro:** todo comando remoto mutável simula por padrão. Escrita real exige `--live` ou `LIVE=1`.
- **Localização persistente, mutação explícita:** identidade do alvo/repositório e tipo do owner do Project podem ficar no `.env`, mas `LIVE=1` e `FORCE=1` não são defaults persistentes.
- **Preservação dos arquivos do alvo:** o instalador ignora arquivos existentes salvo quando a sobrescrita é pedida explicitamente. Makefiles, templates de ambiente e instruções para IA existentes devem ser revisados e mesclados, não substituídos cegamente.
- **Preview de instalação sem efeito colateral:** `init --dry-run` não cria o diretório-alvo.
- **Fronteira explícita de Project v2:** operações reais exigem `PROJECT_SETUP_PAT`; não existe fallback silencioso para `github.token`.
- **Segurança do namespace do owner:** operações de Project v2 consultam apenas o namespace GraphQL resolvido, `user` ou `organization`, em vez de consultar ambos para o mesmo login.
- **Sem log de credenciais:** os diagnósticos mostram origem/estado, nunca o valor dos tokens.
- **HTTP restrito:** as chamadas têm timeout finito e ficam restritas a `https://api.github.com`.
- **Proteção contra repetição de mutações:** retentativas automáticas de transporte ficam limitadas a leituras idempotentes. Uma resposta perdida após `POST`, `PATCH` ou `DELETE` não provoca replay automático.
- **Workflows privilegiados confiáveis:** workflows com `pull_request_target` executam somente metadata/automação da base confiável. Os gates de promoção para `Q.A` e `main` são metadata-only e nunca fazem checkout do head do PR; a PR Sync faz checkout somente da base confiável com persistência de credenciais desabilitada.
- **Identidade explícita do source:** `.project-setup-source` identifica o repositório-fonte desta ferramenta e não é instalado em targets, evitando que repositórios embarcados herdem contratos de validação exclusivos do source.
- **Entrada multiplataforma:** o `.env` é interpretado pelo Python, em vez de ser incluído diretamente pelo Make, mantendo aspas e comportamento no Windows alinhados com a CLI.

Limitações intencionais atuais: geração de issues ainda não é idempotente, views do Project v2 continuam manuais, rulesets/branch protection não são criados, a sincronização de milestones consulta no máximo os primeiros 100 milestones existentes e a sincronização de labels pela PR Sync é aditiva, não destrutiva. Atualizações de Project pela PR Sync continuam opcionais quando PAT/número do Project não estiverem configurados.

## 6. Documentação

| Documento | O que contém |
| --- | --- |
| [Guia de setup para IA](AI_SETUP_GUIDE.md) | Contrato operacional para agentes de IA: consultar padrões existentes primeiro, perguntar apenas decisões pendentes, parar em checkpoints manuais/de credenciais/live, verificar novamente mudanças do usuário e validar resultados após a aplicação. |
| [README em inglês](README.md) | Versão principal internacional com visão geral, quick start, autenticação, comandos, segurança, defaults de ambiente e licença. |
| [PR Sync](docs/repo/pr-sync.pt-BR.md) | Contrato implementado de sincronização PR/task/Project, configuração, mapeamento de ciclo de vida, exclusões de promoção, segurança, idempotência e limites. |
| [Tipo de proprietário do Project v2](docs/repo/project-owner-type.pt-BR.md) | Como selecionar `user` ou `organization`, autodetecção, overrides no Make, tratamento do namespace GraphQL e cobertura de Q.A. |
| [Runbook do Project Setup](docs/repo/project-setup-runbook.pt-BR.md) | Procedimento operacional passo a passo para configurar `.env`, diagnosticar, simular, instalar e aplicar a ferramenta em outro repositório. |
| [Internos da ferramenta compartilhada](docs/repo/project-setup-shared-tool.md) | Modelo de distribuição, fronteira source/embedded, responsabilidades do pacote/CLI, autenticação, segurança de requests e internos da automação reutilizável. |
| [Política de branches](docs/repo/branching-policy.pt-BR.md) | Convenções de nomes/origens, gates confiáveis metadata-only, comportamento do marker do source e limites da automação de PR. |
| [Política do Project board](docs/repo/project-board-policy.pt-BR.md) | Fields, statuses, tipos de item e convenções esperadas pelo Project v2 e pelos manifests genéricos. |
| [Contrato de referências de scripts](docs/repo/script-reference-contract.pt-BR.md) | Regra que evita scripts órfãos: todo script precisa ter chamador explícito e referência no instalador. |
| [Guia da documentação](docs/DOCUMENTATION-GUIDE.md) | Mapa entre arquivos de configuração, workflows, implementações e documentação autoritativa. |
| [Relatório do teste real](TESTE_REAL_RELATORIO.md) | Registro da primeira validação end-to-end real, incluindo criação de Project/issues e problemas de ambiente descobertos no teste. |

## 7. Licença e atribuição

O GitHub Project Setup é licenciado sob a [Apache License 2.0](LICENSE).

**Criado e originalmente desenvolvido por [v-Kaefer](https://github.com/v-Kaefer).** O repositório inclui um arquivo [`NOTICE`](NOTICE) com o aviso de atribuição do projeto. A Apache-2.0 exige que derivados distribuídos que incluam o código relevante preservem os avisos de atribuição aplicáveis desse NOTICE em forma legível.

Quando o instalador incorpora `project_setup` em outro repositório, os arquivos de licença e atribuição são instalados em `licenses/project_setup/`, permitindo que o projeto-alvo mantenha sua própria licença principal sem perder os créditos e termos aplicáveis a esta ferramenta.
## Dependências de issues (opcional)

O GPA valida requisitos declarados em dependsOn antes de gerar o backlog,
registra os vínculos nativos do GitHub e reconcilia status:blocked e a
seção de requisitos na descrição. Use dependencies sync --dry-run antes
de ativar a automação; veja [o contrato](docs/repo/dependencies.pt-BR.md).
