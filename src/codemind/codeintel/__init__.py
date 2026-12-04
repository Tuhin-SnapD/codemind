"""Language-aware code parsing and symbol extraction."""

from codemind.codeintel.other_languages import EXTENSIONS
from codemind.codeintel.other_languages import parse_source as parse_other_source
from codemind.codeintel.python import parse_python

SUPPORTED_EXTENSIONS = {".py": "python", **EXTENSIONS}


def parse_source(content: str, language: str):
    if language == "python":
        return parse_python(content)
    return parse_other_source(content, language)
