# Conhecimento local (GPA-10)

Ative este perfil opcional apenas no diretório desejado. Ele independe de `core` e `aggregate` e dispensa token e rede. Exemplo com um repositório de teste local, a partir do diretório do GPA.

```sh
python -m project_setup knowledge init --root ./demo --dry-run
python -m project_setup knowledge init --root ./demo --apply
python -m project_setup knowledge validate --root ./demo
python -m project_setup knowledge context --root ./demo src/cart/app.py src/other.txt
```

A prévia é o padrão. A opção `--apply` cria apenas arquivos ausentes, sem mesclar texto nem substituir arquivos existentes. A saída JSON lista os caminhos em `created` e `skipped`. Confira manualmente os documentos anteriores. Para desfazer, remova somente arquivos criados nessa execução que continuem intactos. Não há sincronização com vault ou serviço externo.

## Contrato de docs/path-map.json

A validação exige README.md, AGENTS.md, docs/INDEX.md, docs/STATE.md e docs/path-map.json. Substitua o mapa vazio pelo [exemplo completo](../../tests/fixtures/knowledge.example.json) no ambiente de teste ou cadastre entradas próprias.

```json
{
  "schemaVersion": 1,
  "entries": [
    {"id":"FEAT-01","kind":"feature","document":"docs/INDEX.md","paths":["src/cart/**"],"refs":["ADR-01"]},
    {"id":"ADR-01","kind":"adr","document":"docs/STATE.md","paths":[],"refs":[]}
  ]
}
```

- O ID é único, sensível a maiúsculas e estável ao mover código ou documentos. Use até 96 caracteres ASCII, começando por letra ou dígito e continuando com letras, dígitos, ponto, hífen ou sublinhado. Preserve o ID nas renomeações.
- Cada entrada exige os cinco campos mostrados. Os tipos são `feature`, `page`, `adr` e `lesson`. O documento deve ser um arquivo Markdown existente com extensão `.md`. Cada referência deve apontar para um ID cadastrado. O contexto percorre referências transitivas uma vez, inclusive em ciclos.
- Os caminhos são relativos à raiz e sensíveis a maiúsculas em todas as plataformas. Barras invertidas viram barras normais. Evite segmentos vazios, ponto, travessia, unidades, nomes reservados do Windows e links. Mantenha a raiz sob controle local e sem editores concorrentes durante a inicialização.
- Em padrões, `*` cobre zero ou mais caracteres de um segmento, `?` cobre um e `**` cobre zero ou mais segmentos inteiros. Classes entre colchetes não são aceitas. Para cada caminho, vence a correspondência exata. Depois prevalecem, em ordem, mais segmentos literais, mais caracteres literais, menos segmentos `**` e menos curingas individuais. Empates incluem todos os IDs em ordem lexical.
- A saída `matches` identifica associações diretas. `ids` e `documents` incluem referências transitivas e caminhos únicos. `unmapped` lista lacunas para revisão manual. O comando não imprime o conteúdo dos documentos.

## Comparação Git

Em uma árvore Git local confiável com os dois commits disponíveis, use o comando abaixo.

```sh
python -m project_setup knowledge context --root ./demo --diff HEAD~1 --head HEAD
```

A comparação usa duas revisões locais, com `HEAD` como destino padrão, e o mapa da árvore atual. Inclui exclusões e os dois caminhos de renomeações. Mudanças sem commit podem ser passadas como caminhos explícitos. Para alterações sensíveis, revise o mapa em uma cópia confiável antes de consumir os documentos.

## Rascunho para revisão humana

Execute na raiz Git preparada com o perfil de knowledge. Os dois commits
precisam existir localmente. A URL do PR é uma referência fornecida pelo
autor, sem verificação remota.

```sh
python -m project_setup knowledge draft --root . --diff HEAD~1 --head HEAD --dry-run
python -m project_setup knowledge draft --root . --diff HEAD~1 --head HEAD --apply
```

O JSON inclui `schemaVersion`, revisões completas, `pr` opcional, caminhos,
IDs, documentos, cobertura, caminho de saída e estado. Use `--pr URL` para
vincular a evidência. O rascunho contém apenas referências, os dados do diff
e uma lista de revisão. Atribua decisões e aprendizados manualmente.
`preview`, `created`, `empty` e `unchanged` retornam 0. Um arquivo editado
ou criado por outro processo é preservado e retorna 1. Argumentos rejeitados
pelo parser da CLI retornam 2. URLs de PR ou revisões locais inválidas retornam
1, com uma mensagem de erro em stderr (sem JSON de status), ao contrário dos
rascunhos preservados que incluem o status JSON `human-edit` ou
`concurrent-edit`. Exclua apenas o arquivo gerado após preservar qualquer contribuição.
Mudanças restritas a `docs/drafts/` não geram outros rascunhos.
