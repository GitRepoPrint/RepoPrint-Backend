"""Gera os relatórios de referência do STRIDE: o que o motor Python responde para DFDs reais.

Servem de prova de que o motor em TypeScript (frontend, src/stride/engine) faz o mesmo: o teste de lá corre o motor sobre cada
`<nome>.input.json` e exige os mesmos findings que estão em `<nome>.expected.json`. O teste tests/test_stride_golden.py garante que estes
ficheiros continuam a corresponder ao motor Python enquanto ele existir.

Os `*.input.json` foram exportados com o código do frontend (branch linddun-serverless), a partir dos fixtures reais de
src/lib/dfd/__fixtures__, tal como o navegador os dá ao motor:

    voting-combined  analyzable(combineGraphs(buildOverview(voting-files), voting-detail))   o caso normal (scope "code")
    voting-overview  analyzable(buildOverview(voting-files))                                  só a configuração (scope "configuration")
    flask-detail     flask-detail tal como o backend o dá, sem filtro: exercita o filtro de auxiliares do próprio motor

Voltar a correr sempre que o motor ou o catálogo mudarem (e copiar a pasta para o frontend):

    uv run python scripts/export_stride_golden.py [pasta]          (por omissão tests/fixtures/stride_golden)
"""
import json
import sys
from pathlib import Path

ROOT= Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.engines.stride import StrideEngine  # noqa: E402

DEFAULT= ROOT / "tests" / "fixtures" / "stride_golden"


def expected_for(graph: dict) -> dict:
    """O relatório do motor com as opções por omissão (filtro de auxiliares e recomendações ligados)."""
    return StrideEngine().analyze(graph)


def main(folder: Path) -> None:
    inputs= sorted(folder.glob("*.input.json"))
    if not inputs:
        sys.exit(f"Nenhum *.input.json em {folder}")
    for path in inputs:
        report= expected_for(json.loads(path.read_text(encoding="utf8")))
        target= path.with_name(path.name.replace(".input.json", ".expected.json"))
        target.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
        print(f"{target.name}: {report['total_findings']} findings")


if __name__ == "__main__":
    if len(sys.argv) > 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]) if len(sys.argv) == 2 else DEFAULT)
