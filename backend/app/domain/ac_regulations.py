from __future__ import annotations

from dataclasses import dataclass


OLD_GRADE_ID = "grade-ciencia-computacao-v0"
NEW_GRADE_ID = "grade-ciencia-computacao-2023"
COURSE_ID = "curso-ciencia-computacao"


@dataclass(frozen=True, slots=True)
class ACRegulatoryItem:
    grade_id: str
    item: int
    title: str
    description: str
    calculation_unit: str
    hours_per_unit: int | None = None
    semester_limit: int | None = None
    variants: tuple[tuple[str, int], ...] = ()

    @property
    def category_id(self) -> str:
        prefix = "AC_ANTIGA" if self.grade_id == OLD_GRADE_ID else "AC_NOVA"
        return f"{prefix}_{self.item:02d}"

    @property
    def diversity_key(self) -> str:
        return self.category_id

    @property
    def requires_unit_count(self) -> bool:
        return self.hours_per_unit is not None

    @property
    def rule_text(self) -> str:
        parts: list[str] = []
        if self.hours_per_unit is not None:
            parts.append(f"{self.hours_per_unit}h por {self.calculation_unit}")
        if self.variants:
            parts.append(
                "; ".join(f"{name}: até {hours}h/semestre" for name, hours in self.variants)
            )
        elif self.semester_limit is not None:
            parts.append(f"até {self.semester_limit}h/semestre")
        return "; ".join(parts) if parts else "Carga definida na análise docente"


def _item(
    grade_id: str,
    item: int,
    title: str,
    description: str,
    *,
    calculation_unit: str = "hora documentada",
    hours_per_unit: int | None = None,
    semester_limit: int | None = None,
    variants: tuple[tuple[str, int], ...] = (),
) -> ACRegulatoryItem:
    return ACRegulatoryItem(
        grade_id=grade_id,
        item=item,
        title=title,
        description=description,
        calculation_unit=calculation_unit,
        hours_per_unit=hours_per_unit,
        semester_limit=semester_limit,
        variants=variants,
    )


OLD_AC_ITEMS: tuple[ACRegulatoryItem, ...] = (
    _item(OLD_GRADE_ID, 1, "Eventos científicos da área do curso", "Conferências, simpósios, congressos, seminários e fóruns da área específica.", variants=(("Palestrante/apresentador", 16), ("Ouvinte", 4))),
    _item(OLD_GRADE_ID, 2, "Eventos científicos de outras áreas", "Conferências, simpósios, congressos, seminários e fóruns de outras áreas.", semester_limit=4),
    _item(OLD_GRADE_ID, 3, "Cursos e programas da área do curso", "Atualização, aperfeiçoamento, programas e cursos de extensão universitária da área específica.", semester_limit=8),
    _item(OLD_GRADE_ID, 4, "Cursos e programas de outras áreas", "Atualização, aperfeiçoamento, programas e cursos de extensão universitária de outras áreas.", semester_limit=8),
    _item(OLD_GRADE_ID, 5, "Apresentações públicas de trabalhos científicos", "Presença em defesas e apresentações públicas de trabalhos científicos da área.", calculation_unit="defesa", hours_per_unit=1, semester_limit=5),
    _item(OLD_GRADE_ID, 6, "Monitoria em disciplina do curso", "Exercício de monitoria em disciplinas do curso.", semester_limit=16),
    _item(OLD_GRADE_ID, 7, "Projetos de iniciação ou extensão", "Iniciação científica, tecnológica, de inovação ou extensão, sem aproveitamento como estágio curricular.", semester_limit=16),
    _item(OLD_GRADE_ID, 8, "Cursos livres de idiomas e informática", "Cursos livres de idiomas e informática.", semester_limit=4),
    _item(OLD_GRADE_ID, 9, "Atividades voluntárias da área", "Atividade voluntária da área, inclusive entidades acadêmicas e organização de eventos.", semester_limit=16),
    _item(OLD_GRADE_ID, 10, "Estágio não aproveitado como disciplina", "Estágio que não tenha sido aproveitado como disciplina.", semester_limit=4),
    _item(OLD_GRADE_ID, 11, "Publicação científica", "Publicação em periódico, livro ou capítulo, como autor ou coautor.", calculation_unit="publicação", hours_per_unit=16),
    _item(OLD_GRADE_ID, 12, "Premiação ou participação em competição acadêmica", "Premiação de trabalho acadêmico ou competição na área do curso.", calculation_unit="premiação/participação", hours_per_unit=16),
    _item(OLD_GRADE_ID, 13, "Representação da UFF", "Representação da UFF em atividades culturais, desportivas ou tecnológicas.", variants=(("Cultural/desportiva", 4), ("Tecnológica", 8))),
    _item(OLD_GRADE_ID, 14, "Certificações da área do curso", "Certificações na área específica do curso.", semester_limit=8),
    _item(OLD_GRADE_ID, 15, "Conselho de professores e alunos", "Participação no conselho de professores e alunos.", semester_limit=8),
    _item(OLD_GRADE_ID, 16, "Grupo de estudos supervisionado", "Grupo de estudos da área supervisionado por professor.", semester_limit=8),
    _item(OLD_GRADE_ID, 17, "Disciplina eletiva", "Disciplina de outro curso/departamento não computada como optativa.", calculation_unit="disciplina", hours_per_unit=4),
)


NEW_AC_ITEMS: tuple[ACRegulatoryItem, ...] = (
    _item(NEW_GRADE_ID, 1, "Eventos científicos da área do curso — ouvinte", "Participação como ouvinte em eventos científicos da área específica.", semester_limit=4),
    _item(NEW_GRADE_ID, 2, "Eventos científicos de outras áreas", "Participação em eventos científicos de outras áreas.", semester_limit=4),
    _item(NEW_GRADE_ID, 3, "Cursos da área do curso", "Cursos de atualização e aperfeiçoamento da área específica.", semester_limit=8),
    _item(NEW_GRADE_ID, 4, "Cursos de outras áreas", "Cursos de atualização e aperfeiçoamento de outras áreas.", semester_limit=8),
    _item(NEW_GRADE_ID, 5, "Apresentações públicas de trabalhos científicos", "Presença em defesas e apresentações públicas de trabalhos científicos da área.", calculation_unit="defesa", hours_per_unit=1, semester_limit=5),
    _item(NEW_GRADE_ID, 6, "Monitoria em disciplina do curso", "Exercício de monitoria em disciplinas do curso.", semester_limit=16),
    _item(NEW_GRADE_ID, 7, "Projetos de iniciação", "Iniciação científica, tecnológica ou de inovação, sem aproveitamento como estágio curricular.", semester_limit=16),
    _item(NEW_GRADE_ID, 8, "Cursos livres de idiomas e informática", "Cursos livres de idiomas e informática.", semester_limit=4),
    _item(NEW_GRADE_ID, 9, "Atividades voluntárias internas à UFF", "Atividade voluntária interna à UFF relacionada à área específica.", semester_limit=16),
    _item(NEW_GRADE_ID, 10, "Estágio não obrigatório", "Realização de estágio não obrigatório.", semester_limit=16),
    _item(NEW_GRADE_ID, 11, "Publicação científica", "Publicação em periódico, livro ou capítulo, como autor ou coautor.", calculation_unit="publicação", hours_per_unit=16),
    _item(NEW_GRADE_ID, 12, "Premiação ou participação em competição acadêmica", "Premiação de trabalho acadêmico ou competição na área do curso.", calculation_unit="premiação/participação", hours_per_unit=16),
    _item(NEW_GRADE_ID, 13, "Representação da UFF", "Representação da UFF em atividades desportivas ou tecnológicas.", variants=(("Desportiva", 4), ("Tecnológica", 8))),
    _item(NEW_GRADE_ID, 14, "Certificações da área do curso", "Certificações na área específica do curso.", semester_limit=8),
    _item(NEW_GRADE_ID, 15, "Conselho de professores e alunos", "Participação no conselho de professores e alunos.", semester_limit=8),
    _item(NEW_GRADE_ID, 16, "Grupo de estudos supervisionado", "Grupo de estudos da área supervisionado por professor.", semester_limit=8),
    _item(NEW_GRADE_ID, 17, "Disciplina eletiva", "Disciplina de outro curso/departamento não computada como optativa.", calculation_unit="disciplina", hours_per_unit=4),
)


AC_ITEMS = OLD_AC_ITEMS + NEW_AC_ITEMS
AC_ITEMS_BY_CATEGORY = {item.category_id: item for item in AC_ITEMS}


def items_for_grade(grade_id: str) -> tuple[ACRegulatoryItem, ...]:
    return tuple(item for item in AC_ITEMS if item.grade_id == grade_id)


def grade_for_admission_year(admission_year: int) -> str:
    return OLD_GRADE_ID if admission_year < 2023 else NEW_GRADE_ID


def calculate_potential_hours(
    item: ACRegulatoryItem,
    *,
    documented_hours: int,
    unit_count: int | None,
    subtype: str | None,
    consumed_in_semester: int = 0,
) -> int | None:
    if documented_hours < 1 or consumed_in_semester < 0:
        raise ValueError("As cargas usadas no cálculo devem ser válidas.")
    if item.requires_unit_count:
        if unit_count is None or unit_count < 1:
            return None
        potential = item.hours_per_unit * unit_count
    else:
        potential = documented_hours
    semester_limit = item.semester_limit
    if item.variants:
        variant_limits = dict(item.variants)
        for name, hours in item.variants:
            variant_limits[name.upper().replace("/", "_").replace(" ", "_")] = hours
        semester_limit = variant_limits.get(subtype or "")
        if semester_limit is None:
            return None
    if semester_limit is not None:
        potential = min(potential, max(semester_limit - consumed_in_semester, 0))
    return min(potential, documented_hours)
