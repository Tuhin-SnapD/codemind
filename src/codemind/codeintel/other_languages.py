"""Tree-sitter adapters for JavaScript, TypeScript, Go, and Java."""

from tree_sitter import Node, Parser
from tree_sitter_language_pack import get_language

from codemind.codeintel.python import (
    ExtractedRelationship,
    ExtractedSymbol,
    ParseResult,
)

DECLARATION_KINDS = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "method_definition": "method",
    "method_signature": "method",
    "method_declaration": "method",
    "constructor_declaration": "method",
    "class_declaration": "class",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "class",
    "annotation_type_declaration": "interface",
    "type_alias_declaration": "type",
}
CALL_NODES = {
    "javascript": {"call_expression"},
    "typescript": {"call_expression"},
    "tsx": {"call_expression"},
    "go": {"call_expression"},
    "java": {"method_invocation"},
}
IMPORT_NODES = {
    "javascript": {"import_statement"},
    "typescript": {"import_statement"},
    "tsx": {"import_statement"},
    "go": {"import_spec"},
    "java": {"import_declaration"},
}
EXTENSIONS = {
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".java": "java",
}


def _text(node: Node | None, source: bytes) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _children(node: Node):
    return (child for child in node.children if child.is_named)


def _descendants(node: Node):
    yield node
    for child in _children(node):
        yield from _descendants(child)


def _declaration(node: Node, language: str) -> tuple[Node, str] | None:
    if node.type in DECLARATION_KINDS:
        return node, DECLARATION_KINDS[node.type]
    if node.type == "type_spec" and language == "go":
        type_node = node.child_by_field_name("type")
        kind = (
            "class"
            if type_node and type_node.type == "struct_type"
            else "interface"
            if type_node and type_node.type == "interface_type"
            else "type"
        )
        return node, kind
    if node.type == "variable_declarator" and language in {"javascript", "typescript", "tsx"}:
        value = node.child_by_field_name("value")
        if value and value.type == "class":
            return node, "class"
        if value and value.type in {"arrow_function", "function", "function_expression"}:
            return node, "function"
    return None


def _declaration_name(node: Node, language: str, source: bytes) -> str:
    name_node = node.child_by_field_name("name")
    if name_node is None and node.type == "type_spec" and language == "go":
        name_node = next(_children(node), None)
    return _text(name_node, source) or "<anonymous>"


def _go_receiver(node: Node, source: bytes) -> str:
    receiver = node.child_by_field_name("receiver")
    if receiver is None:
        return ""
    for child in _descendants(receiver):
        if child.type == "type_identifier":
            return _text(child, source)
    return ""


def _call_name(node: Node, language: str, source: bytes) -> str:
    field = "name" if language == "java" else "function"
    call = node.child_by_field_name(field)
    name = _text(call, source)
    return name.rsplit(".", 1)[-1]


def _relationship_targets(node: Node, language: str, source: bytes) -> list[tuple[str, str]]:
    if language in {"javascript", "typescript", "tsx"}:
        if node.type == "extends_clause":
            kind = "INHERITS"
        elif node.type == "implements_clause":
            kind = "IMPLEMENTS"
        elif node.type == "class_heritage" and not any(
            child.type in {"extends_clause", "implements_clause"} for child in _children(node)
        ):
            kind = "INHERITS"
        else:
            return []
    elif language == "java":
        if node.type == "superclass":
            kind = "INHERITS"
        elif node.type == "super_interfaces":
            kind = "IMPLEMENTS"
        else:
            return []
    else:
        return []

    if node.type in {"implements_clause", "super_interfaces"}:
        containers = [child for child in _descendants(node) if child.type in {"type_list"}]
        scope = containers or [node]
        candidates = [
            child
            for parent in scope
            for child in _children(parent)
            if child.type in {"identifier", "type_identifier"}
        ]
    else:
        candidates = [
            child for child in _children(node) if child.type in {"identifier", "type_identifier"}
        ]
        if node.type == "extends_clause":
            value = node.child_by_field_name("value")
            candidates = [value] if value is not None else candidates[:1]
    return [(kind, _text(candidate, source)) for candidate in candidates]


def parse_source(content: str, language: str) -> ParseResult:
    """Extract declarations and evidence-bearing relationships from one file."""
    source = content.encode("utf-8")
    tree = Parser(get_language(language)).parse(source)
    root = tree.root_node
    lines = content.splitlines()
    module_key = "module:<module>"
    symbols = [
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

    def visit(node: Node, scopes: tuple[str, ...], owner_key: str) -> None:
        declaration = _declaration(node, language)
        if declaration:
            source_node, kind = declaration
            name = _declaration_name(source_node, language, source)
            receiver = _go_receiver(source_node, source) if language == "go" else ""
            qualified = ".".join((*scopes, name))
            if receiver:
                qualified = f"{receiver}.{name}"
                kind = "method"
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
            for child in _children(source_node):
                visit(child, (*scopes, name), stable_key)
            return

        if node.type in IMPORT_NODES[language]:
            relationships.append(
                ExtractedRelationship(
                    source_key=owner_key,
                    target_name=None,
                    kind="IMPORTS",
                    confidence="parser_confirmed",
                    start_line=node.start_point.row + 1,
                    end_line=node.end_point.row + 1,
                    evidence=_text(node, source),
                )
            )
            return

        for kind, target_name in _relationship_targets(node, language, source):
            relationships.append(
                ExtractedRelationship(
                    source_key=owner_key,
                    target_name=target_name,
                    kind=kind,
                    confidence="parser_confirmed",
                    start_line=node.start_point.row + 1,
                    end_line=node.end_point.row + 1,
                    evidence=_text(node, source),
                )
            )

        if node.type in CALL_NODES[language]:
            name = _call_name(node, language, source)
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

        for child in _children(node):
            visit(child, scopes, owner_key)

    for child in _children(root):
        visit(child, (), module_key)

    resolved: list[ExtractedRelationship] = []
    for edge in relationships:
        if edge.target_name and edge.kind in {"CALLS", "INHERITS", "IMPLEMENTS"}:
            candidates = declaration_names.get(edge.target_name, [])
            if len(candidates) == 1:
                edge = ExtractedRelationship(
                    source_key=edge.source_key,
                    target_name=candidates[0],
                    kind=edge.kind,
                    confidence="same_file_unique",
                    start_line=edge.start_line,
                    end_line=edge.end_line,
                    evidence=edge.evidence,
                )
        resolved.append(edge)

    return ParseResult(tuple(symbols), tuple(resolved), root.has_error)
