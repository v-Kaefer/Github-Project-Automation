# Projeção revisada de Projects

O [manifesto](manifest.pt-BR.md) identifica duas ou mais fontes ou uma única
origem. O destino é uma projeção, sem caminho inverso. Mantenha o PR Sync de
Status apenas nas origens. O comando de projeção é independente do setup.

```sh
python -m project_setup config validate --config agregado.json
python -m project_setup aggregate --config agregado.json --repo example/web --dry-run
python -m project_setup aggregate --config agregado.json --repo example/web --content ISSUE_NODE_ID --dry-run
```

Use IDs verificados em um sandbox autorizado. A prévia consulta a API e
não escreve. Informe o repositório usado para autenticação. O cliente deve
conseguir ler **todos** os repositórios e Projects declarados com a mesma
identidade. Uma instalação local limitada a um repositório pode ser insuficiente
para origens privadas. Não amplie permissões automaticamente. O agregado
verifica visibilidade, identidade, tipos e opções antes de planejar.

Revise `changes`, `conflicts`, `skipped`, `api` e `plan_id`. Valores de texto são
representados por resumos SHA-256. Confira os dados originais no ambiente
autorizado. Uma opção desconhecida ou associação conflitante bloqueia o plano.
Valores ausentes só geram limpeza se o mapeamento declarar
`when_source_empty` e a leitura estiver completa. Não há exclusão de itens.
A API pode ocultar conteúdo. Falhas ou itens inacessíveis exigem revisão.

Após autorização específica, repita o comando com os mesmos argumentos,
substituindo `--dry-run` por `--live --confirm ID_DO_PLANO`. O motor recalcula
o plano, compara a origem e o valor de destino antes da escrita e verifica
respostas ambíguas por releitura. A API não fornece transação entre Projects.
Se houver alteração manual no intervalo final, interrompa o processamento,
confira o histórico e gere uma nova prévia. Uma falha parcial não desfaz
escritas anteriores. Guarde um snapshot protegido de valores e associações
antes do piloto. Para voltar, restaure apenas mudanças confirmadas com
aprovação humana e preserve alterações posteriores.

O teste sintético usa `python -B -m unittest discover -s tests -p "test_aggregate*.py"`.
A medição local contabiliza chamadas lógicas do armazenamento. A API real
usa paginação e pode ter latência e custos de rate limit diferentes.
