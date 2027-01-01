# Política do Project Board (PT-BR)

## Campos gerenciados

- Phase
- Item Type
- Priority
- Status
- Test Type
- Milestone

## Status base

- backlog
- ready
- in-progress
- in-review
- done
- blocked

## Tipos de item

- user-story
- task
- bug
- repo
- stretch

As opções canônicas estão em `config/project/project-definition.json`. Labels sincronizadas com o board devem utilizar o mesmo valor em letras minúsculas após o prefixo, por exemplo `status:in-review` e `type:task`.

As views listadas na definição são recomendações e ainda precisam ser configuradas manualmente.

## Campos de seleção única existentes

O comando `project sync` acrescenta os nomes ausentes e preserva a ordem, os
IDs, a grafia, as cores e as descrições das opções do quadro. A comparação
ignora maiúsculas e minúsculas. Omitir um nome nunca solicita exclusão. Ao
atualizar um item, o GPA prioriza o nome exato e só aceita variações de
pontuação quando há uma única correspondência.

[O GitHub substitui a lista inteira de opções](https://docs.github.com/en/graphql/reference/projects#updateprojectv2fieldinput).
O GPA relê o campo antes de gravar. Dados incompletos ou uma edição detectada
interrompem a reconciliação. Ainda pode ocorrer uma alteração entre a última
leitura e a gravação. Se o resultado for incerto, confira o quadro e repita
o dry-run antes de tentar novamente.
