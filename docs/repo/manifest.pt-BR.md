# Manifesto, perfis e autoridade dos campos

O GPA-03 valida a configuração local. A consulta de autoridade lê apenas o
manifesto. A [projeção do agregado](aggregate.pt-BR.md) tem validação remota própria.

## Compatibilidade e migração

`version` identifica a versão do template. `schemaVersion` identifica o
[contrato de configuração](../../project_setup/manifest.schema.json).
Manifestos anteriores sem `schemaVersion`, `profile` e `aggregate` continuam
funcionando como `core`. Os quatro caminhos de arquivos de setup continuam
obrigatórios. Os fragmentos antigos de PR Sync continuam aceitos pelo leitor de PRs.

Execute os exemplos na raiz do repositório. Use um arquivo novo para a saída.
Redirecionar para o próprio arquivo de entrada pode truncá-lo antes da leitura.

```sh
python -m project_setup config validate --config project_setup.json
python -m project_setup config migrate --config project_setup.json > candidato.json
python -m project_setup config validate --config candidato.json
python -m project_setup apply --repo example/web --config candidato.json --dry-run
```

A migração imprime o manifesto completo no stdout e preserva a versão, os
caminhos, as extensões da raiz e os valores já configurados. Revise o diff
antes de adotar o candidato. A versão 1 recusa versões de schema desconhecidas,
chaves JSON duplicadas e flags que deveriam ser booleanas mas contêm texto.
O comando `config validate` verifica estrutura e relações. Use `doctor` para
conferir também os arquivos locais. Os comandos `config` retornam 0 em caso
de sucesso, 1 para configuração inválida e 2 para argumentos inválidos.

## Escolha do perfil

| Perfil | Quando usar | Efeito |
| --- | --- | --- |
| `core` | Setup de um repositório ou manifesto legado | Preserva o comportamento do PR Sync. Rejeita uma seção `aggregate` acidental. |
| `aggregate` | Declarar um destino e uma ou mais origens | Exige o bloco `aggregate`. Desativa a escrita de status de Project pelo PR Sync, inclusive quando `syncProject` foi herdado como verdadeiro. Os demais módulos mantêm suas configurações. |

A seleção do perfil não concede permissões. Os comandos explícitos de setup
e de Project continuam independentes. A declaração por si só não envia dados ao agregado.

O [exemplo](../../config/project/aggregate.example.json) contém duas origens e
IDs fictícios. O arquivo representa o conteúdo da propriedade `aggregate`.
Para avaliar o exemplo sem criar um repositório, execute os comandos abaixo.

```sh
python -m project_setup config migrate --aggregate-file config/project/aggregate.example.json > agregado.json
python -m project_setup config validate --config agregado.json
python -m project_setup config ownership --config agregado.json --repo example/web --project-id PVT_web --field-id status_web
python -m project_setup config ownership --config agregado.json --repo example/web --project-id PVT_summary --field-id status_summary
```

A validação retorna `schemaVersion=1 profile=aggregate sources=2 repositories=2 mappings=4 prSyncProject=disabled`.
A primeira consulta retorna `managed=true`, o destino e o mapeamento que
traduz `web_finished` para `summary_done`. A consulta inversa retorna
`{"managed": false}`. Esse resultado também vale para campos sem autoridade.

Para pré-visualizar uma instalação nova a partir do código-fonte, use uma
definição revisada no lugar do exemplo.

```sh
python -m project_setup init --target ../demo --profile aggregate --aggregate-file config/project/aggregate.example.json --dry-run
make init-dry TARGET=../demo PROFILE=aggregate AGGREGATE_FILE=config/project/aggregate.example.json
```

O instalador exige o perfil e a definição juntos. Se o manifesto existente
tiver outra configuração de autoridade, a instalação sem `--force` para antes
de copiar arquivos. Para upgrades, prefira migrar uma cópia e conferir o diff.
O uso de `--force` substitui arquivos gerenciados.

## Quem pode definir cada valor

- Identifique cada Project pelo `nodeId`, pelo `owner` e pelo número. IDs são
  sensíveis a maiúsculas. O mesmo número pode existir sob outro proprietário.
  A configuração rejeita um destino que também apareça como origem.
- Cada origem declara os repositórios completos em `repositories`. Cada
  repositório pertence a uma única origem, sem distinguir maiúsculas.
  Essa escolha impede que duas origens disputem o mesmo item. Origens
  distintas podem alimentar o mesmo campo do destino com o mesmo tipo.
- Cada entrada de `fields` usa IDs de campo em `from.id` e `to.id`, com tipos
  iguais. `text`, `number` e `date` recebem valores diretos. `single_select`
  e `iteration` exigem um mapa `options` de IDs de origem para IDs de destino.
  Opções desconhecidas exigem revisão. Não deduza equivalências pelo nome.
- A única direção é `ownership: source`. Omita campos manuais. Labels,
  responsáveis e campos sem mapeamento ficam fora dessa autoridade.
- `clear: preserve` mantém o destino se faltar um valor. A alternativa
  `when_source_empty` declara intenção de limpar somente após leitura completa
  e confirmação de um valor realmente vazio na origem. Falhas de leitura,
  falta de permissão e opção desconhecida nunca autorizam limpeza. O comando `aggregate` aplica essa política apenas com um plano confirmado.

## Retorno à configuração anterior

Restaure o manifesto anterior revisado e execute `config validate`, `doctor`
e uma prévia do setup. Para retornar a `core` em v1, remova a seção
`aggregate` e defina `profile` como `core` na mesma alteração. Revise
`prAutomation.sync.syncProject` antes de reativar a atualização de status.
