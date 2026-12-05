from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.tests.postgres_support import (  # noqa: E402
    PostgresBinariesUnavailable,
    PostgresTestCluster,
    PostgresTestSupportError,
)


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT.resolve()))
    except ValueError:
        return str(path.resolve())


def main() -> int:
    try:
        cluster = PostgresTestCluster.start()
    except PostgresBinariesUnavailable as exc:
        print("Resultado: PREFLIGHT_INDISPONIVEL")
        print(f"Classificacao: {exc.classification}")
        print(f"Artefatos: {_display_path(exc.execution_dir)}")
        print("Detalhes: consulte diagnostic.jsonl; nenhum segredo foi exibido.")
        return 2
    except PostgresTestSupportError as exc:
        print("Resultado: PREFLIGHT_FALHOU")
        print(f"Classificacao: {exc.classification}")
        print(f"Artefatos: {_display_path(exc.execution_dir)}")
        print("Detalhes: consulte diagnostic.jsonl e server.log.")
        return 1
    except Exception:
        print("Resultado: PREFLIGHT_FALHOU")
        print("Classificacao: CAUSE_NOT_ISOLATED")
        print("Detalhes: falha inesperada; informações sensíveis foram omitidas.")
        return 1

    try:
        cluster.stop()
    except PostgresTestSupportError as exc:
        print("Resultado: PREFLIGHT_FALHOU_NA_PARADA")
        print(f"Modo: {cluster.mode}")
        print(f"Classificacao: {exc.classification}")
        print(f"Artefatos: {_display_path(cluster.execution_dir)}")
        print("Dados temporarios preservados porque a parada nao foi confirmada.")
        return 1

    result = (
        "PREFLIGHT_OK_URL"
        if cluster.mode == "external_url"
        else "PREFLIGHT_OK_TEMPORARIO"
    )
    print(f"Resultado: {result}")
    print(f"Modo: {cluster.mode}")
    print(f"Artefatos: {_display_path(cluster.execution_dir)}")
    print(f"Diagnostico: {_display_path(cluster.diagnostic_path)}")
    if cluster.server_log_path is not None:
        print(f"Log do servidor: {_display_path(cluster.server_log_path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
