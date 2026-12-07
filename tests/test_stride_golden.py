"""Os relatórios de referência do STRIDE (tests/fixtures/stride_golden) continuam a ser o que o motor Python dá.

São a prova de equivalência do motor em TypeScript: se este teste falhar, voltar a gerá-los com scripts/export_stride_golden.py e
copiá-los para o frontend.
"""
import json
from pathlib import Path

import pytest

from scripts.export_stride_golden import DEFAULT, expected_for

CASES= sorted(DEFAULT.glob("*.input.json"))


def test_there_are_golden_cases():
    assert len(CASES) >= 3


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.name.removesuffix(".input.json"))
def test_engine_matches_golden_report(path: Path):
    expected= json.loads(path.with_name(path.name.replace(".input.json", ".expected.json")).read_text(encoding="utf8"))
    assert expected_for(json.loads(path.read_text(encoding="utf8"))) == expected
