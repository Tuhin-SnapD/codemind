from codemind.codeintel.python import parse_python


def test_extracts_nested_definitions_and_resolves_unique_same_file_call():
    result = parse_python(
        """class PaymentService:
    def process(self, amount):
        return validate(amount)

def validate(value):
    return value > 0
"""
    )

    symbols = {symbol.qualified_name: symbol for symbol in result.symbols}
    assert symbols["PaymentService"].kind == "class"
    assert symbols["PaymentService.process"].kind == "method"
    assert symbols["validate"].start_line == 5
    call = next(edge for edge in result.relationships if edge.kind == "CALLS")
    assert call.target_name == "function:validate"
    assert call.confidence == "same_file_unique"
    assert call.start_line == 3


def test_recovers_symbols_from_syntactically_incomplete_file():
    result = parse_python("def usable():\n    return 1\n\ndef broken(:\n")

    assert result.has_errors
    assert any(symbol.name == "usable" for symbol in result.symbols)


def test_records_imports_and_module_level_call_provenance():
    result = parse_python("import json\njson.loads('{}')\n")

    assert [edge.kind for edge in result.relationships] == ["IMPORTS", "CALLS"]
    assert result.relationships[0].evidence == "import json"
    assert result.relationships[1].confidence == "unresolved"


def test_distinguishes_redefined_symbols_by_source_location():
    result = parse_python("def configure():\n    return 1\n\ndef configure():\n    return 2\n")

    configure = [symbol for symbol in result.symbols if symbol.name == "configure"]
    assert len(configure) == 2
    assert configure[0].stable_key != configure[1].stable_key


def test_lowercase_class_owns_methods():
    result = parse_python("class payment_service:\n    def process(self): pass\n")

    assert result.symbols[-1].stable_key == "method:payment_service.process"


def test_local_function_in_method_keeps_qualified_name_and_call_target():
    result = parse_python(
        """class Service:
    def run(self):
        def helper(): pass
        return helper()
"""
    )

    helper = result.symbols[-1]
    assert helper.stable_key == "function:Service.run.helper"
    assert result.relationships[0].target_name == helper.stable_key


def test_nested_class_owns_decorated_method_inside_conditional():
    result = parse_python(
        """def factory():
    class outer:
        class inner:
            if enabled:
                @staticmethod
                def build(): pass
"""
    )

    assert result.symbols[-1].stable_key == "method:factory.outer.inner.build"
