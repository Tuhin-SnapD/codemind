from textwrap import dedent

import pytest

from codemind.codeintel import SUPPORTED_EXTENSIONS, parse_source

LANGUAGE_FIXTURES = [
    (
        ".js",
        "javascript",
        dedent(
            """\
            import { helper } from "./helper";
            class Service { run(){ helper(); } }
            function helper() {}
            """
        ),
        {"Service": "class", "Service.run": "method", "helper": "function"},
        {"IMPORTS", "CALLS"},
    ),
    (
        ".ts",
        "typescript",
        dedent(
            """\
            interface Handler { handle(): void }
            class Service implements Handler { handle(){ task(); } }
            function task(): void {}
            """
        ),
        {
            "Handler": "interface",
            "Service": "class",
            "Service.handle": "method",
            "task": "function",
        },
        {"IMPLEMENTS", "CALLS"},
    ),
    (
        ".go",
        "go",
        dedent(
            """\
            package app
            import "fmt"
            type Service struct{}
            func (s Service) Run(){ helper() }
            func helper(){}
            """
        ),
        {"Service": "class", "Service.Run": "method", "helper": "function"},
        {"IMPORTS", "CALLS"},
    ),
    (
        ".java",
        "java",
        dedent(
            """\
            package demo;
            import java.util.List;
            interface Handler { void handle(); }
            class Service implements Handler {
                public void handle(){ helper(); }
                void helper(){}
            }
            """
        ),
        {
            "Handler": "interface",
            "Service": "class",
            "Service.handle": "method",
            "Service.helper": "method",
        },
        {"IMPORTS", "IMPLEMENTS", "CALLS"},
    ),
]


@pytest.mark.parametrize(
    ("extension", "language", "source", "symbols_expected", "edge_kinds"),
    LANGUAGE_FIXTURES,
)
def test_language_adapter_extracts_symbols_and_relationship_evidence(
    extension, language, source, symbols_expected, edge_kinds
):
    assert SUPPORTED_EXTENSIONS[extension] == language
    result = parse_source(source, language)

    symbols = {symbol.qualified_name: symbol.kind for symbol in result.symbols}
    assert not result.has_errors
    for name, kind in symbols_expected.items():
        assert symbols[name] == kind
    assert edge_kinds.issubset({edge.kind for edge in result.relationships})
    assert all(edge.start_line >= 1 and edge.evidence for edge in result.relationships)


@pytest.mark.parametrize(
    ("language", "source", "expected"),
    [
        ("typescript", "enum Color { Red }", {"Color": "enum"}),
        ("typescript", "type Label = string;", {"Label": "type"}),
        ("java", "enum Count { ONE }", {"Count": "enum"}),
        ("java", "record Pair(int x, int y) {}", {"Pair": "class"}),
        ("java", "@interface Marker {}", {"Marker": "interface"}),
        (
            "typescript",
            "class Widget { constructor() {} }",
            {"Widget": "class", "Widget.constructor": "method"},
        ),
        (
            "typescript",
            "interface Store { get(): string; }",
            {"Store": "interface", "Store.get": "method"},
        ),
        ("javascript", "const increment = x => x + 1;", {"increment": "function"}),
        ("javascript", "const S = class { m() {} };", {"S": "class", "S.m": "method"}),
        ("go", "package app\ntype Reader interface { Read() int }\n", {"Reader": "interface"}),
    ],
)
def test_declaration_kinds_without_inheritance(language, source, expected):
    result = parse_source(source, language)

    assert not result.has_errors
    symbols = {symbol.qualified_name: symbol for symbol in result.symbols}
    for qualified_name, kind in expected.items():
        symbol = symbols[qualified_name]
        assert symbol.name == qualified_name.split(".")[-1]
        assert symbol.kind == kind
        assert symbol.stable_key == f"{kind}:{qualified_name}"
    assert not {"INHERITS", "IMPLEMENTS"}.intersection(edge.kind for edge in result.relationships)


def test_tsx_extension_uses_typescript_jsx_grammar():
    result = parse_source("export function Component(){ return <div/> }", "tsx")

    assert not result.has_errors
    assert any(
        symbol.name == "Component" and symbol.kind == "function" for symbol in result.symbols
    )


def test_typescript_records_all_local_base_and_implemented_types():
    source = dedent(
        """\
        class Parent {}
        interface Readable {}
        interface Writable {}
        class Child extends Parent implements Readable, Writable {}
        """
    )
    result = parse_source(source, "typescript")

    child_key = next(symbol.stable_key for symbol in result.symbols if symbol.name == "Child")
    edges = {edge.kind: [] for edge in result.relationships if edge.source_key == child_key}
    for edge in result.relationships:
        if edge.source_key == child_key:
            edges[edge.kind].append(edge.target_name)
    assert edges["INHERITS"] == ["class:Parent"]
    assert set(edges["IMPLEMENTS"]) == {"interface:Readable", "interface:Writable"}
