"""GitHub adapter for full scans and single-content projection."""
from .github import API_BASE, AmbiguousResponse, graphql_nodes, mutate_with_readback
from .project import list_project_fields

VALUE_KEYS = {"single_select": "singleSelectOptionId", "iteration": "iterationId",
              "text": "text", "date": "date", "number": "number"}
READ_KEYS = {"SingleSelect": "optionId", "Iteration": "iterationId", "Text": "text",
             "Date": "date", "Number": "number"}
VALUE = """__typename
  ... on ProjectV2ItemFieldSingleSelectValue { optionId field { ... on ProjectV2SingleSelectField { id } } }
  ... on ProjectV2ItemFieldIterationValue { iterationId field { ... on ProjectV2IterationField { id } } }
  ... on ProjectV2ItemFieldTextValue { text field { ... on ProjectV2Field { id } } }
  ... on ProjectV2ItemFieldNumberValue { number field { ... on ProjectV2Field { id } } }
  ... on ProjectV2ItemFieldDateValue { date field { ... on ProjectV2Field { id } } }
"""
PAGE = "totalCount pageInfo { hasNextPage endCursor }"
ITEM = """
  id isArchived project { id }
  content { __typename
    ... on Issue { id repository { nameWithOwner } }
    ... on PullRequest { id repository { nameWithOwner } }
  }
  fieldValues(first:20) { """ + PAGE + " nodes { " + VALUE + " } }"
ALL = """query BoardItems($id:ID!, $cursor:String) {
  node(id:$id) { ... on ProjectV2 { items(first:50,after:$cursor) { """ + PAGE + " nodes { " + ITEM + " } } } } }"
ONE = """query Memberships($id:ID!, $cursor:String) {
  node(id:$id) { ... on Issue { ...IssueProjects } ... on PullRequest { ...PullProjects } }
}
""" + "\n".join("fragment " + name + " on " + kind +
    " { projectItems(first:50,after:$cursor,includeArchived:true) { " + PAGE + " nodes { " + ITEM + " } } }"
    for name, kind in (("IssueProjects", "Issue"), ("PullProjects", "PullRequest")))
VALUES = """query Values($id:ID!, $cursor:String) {
  node(id:$id) { ... on ProjectV2Item { fieldValues(first:100,after:$cursor) { """ + PAGE + " nodes { " + VALUE + " } } } } }"


class Board:
    def __init__(self, client):
        self.client = client
        self.metrics = client.metrics

    def verify(self, spec):
        # Confirm that the same principal can see every repository before interpreting absence.
        if self.client.source == "github-app":
            self.client.request_json("GET", f"{API_BASE}/installation/repositories?per_page=1")
        for source in spec["sources"]:
            for repo in source["repositories"]:
                visible = self.client.request_json("GET", f"{API_BASE}/repos/{repo}")
                if visible.get("full_name", "").casefold() != repo.casefold():
                    raise RuntimeError("Unverified source repository")
        schemas = {}
        for project in [spec["destination"], *(s["project"] for s in spec["sources"])]:
            key = project["nodeId"]
            node = self.client.graphql("""query Identity($id:ID!) {
              node(id:$id) { ... on ProjectV2 { id number owner {
                ... on User { login } ... on Organization { login }
              } } }
            }""", {"id": key}).get("node") or {}
            if (node.get("id") != key or node.get("number") != project["number"]
                    or (node.get("owner") or {}).get("login", "").casefold() != project["owner"].casefold()):
                raise RuntimeError("Project identity mismatch")
            schemas[key] = {f["id"]: f for f in list_project_fields(self.client, key, refresh=True)}
        for source in spec["sources"]:
            for mapping in source["fields"]:
                for side, project in (("from", source["project"]), ("to", spec["destination"])):
                    definition = mapping[side]
                    field = schemas[project["nodeId"]].get(definition["id"], {})
                    if field.get("dataType") != definition["type"].upper():
                        raise RuntimeError("Missing or incompatible Project field")
                    if "options" in mapping:
                        ids = mapping["options"].keys() if side == "from" else mapping["options"].values()
                        if definition["type"] == "iteration":
                            iterations = field.get("configuration") or {}
                            options = iterations.get("iterations", []) + iterations.get("completedIterations", [])
                        else:
                            options = field.get("options", [])
                        if set(ids) - {o["id"] for o in options}:
                            raise RuntimeError("Unknown Project option or iteration")

    def values(self, item):
        page = item.get("fieldValues") or {}
        info = page.get("pageInfo") or {}
        rows = page.get("nodes")
        if info.get("hasNextPage") is True:
            rows = graphql_nodes(self.client, VALUES, {"id": item["id"]}, ("node", "fieldValues"),
                                 required=("__typename",), require_total=True)
            if page.get("totalCount") != len(rows):
                raise RuntimeError("Field count changed during pagination")
        elif info.get("hasNextPage") is not False or not isinstance(rows, list) or len(rows) != page.get("totalCount"):
            raise RuntimeError("Incomplete Project field values")
        result = {}
        for row in rows:
            if not row or not row.get("__typename"):
                raise RuntimeError("Missing field value")
            kind = row["__typename"].removeprefix("ProjectV2ItemField").removesuffix("Value")
            if kind not in READ_KEYS:
                continue  # Labels, assignees and repository metadata have no mapping.
            key = (row.get("field") or {}).get("id")
            value = row.get(READ_KEYS[kind])
            if not key or key in result or value is None:
                raise RuntimeError("Unknown or ambiguous field value")
            result[key] = value
        return result

    def items(self, project, content=None):
        rows = graphql_nodes(self.client, ONE if content else ALL, {"id": content or project},
                             ("node", "projectItems" if content else "items"), require_total=True)
        result = {}
        for item in rows:
            board = (item.get("project") or {}).get("id")
            if content and board and board != project:
                continue
            obj = item.get("content") or {}
            if obj.get("__typename") == "DraftIssue":
                continue
            node = obj.get("id")
            repo = (obj.get("repository") or {}).get("nameWithOwner")
            if (board != project or not node or not repo or node in result or (content and content != node)
                    or type(item.get("isArchived")) is not bool):
                raise RuntimeError("Incomplete or ambiguous Project membership")
            result[node] = {"id": item["id"], "repo": repo, "archived": item["isArchived"],
                            "values": self.values(item)}
        return result

    def add(self, target, node):
        def write():
            result = self.client.graphql("""mutation Add($input:AddProjectV2ItemByIdInput!) {
                addProjectV2ItemById(input:$input) { item { id } }
            }""", {"input": {"projectId": target, "contentId": node}})
            item_id = ((result.get("addProjectV2ItemById") or {}).get("item") or {}).get("id")
            if not item_id:
                raise AmbiguousResponse("Missing membership response")
            return item_id

        def read():
            item = self.items(target, node).get(node)
            return item["id"] if item and not item["archived"] else None

        try:
            return mutate_with_readback(write, read)
        except RuntimeError as exc:
            if "already" in str(exc).lower() and (found := read()):
                return found
            raise

    def assign(self, target, item, node, op):
        payload = {"projectId": target, "itemId": item, "fieldId": op["field"]}
        action = "clearProjectV2ItemFieldValue"
        if op["after"] is not None:
            action = "updateProjectV2ItemFieldValue"
            payload["value"] = {VALUE_KEYS[op["kind"]]: op["after"]}
        input_type = action[0].upper() + action[1:] + "Input"

        def write():
            query = "mutation Assign($input:" + input_type + "!) { " + action + "(input:$input) { projectV2Item { id } } }"
            result = self.client.graphql(query, {"input": payload})
            if ((result.get(action) or {}).get("projectV2Item") or {}).get("id") != item:
                raise AmbiguousResponse("Unexpected Project mutation response")
            return True

        def read():
            row = self.items(target, node).get(node)
            if row and row["id"] == item and row["values"].get(op["field"]) == op["after"]:
                return True
            return None

        mutate_with_readback(write, read)
