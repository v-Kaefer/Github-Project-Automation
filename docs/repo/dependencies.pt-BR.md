# Dependências de issues (GPA)

Dependências devem representar requisitos reais, não apenas semelhança textual.
O GPA usa os vínculos **Blocked by** nativos do GitHub como fonte de verdade.
O label existente `status:blocked` mostra o bloqueio na lista; a descrição
ganha uma seção gerenciada contendo as referências e o estado de cada requisito.
Nenhuma issue é fechada, criada ou reaberta pela reconciliação. Não escreve
em Projects v2 nem em issues de outro repositório.

## Planejamento ao gerar o backlog

A análise funcional é responsabilidade de quem planeja a feature (humano ou
agente). Declare os requisitos explícitos em `dependsOn` antes da geração.
O GPA não adivinha dependências sem evidência. Exemplo de trecho de uma story:

~~~json
{
  "storyId": "US-01",
  "title": "Entregar sessões e API",
  "tasks": [
    {"taskId": "T-01.1", "title": "Implementar API", "dependsOn": ["T-01.2"]},
    {"taskId": "T-01.2", "title": "Criar contrato de sessão"}
  ]
}
~~~

Também é possível declarar `dependsOn` no nível da story. IDs de stories e
tasks devem ser únicos (sem distinção de caixa); taskId pode ser declarado
ou derivado de títulos legados iniciados por T-00.1. Referências são relativas
ao manifesto (não números GitHub). Antes de qualquer criação, o GPA valida
o grafo completo, rejeita dependências desconhecidas, duplicadas, próprias,
ciclos e conflitos com a ordem pai/filho, e ordena a criação topologicamente.
A prévia offline revela a ordem, labels e requisitos.

~~~sh
project-setup issues generate --repo example/web --file backlog.json --dry-run
~~~

Em execução autorizada, o GPA cria primeiro o requisito, usa o número real
na descrição, cria a issue dependente com status:blocked, e registra a
relação nativa por ID da issue. O status anterior fica registrado na seção
gerenciada. O label deve existir (use a configuração GPA de labels).
A geração de issues continua não idempotente; se houver falha parcial,
inspecione o GitHub antes de repetir. A reconciliação não cria novas issues.

## Sincronizar relações já existentes

~~~sh
project-setup dependencies sync --repo example/web --issue 29 --dry-run
project-setup dependencies sync --repo example/web --all --dry-run
project-setup dependencies sync --repo example/web --issue 28 --include-dependents --dry-run
~~~

A prévia retorna JSON com blockers, dependencies, labels_before/after,
body_changed, número de mudanças, conflitos, writes=0 e plan_id.
Para aplicar uma prévia específica, repita o mesmo comando com
`--live --confirm PLAN_ID` (sem `--dry-run`). O GPA relê o estado,
valida o fingerprint, limita o número de alterações (padrão 100, ajustável
por `--max-changes`) e verifica cada escrita. É possível haver concorrência
entre a última leitura e o PATCH; suspenda escritores concorrentes em
mudanças manuais importantes. Depois de falha parcial, revise nova prévia.

- Requisito aberto ou fechado sem conclusão (`not_planned`, duplicado ou
  motivo desconhecido) mantém o bloqueio. Só `closed/completed` satisfaz.
- O GPA substitui apenas o label da família status, preservando os demais
  labels e a descrição fora da seção marcada. Status múltiplos/ambíguos
  impedem a aplicação.
- Quando todos os requisitos forem concluídos/removidos, restaura o status
  anterior **se o bloqueio foi gerenciado**. Bloqueio manual preexistente
  sem marcador de propriedade é preservado. Marque `gpa:manual` para não
  delegar a gestão da issue ao GPA. Não edite os marcadores da seção.
- Relações nativas incompletas, identidade ambígua, erro de leitura ou
  permissões insuficientes interrompem o plano; não desbloqueiam por suposição.
  Referências entre repos são qualificadas. A API precisa permitir leitura do
  requisito remoto, mas a escrita continua limitada ao repo selecionado.
- Dependências no texto preexistente permanecem intactas. O GPA não infere
  nem registra relações a partir de prosa solta; confirme relações nativas
  ou declare dependsOn ao gerar o backlog.

## Operação automática (opt-in)

O instalador inclui o workflow `issue-dependencies.yml`. Habilite
`GPA_DEPENDENCY_SYNC_ENABLED=true` nas variáveis do repositório **após** revisar
as prévias e instalar o label canônico. O workflow tem permissões mínimas
contents: read, issues: write, usa o código da branch padrão, e reavalia a
issue e dependentes locais nos eventos opened/edited/closed/reopened.
A cada hora e no disparo manual, reavalia as issues abertas que têm
dependências ou uma seção gerenciada. Não considera payload como estado
autoritativo. A relação nativa é relida do GitHub e a aplicação usa
fingerprint do plano atualizado. O GitHub documenta um webhook separado
issue_dependencies, que não aparece entre os eventos Actions suportados;
a varredura periódica cobre mudanças de vínculo feitas só na interface.

O GITHUB_TOKEN comum pode não ter leitura de requisitos privados de outro
repo; não ampliar o token automaticamente. Nesse cenário use a CLI
manualmente com credencial revisada, mantendo o destino limitado.

Referências oficiais:
- https://docs.github.com/en/rest/issues/issue-dependencies
- https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/creating-issue-dependencies
- https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows

## Validação da feature

Windows e Act/Linux offline: 294 testes do repositório e 19 QA aprovados; Actionlint aprovou o workflow. As prévias da CLI foram verificadas contra relações nativas reais, sem escrita. Ativação do workflow e mutações reais dependem de autorização do repositório de destino.
