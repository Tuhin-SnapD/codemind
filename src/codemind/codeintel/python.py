from dataclasses import dataclass

from tree_sitter import Node, Parser
from tree_sitter_language_pack import get_language


@dataclass(frozen=True)
class ExtractedSymbol:
    stable_key: str
    name: str
    qualified_name: str
    kind: str
    start_line: int
    end_line: int
    source: str


@dataclass(frozen=True)
class ExtractedRelationship:
    source_key: str
    target_name: str | None
    kind: str
    confidence: str
    start_line: int
    end_line: int
    evidence: str


@dataclass(frozen=True)
class ParseResult:
    symbols: tuple[ExtractedSymbol, ...]
    relationships: tuple[ExtractedRelationship, ...]
    has_errors: bool


def _text(node: Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _named_children(node: Node):
    return (child for child in node.children if child.is_named)


def _definition(node: Node) -> Node | None:
    if node.type in {"function_definition", "class_definition"}:
        return node
    if node.type == "decorated_definition":
        for child in _named_children(node):
            if child.type in {"function_definition", "class_definition"}:
                return child
    return None


def _call_name(node: Node, source: bytes) -> str:
    function = node.child_by_field_name("function")
    if function is None:
        return ""
    if function.type == "identifier":
        return _text(function, source)
    if function.type == "attribute":
        attr = function.child_by_field_name("attribute")
        return _text(attr, source) if attr else _text(function, source).rsplit(".", 1)[-1]
    return _text(function, source).rsplit(".", 1)[-1]


def parse_python(content: str) -> ParseResult:
    """Extract Python declarations and syntactic import/call relationships.

    Call targets are resolved only when there is one same-file declaration with
    that name. Imports and unresolved or ambiguous calls remain evidence-bearing
    edges without a target symbol.
    """
    source = content.encode("utf-8")
    tree = Parser(get_language("python")).parse(source)
    root = tree.root_node
    lines = content.splitlines()
    module_key = "module:<module>"
    symbols: list[ExtractedSymbol] = [
        ExtractedSymbol(
            stable_key=module_key,
            name="<module>",
            qualified_name="<module>",
            kind="module",
            start_line=1,
            end_line=max(1, len(lines)),
            source=content,
        )
    ]
    relationships: list[ExtractedRelationship] = []
    declaration_names: dict[str, list[str]] = {}
    seen_stable_keys = {module_key}

    def visit(node: Node, scopes: tuple[str, ...], owner_key: str, in_class: bool) -> None:
        definition = _definition(node)
        if definition is not None:
            source_node = node if node.type == "decorated_definition" else definition
            name_node = definition.child_by_field_name("name")
            name = _text(name_node, source) if name_node else "<anonymous>"
            qualified = ".".join((*scopes, name))
            if definition.type == "class_definition":
                kind = "class"
            elif in_class:
                kind = "method"
            else:
                kind = "function"
            stable_key = f"{kind}:{qualified}"
            if stable_key in seen_stable_keys:
                stable_key = f"{stable_key}@line:{source_node.start_point.row + 1}"
            seen_stable_keys.add(stable_key)
            symbols.append(
                ExtractedSymbol(
                    stable_key=stable_key,
                    name=name,
                    qualified_name=qualified,
                    kind=kind,
                    start_line=source_node.start_point.row + 1,
                    end_line=source_node.end_point.row + 1,
                    source=_text(source_node, source),
                )
            )
            declaration_names.setdefault(name, []).append(stable_key)
            for child in _named_children(definition):
                visit(child, (*scopes, name), stable_key, in_class=kind == "class")
            return

        if node.type in {"import_statement", "import_from_statement"}:
            evidence = _text(node, source)
            relationships.append(
                ExtractedRelationship(
                    source_key=owner_key,
                    target_name=None,
                    kind="IMPORTS",
                    confidence="parser_confirmed",
                    start_line=node.start_point.row + 1,
                    end_line=node.end_point.row + 1,
                    evidence=evidence,
                )
            )
            return

        if node.type == "call":
            name = _call_name(node, source)
            if name:
                relationships.append(
                    ExtractedRelationship(
                        source_key=owner_key,
                        target_name=name,
                        kind="CALLS",
                        confidence="unresolved",
                        start_line=node.start_point.row + 1,
                        end_line=node.end_point.row + 1,
                        evidence=_text(node, source),
                    )
                )

        for child in _named_children(node):
            visit(child, scopes, owner_key, in_class)

    for child in _named_children(root):
        visit(child, (), module_key, in_class=False)

    # Resolve simple same-file calls only when the name identifies one declaration.
    resolved_relationships: list[ExtractedRelationship] = []
    for relationship in relationships:
        if relationship.kind == "CALLS" and relationship.target_name:
            candidates = declaration_names.get(relationship.target_name, [])
            if len(candidates) == 1:
                relationship = ExtractedRelationship(
                    source_key=relationship.source_key,
                    target_name=candidates[0],
                    kind=relationship.kind,
                    confidence="same_file_unique",
                    start_line=relationship.start_line,
                    end_line=relationship.end_line,
                    evidence=relationship.evidence,
                )
        resolved_relationships.append(relationship)

    return ParseResult(tuple(symbols), tuple(resolved_relationships), root.has_error)
