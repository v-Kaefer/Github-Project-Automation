# GPA-02 — Revisão local de App e rulesets

A revisão combinou o [#95](https://github.com/v-Kaefer/Github-Project-Automation/pull/95)
em `dcfa1de` com o [#89](https://github.com/v-Kaefer/Github-Project-Automation/pull/89)
em `a86cecf`. O [#94](https://github.com/v-Kaefer/Github-Project-Automation/pull/94)
já fazia parte do #89. As duas propostas estavam abertas para revisão na consulta.
Nenhuma alteração foi publicada.

| Prioridade | Constatação e tratamento local |
| --- | --- |
| Alta | No #95 o chamador deixou de repassar a credencial de QA. O commit `abef28d` declara e repassa somente o segredo obrigatório, conforme o [contrato de workflows reutilizáveis](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows). A proteção por SHA depende da revisão ativa na base. |
| Alta | O #94 já passava o repositório nos comandos principais, mas faltava em descoberta, rotulagem e outros pontos de entrada. O commit `088065f` restringe o [token de instalação](https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app) ao repositório e reutiliza a App no PR Sync. Permissões de organização continuam no escopo da organização. |
| Alta | O #94 vinculava o plano ao destino, à ação e ao ID. Uma edição manual que mantivesse a ação de atualização ainda passava. O commit `e778735` inclui o estado observado e recusa resultados ambíguos ou sem [atores de bypass visíveis](https://docs.github.com/en/rest/repos/rules#get-a-repository-ruleset). O workflow usa uma App administrativa separada. |
| Integração | O roteador tinha alterações concorrentes. A combinação preserva a saída antecipada com sincronização desativada, valida a origem antes da descoberta e respeita a opção de desativar Projects mesmo com a App disponível. |

## Verificação

| Worktree local | make check | QA offline |
| --- | ---: | ---: |
| gpa-02-review-95 | 132 | 13 |
| gpa-02 | 126 | 7 |
| gpa-02-integration | 149 | 13 |

Reproduza com `make check` e `python -B -m unittest discover -s tests/qa -p "test_*.py"`.
O Git Bash validou oito blocos de shell e 17 casos de referência, modo e
confirmação com comandos simulados. Os testes da API usam respostas sintéticas.

## Antes de integrar

1. Use a combinação local como referência para resolver o conflito do roteador.
   Revise as duas propostas separadamente. O snapshot contém o diff completo
   do #89 sobre o #95 corrigido e não deve ser publicado como uma terceira proposta.
2. Confira os acessos às branches de confiança e a separação das Apps no
   [guia](../../README.md#credential-and-confirmation-boundaries). O workflow de
   rulesets requer credenciais próprias. Nenhuma foi criada nesta revisão.
3. Mantenha a promoção suspensa até validar os [eventos bloqueados](qa-policy.pt-BR.md#bloqueio-dos-eventos-de-promoção)
   e repetir QA na revisão exata. A App, o repasse do segredo e as permissões
   reais ainda precisam de validação em sandbox autorizada.
4. Uma edição entre a última consulta e a escrita ainda é possível. Após
   falha ambígua, confira o estado remoto e obtenha outro plano antes de agir.
   Descartar uma mudança de código não reverte políticas já aplicadas.
