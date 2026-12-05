"use client";

import { FormEvent, useEffect, useMemo, useState } from "react";

type AcademicStatus = "ATIVO" | "TRANCADO" | "FORMADO" | "CANCELADO";

type GradeOption = {
  grade_id: string;
  name: string;
  active: boolean;
  admission_year_start: number | null;
  admission_year_end: number | null;
};

type CourseOption = {
  course_id: string;
  name: string;
  code: string;
  active: boolean;
  grades: GradeOption[];
};

type AcademicProfile = {
  course_id: string;
  course_name: string;
  grade_id: string;
  grade_name: string;
  enrollment: string;
  current_period: number;
  academic_status: AcademicStatus;
  admission_year: number;
};

type CurricularProgress = {
  nature: "AC";
  required_hours: number;
  computed_hours: number;
  missing_hours: number;
  mandatory: boolean;
};

type CurricularContext = {
  status:
    | "SEM_PERFIL_ACADEMICO"
    | "SEM_REGRA_CURRICULAR"
    | "SEM_PROGRESSO"
    | "COM_PROGRESSO";
  course_id: string | null;
  course_name: string | null;
  grade_id: string | null;
  grade_name: string | null;
  admission_year: number | null;
  current_period: number | null;
  academic_status: AcademicStatus | null;
  requires_ac: boolean;
  ac_required_hours: number;
  ac_computed_hours: number;
  ac_missing_hours: number;
  progress: CurricularProgress[];
};

const curricularStatusMessages: Record<CurricularContext["status"], string> = {
  SEM_PERFIL_ACADEMICO:
    "Complete seu perfil acadêmico para que o sistema identifique curso, grade e exigências curriculares.",
  SEM_REGRA_CURRICULAR:
    "Ainda não há regra de Atividades Complementares cadastrada para sua grade.",
  SEM_PROGRESSO:
    "As exigências curriculares já podem ser exibidas, mas ainda não há certificados ou validações reais para computar progresso.",
  COM_PROGRESSO:
    "Há progresso curricular computado com dados reais disponíveis para esta etapa.",
};

type Feedback = {
  kind: "success" | "error";
  message: string;
} | null;

const academicStatusOptions: Array<{ value: AcademicStatus; label: string }> = [
  { value: "ATIVO", label: "Ativo" },
  { value: "TRANCADO", label: "Trancado" },
  { value: "FORMADO", label: "Formado" },
  { value: "CANCELADO", label: "Cancelado" },
];

function describeRequirement(label: "AC", required: number, computed: number, missing: number) {
  return `${label}: ${required}h exigidas, ${computed}h cumpridas no contexto atual e ${missing}h faltantes.`;
}

function buildContextualOrientation(curricularContext: CurricularContext | null) {
  if (!curricularContext) {
    return {
      title: "Orientação pelo contexto acadêmico",
      items: [
        "Carregando seu contexto curricular para indicar as exigências mínimas disponíveis.",
        "Enquanto isso, considere a orientação geral do processo e mantenha seus certificados organizados.",
      ],
    };
  }

  if (curricularContext.status === "SEM_PERFIL_ACADEMICO") {
    return {
      title: "Orientação pelo contexto acadêmico",
      items: [
        "Preencha curso, grade e ano de ingresso para que o SGI reconheça sua trajetória acadêmica.",
        "Depois disso, o SGI aplicará a tabela de Atividades Complementares correspondente ao seu ingresso.",
      ],
    };
  }

  if (curricularContext.status === "SEM_REGRA_CURRICULAR") {
    return {
      title: "Orientação pelo contexto acadêmico",
      items: [
        "Seu perfil acadêmico já aponta uma grade, mas ainda não há regra curricular mínima cadastrada para ela.",
        "Neste estado, o sistema não inventa exigências nem simula horas faltantes.",
      ],
    };
  }

  const items = [
    "AC corresponde às Atividades Complementares exigidas pela sua trajetória acadêmica.",
  ];

  if (curricularContext.requires_ac) {
    items.push(
      describeRequirement(
        "AC",
        curricularContext.ac_required_hours,
        curricularContext.ac_computed_hours,
        curricularContext.ac_missing_hours,
      ),
    );
  } else {
    items.push("A regra mínima disponível não marca AC como exigência para sua grade.");
  }

  items.push(
    "Os valores cumpridos vêm apenas do contexto curricular já disponível; esta tela não cria cálculo completo nem submissão de certificado.",
  );

  return {
    title: "Orientação pelo contexto acadêmico",
    items,
  };
}

function readErrorMessage(payload: unknown): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }

  return "Não foi possível salvar o perfil acadêmico.";
}

export function AcademicProfileForm() {
  const [courses, setCourses] = useState<CourseOption[]>([]);
  const [profile, setProfile] = useState<AcademicProfile | null>(null);
  const [curricularContext, setCurricularContext] =
    useState<CurricularContext | null>(null);
  const [courseId, setCourseId] = useState("");
  const [gradeId, setGradeId] = useState("");
  const [enrollment, setEnrollment] = useState("");
  const [currentPeriod, setCurrentPeriod] = useState("");
  const [academicStatus, setAcademicStatus] = useState<AcademicStatus>("ATIVO");
  const [admissionYear, setAdmissionYear] = useState("");
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const availableGrades = useMemo(() => {
    const grades = courses.find((course) => course.course_id === courseId)?.grades ?? [];
    const year = Number(admissionYear);
    if (!Number.isInteger(year)) return grades;
    return grades.filter(
      (grade) =>
        (grade.admission_year_start == null || year >= grade.admission_year_start) &&
        (grade.admission_year_end == null || year <= grade.admission_year_end),
    );
  }, [admissionYear, courseId, courses]);

  const contextualOrientation = useMemo(
    () => buildContextualOrientation(curricularContext),
    [curricularContext],
  );

  useEffect(() => {
    let isMounted = true;

    async function loadAcademicData() {
      setIsLoading(true);
      setFeedback(null);

      try {
        const [coursesResponse, profileResponse, contextResponse] = await Promise.all([
          fetch("/sgi/api/academic/courses", { cache: "no-store" }),
          fetch("/sgi/api/academic/profile", { cache: "no-store" }),
          fetch("/sgi/api/academic/curricular-context", { cache: "no-store" }),
        ]);

        const coursesPayload = await coursesResponse.json().catch(() => null);
        if (!coursesResponse.ok || !Array.isArray(coursesPayload)) {
          throw new Error(readErrorMessage(coursesPayload));
        }

        if (!isMounted) {
          return;
        }

        setCourses(coursesPayload);

        const contextPayload = await contextResponse.json().catch(() => null);
        if (!contextResponse.ok) {
          throw new Error(readErrorMessage(contextPayload));
        }
        setCurricularContext(contextPayload as CurricularContext);

        if (profileResponse.status === 404) {
          const firstCourse = coursesPayload[0] as CourseOption | undefined;
          setCourseId(firstCourse?.course_id ?? "");
          setGradeId(firstCourse?.grades[0]?.grade_id ?? "");
          setProfile(null);
          return;
        }

        const profilePayload = await profileResponse.json().catch(() => null);
        if (!profileResponse.ok) {
          throw new Error(readErrorMessage(profilePayload));
        }

        const loadedProfile = profilePayload as AcademicProfile;
        setProfile(loadedProfile);
        setCourseId(loadedProfile.course_id);
        setGradeId(loadedProfile.grade_id);
        setEnrollment(loadedProfile.enrollment);
        setCurrentPeriod(String(loadedProfile.current_period));
        setAcademicStatus(loadedProfile.academic_status);
        setAdmissionYear(String(loadedProfile.admission_year));
      } catch (error) {
        if (!isMounted) {
          return;
        }
        setFeedback({
          kind: "error",
          message:
            error instanceof Error
              ? error.message
              : "Não foi possível carregar o perfil acadêmico.",
        });
      } finally {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    }

    loadAcademicData();

    return () => {
      isMounted = false;
    };
  }, []);

  useEffect(() => {
    if (!availableGrades.some((grade) => grade.grade_id === gradeId)) {
      setGradeId(availableGrades[0]?.grade_id ?? "");
    }
  }, [availableGrades, gradeId]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFeedback(null);

    if (!courseId) {
      setFeedback({ kind: "error", message: "Selecione um curso." });
      return;
    }

    if (!gradeId) {
      setFeedback({ kind: "error", message: "Selecione uma grade curricular." });
      return;
    }

    if (!enrollment.trim()) {
      setFeedback({ kind: "error", message: "Informe a matrícula." });
      return;
    }

    const parsedPeriod = Number(currentPeriod);
    if (!Number.isInteger(parsedPeriod) || parsedPeriod < 1 || parsedPeriod > 20) {
      setFeedback({ kind: "error", message: "Informe um período atual entre 1 e 20." });
      return;
    }

    const parsedAdmissionYear = Number(admissionYear);
    if (
      !Number.isInteger(parsedAdmissionYear) ||
      parsedAdmissionYear < 1950 ||
      parsedAdmissionYear > new Date().getFullYear() + 1
    ) {
      setFeedback({ kind: "error", message: "Informe um ano de ingresso válido." });
      return;
    }

    setIsSubmitting(true);

    try {
      const response = await fetch("/sgi/api/academic/profile", {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          course_id: courseId,
          grade_id: gradeId,
          enrollment: enrollment.trim(),
          current_period: parsedPeriod,
          academic_status: academicStatus,
          admission_year: parsedAdmissionYear,
        }),
      });
      const payload: unknown = await response.json().catch(() => null);

      if (!response.ok) {
        setFeedback({ kind: "error", message: readErrorMessage(payload) });
        return;
      }

      const savedProfile = payload as AcademicProfile;
      const contextResponse = await fetch("/sgi/api/academic/curricular-context", {
        cache: "no-store",
      });
      const contextPayload: unknown = await contextResponse.json().catch(() => null);
      if (!contextResponse.ok) {
        setFeedback({ kind: "error", message: readErrorMessage(contextPayload) });
        return;
      }

      setProfile(savedProfile);
      setCurricularContext(contextPayload as CurricularContext);
      setEnrollment(savedProfile.enrollment);
      setCurrentPeriod(String(savedProfile.current_period));
      setAcademicStatus(savedProfile.academic_status);
      setAdmissionYear(String(savedProfile.admission_year));
      setFeedback({
        kind: "success",
        message: "Perfil acadêmico salvo com sucesso.",
      });
      window.dispatchEvent(new CustomEvent("sgi:academic-profile-updated"));
    } catch {
      setFeedback({
        kind: "error",
        message: "Não foi possível alcançar o backend do SGI.",
      });
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <section className="registration-panel" aria-label="Perfil acadêmico do aluno">
      <article className="process-orientation" aria-labelledby="process-orientation-title">
        <p className="card-label">Orientação inicial</p>
        <h2 id="process-orientation-title">Como funciona o processo de AC no SGI</h2>
        <div className="orientation-steps" aria-label="Etapas principais do processo">
          <section>
            <h3>Submissão manual</h3>
            <p>
              No V0, o envio de certificados é manual: o aluno informa os dados da
              atividade e anexa o comprovante quando a submissão estiver disponível.
              Esta tela ainda não abre envio de certificado.
            </p>
          </section>
          <section>
            <h3>Validação docente</h3>
            <p>
              A análise é feita por uma pessoa responsável pela validação. Ela confere
              o certificado, registra a decisão e informa a carga horária aceita quando
              houver aprovação total ou parcial.
            </p>
          </section>
          <section>
            <h3>Confirmação institucional</h3>
            <p>
              Aprovação docente não significa confirmação automática no IdUFF. Depois
              da validação, o encaminhamento institucional é acompanhado manualmente até
              a confirmação acadêmica.
            </p>
          </section>
        </div>
        <p className="orientation-note">
          Acompanhe o processo ao longo do curso e evite deixar certificados para o
          fim da graduação.
        </p>
        <section
          className="context-orientation"
          aria-labelledby="context-orientation-title"
        >
          <h3 id="context-orientation-title">{contextualOrientation.title}</h3>
          <ul className="notice-list">
            {contextualOrientation.items.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </section>
      </article>

      <aside className="notice-card" aria-label="Estado do perfil acadêmico">
        <p className="card-label">Perfil acadêmico</p>
        <h2>{profile ? "Perfil persistido" : "Perfil pendente"}</h2>
        <ul className="notice-list">
          {profile ? (
            <>
              <li>Curso: {profile.course_name}</li>
              <li>Grade: {profile.grade_name}</li>
              <li>Matrícula: {profile.enrollment}</li>
              <li>Período atual: {profile.current_period}</li>
              <li>Situação: {profile.academic_status}</li>
              <li>Ano de ingresso: {profile.admission_year}</li>
            </>
          ) : (
            <>
              <li>Informe curso, grade ativa e matrícula para concluir o vínculo.</li>
              <li>Este estado não calcula horas nem libera submissão de certificados.</li>
            </>
          )}
        </ul>
      </aside>

      <aside className="notice-card" aria-label="Contexto curricular do aluno">
        <p className="card-label">Contexto curricular</p>
        <h2>{curricularContext ? "Exigências da grade" : "Contexto indisponível"}</h2>
        <ul className="notice-list">
          {curricularContext ? (
            <>
              <li>{curricularStatusMessages[curricularContext.status]}</li>
              <li>Estado técnico: {curricularContext.status}</li>
              <li>Curso: {curricularContext.course_name ?? "perfil acadêmico pendente"}</li>
              <li>Grade: {curricularContext.grade_name ?? "perfil acadêmico pendente"}</li>
              <li>
                AC:{" "}
                {curricularContext.requires_ac
                  ? `${curricularContext.ac_required_hours}h exigidas, ${curricularContext.ac_missing_hours}h faltantes`
                  : "não exigida na regra mínima disponível"}
              </li>
            </>
          ) : (
            <>
              <li>Carregando exigências curriculares mínimas.</li>
              <li>O cálculo completo e a submissão de certificados não entram nesta etapa.</li>
            </>
          )}
        </ul>
      </aside>

      <form className="registration-form" onSubmit={handleSubmit} noValidate>
        <div className="form-field">
          <label className="field-label" htmlFor="academic-course">
            Curso
          </label>
          <select
            id="academic-course"
            name="course_id"
            value={courseId}
            onChange={(event) => setCourseId(event.target.value)}
            disabled={isLoading}
            required
          >
            <option value="">Selecione um curso</option>
            {courses.map((course) => (
              <option key={course.course_id} value={course.course_id}>
                {course.name}
              </option>
            ))}
          </select>
          <p className="field-hint">
            A grade disponível é filtrada automaticamente pelo ano de ingresso.
          </p>
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="academic-grade">
            Grade curricular ativa
          </label>
          <select
            id="academic-grade"
            name="grade_id"
            value={gradeId}
            onChange={(event) => setGradeId(event.target.value)}
            disabled={isLoading || !courseId}
            required
          >
            <option value="">Selecione uma grade</option>
            {availableGrades.map((grade) => (
              <option key={grade.grade_id} value={grade.grade_id}>
                {grade.name}
              </option>
            ))}
          </select>
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="academic-enrollment">
            Matrícula
          </label>
          <input
            id="academic-enrollment"
            name="enrollment"
            type="text"
            value={enrollment}
            onChange={(event) => setEnrollment(event.target.value)}
            required
            minLength={3}
            maxLength={32}
          />
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="academic-period">
            Período atual
          </label>
          <input
            id="academic-period"
            name="current_period"
            type="number"
            min={1}
            max={20}
            value={currentPeriod}
            onChange={(event) => setCurrentPeriod(event.target.value)}
            required
          />
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="academic-status">
            Situação acadêmica
          </label>
          <select
            id="academic-status"
            name="academic_status"
            value={academicStatus}
            onChange={(event) => setAcademicStatus(event.target.value as AcademicStatus)}
            required
          >
            {academicStatusOptions.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="academic-admission-year">
            Ano de ingresso
          </label>
          <input
            id="academic-admission-year"
            name="admission_year"
            type="number"
            min={1950}
            max={new Date().getFullYear() + 1}
            value={admissionYear}
            onChange={(event) => setAdmissionYear(event.target.value)}
            required
          />
        </div>

        <button type="submit" disabled={isLoading || isSubmitting}>
          {isSubmitting ? "Salvando perfil..." : "Salvar perfil acadêmico"}
        </button>

        {isLoading ? (
          <p className="form-feedback success" role="status">
            Carregando dados acadêmicos...
          </p>
        ) : null}

        {feedback ? (
          <p
            className={`form-feedback ${feedback.kind}`}
            role={feedback.kind === "error" ? "alert" : "status"}
          >
            {feedback.message}
          </p>
        ) : null}
      </form>
    </section>
  );
}
