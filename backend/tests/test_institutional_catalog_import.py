import hashlib
from pathlib import Path

from backend.app.services.institutional_catalog_import import ExistingCourse, plan_institutional_catalog


HEADER = "IDCURSO,NOMEDIPLOMA,MODALIDADE,LOCALIDADE,IDLOCALIDADEPRINCIPAL,GRAU,GRAU_IDGRAU,STATUS,IDTURNO,TURNO,DATAVIGENCIA,DURACAO,TITULACAO,RECONHECIMENTO,ATOADMINISTRATIVO,DATARECONHECIMENTO,DATADIARIOOFICIAL,UNIDADE_IDUNIDADE,IDORGAO,DESCRICAO,SIGLA,CODIGOEMEC\n"
SOURCE = Path(__file__).parent / "fixtures" / "institutional_catalog_courses.csv"


def test_synthetic_institutional_fixture_is_deterministic_and_aggregates_offers() -> None:
    first = plan_institutional_catalog(SOURCE, ())
    second = plan_institutional_catalog(SOURCE, ())
    assert first == second
    assert first["source"]["sha256"] == hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    assert first["source"]["records"] == 4
    assert len(first["courses"]) == 3
    assert first["summary"] == {"equivalent": 0, "associate": 0, "create": 3, "conflict": 0, "rejected": 0}
    aggregate = next(course for course in first["courses"] if course["institutional_id"] == "100")
    assert len(aggregate["source_offers"]) == 2


def test_existing_institutional_mapping_is_idempotent_and_name_is_not_identity(tmp_path: Path) -> None:
    source = tmp_path / "courses.csv"
    source.write_text(HEADER + "10,Curso A,Presencial,Niteroi,1,Bacharelado,1,Ativo,1,Noite,01/01/2025,8,Bacharel,Reconhecido,Ato,01/01/2025,01/01/2025,1,1,Curso A,A,1\n", encoding="utf-8")
    manifest = plan_institutional_catalog(source, [ExistingCourse("course-a", "Outro nome", "LEGACY", "10")])
    assert manifest["summary"]["equivalent"] == 1
    assert manifest["courses"][0]["existing_course_id"] == "course-a"
    no_mapping = plan_institutional_catalog(source, [ExistingCourse("course-a", "Curso A", "LEGACY")])
    assert no_mapping["summary"]["create"] == 1


def test_explicit_association_preserves_existing_course_without_name_matching(tmp_path: Path) -> None:
    source = tmp_path / "courses.csv"
    source.write_text(HEADER + "10,Curso A,Presencial,Niteroi,1,Bacharelado,1,Ativo,1,Noite,01/01/2025,8,Bacharel,Reconhecido,Ato,01/01/2025,01/01/2025,1,1,Curso A,A,1\n", encoding="utf-8")
    plan = plan_institutional_catalog(source, [ExistingCourse("manual-course", "Nome manual", "MANUAL")], explicit_associations={"10": "manual-course"})
    assert plan["summary"]["associate"] == 1
    assert plan["courses"][0]["existing_course_id"] == "manual-course"


def test_same_name_different_institutional_ids_remain_distinct(tmp_path: Path) -> None:
    source = tmp_path / "courses.csv"
    rows = (
        "10,Curso igual,Presencial,Niteroi,1,Bacharelado,1,Ativo,1,Noite,01/01/2025,8,Bacharel,Reconhecido,Ato,01/01/2025,01/01/2025,1,1,Curso igual,A,1\n"
        "11,Curso igual,Presencial,Niteroi,1,Bacharelado,1,Ativo,1,Noite,01/01/2025,8,Bacharel,Reconhecido,Ato,01/01/2025,01/01/2025,1,1,Curso igual,A,2\n"
    )
    source.write_text(HEADER + rows, encoding="utf-8")
    plan = plan_institutional_catalog(source, ())
    assert plan["summary"]["create"] == 2
    assert {item["institutional_id"] for item in plan["courses"]} == {"10", "11"}
