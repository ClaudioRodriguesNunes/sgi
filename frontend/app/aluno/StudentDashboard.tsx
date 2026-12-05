"use client";

import { useEffect, useMemo, useState } from "react";
import { withSgiBasePath } from "../_components/sgiPath";

type RequirementNature = "AC";

type DashboardStatus =
  | "SEM_PERFIL_ACADEMICO"
  | "SEM_REGRA_CURRICULAR"
  | "SEM_PROGRESSO"
  | "COM_PROGRESSO";

type DashboardHourBreakdown = {
  key: string;
  label: string;
  hours: number;
  description: string;
};

type DashboardHours = {
  nature: RequirementNature;
  required_hours: number;
  declared_hours: number;
  approved_hours: number;
  awaiting_confirmation_hours: number;
  confirmed_hours: number;
  refused_hours: number;
  missing_hours: number;
  recognized_type_count?: number;
  diversity_satisfied?: boolean;
  requirement_satisfied?: boolean;
  mandatory: boolean;
  breakdown: DashboardHourBreakdown[];
};

type DashboardMetric = {
  key: string;
  label: string;
  unit: "HOURS" | "STATUS";
  value: number | string | null;
  state: "COMPLETE" | "INCONCLUSIVE";
  drill_down?: { kind: string; href: string } | null;
};

type DashboardSummary = {
  status: DashboardStatus;
  course_id: string | null;
  course_name: string | null;
  grade_id: string | null;
  grade_name: string | null;
  admission_year: number | null;
  current_period: number | null;
  academic_status: string | null;
  requires_ac: boolean;
  totals: DashboardHours[];
  reference_at?: string;
  generated_at?: string;
  rule_context?: {
    status: string;
    versions: Array<{ version_id: string; checksum: string }>;
  };
  limitations?: Array<{ code: string; message: string }>;
  metrics?: DashboardMetric[];
};

type Feedback = {
  kind: "error";
  message: string;
} | null;

const UNEXPECTED_DASHBOARD_RESPONSE_MESSAGE =
  "Resposta inesperada ao carregar o painel do aluno.";

const statusMessages: Record<DashboardStatus, string> = {
  SEM_PERFIL_ACADEMICO:
    "Complete seu perfil acadêmico para exibir as exigências curriculares.",
  SEM_REGRA_CURRICULAR:
    "Ainda não há regra curricular ativa para sua grade.",
  SEM_PROGRESSO:
    "Exigências curriculares carregadas. Certificados submetidos contam apenas como horas declaradas nesta etapa.",
  COM_PROGRESSO:
    "Há progresso curricular computado com dados já disponíveis.",
};

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isDashboardStatus(value: unknown): value is DashboardStatus {
  return (
    value === "SEM_PERFIL_ACADEMICO" ||
    value === "SEM_REGRA_CURRICULAR" ||
    value === "SEM_PROGRESSO" ||
    value === "COM_PROGRESSO"
  );
}

function isDashboardHourBreakdown(value: unknown): value is DashboardHourBreakdown {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<DashboardHourBreakdown>;
  return (
    typeof candidate.key === "string" &&
    typeof candidate.label === "string" &&
    isFiniteNumber(candidate.hours) &&
    typeof candidate.description === "string"
  );
}

function isDashboardHours(value: unknown): value is DashboardHours {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<DashboardHours>;
  return (
    candidate.nature === "AC" &&
    isFiniteNumber(candidate.required_hours) &&
    isFiniteNumber(candidate.declared_hours) &&
    isFiniteNumber(candidate.approved_hours) &&
    isFiniteNumber(candidate.awaiting_confirmation_hours) &&
    isFiniteNumber(candidate.confirmed_hours) &&
    isFiniteNumber(candidate.refused_hours) &&
    isFiniteNumber(candidate.missing_hours) &&
    typeof candidate.mandatory === "boolean" &&
    Array.isArray(candidate.breakdown) &&
    candidate.breakdown.every(isDashboardHourBreakdown)
  );
}

function isDashboardMetric(value: unknown): value is DashboardMetric {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Partial<DashboardMetric>;
  return (
    typeof candidate.key === "string" &&
    typeof candidate.label === "string" &&
    (candidate.unit === "HOURS" || candidate.unit === "STATUS") &&
    (isFiniteNumber(candidate.value) ||
      typeof candidate.value === "string" ||
      candidate.value === null) &&
    (candidate.state === "COMPLETE" || candidate.state === "INCONCLUSIVE")
  );
}

function isDashboardSummary(value: unknown): value is DashboardSummary {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<DashboardSummary>;
  return (
    isDashboardStatus(candidate.status) &&
    (typeof candidate.course_id === "string" || candidate.course_id === null) &&
    (typeof candidate.course_name === "string" || candidate.course_name === null) &&
    (typeof candidate.grade_id === "string" || candidate.grade_id === null) &&
    (typeof candidate.grade_name === "string" || candidate.grade_name === null) &&
    (isFiniteNumber(candidate.admission_year) || candidate.admission_year === null) &&
    (isFiniteNumber(candidate.current_period) || candidate.current_period === null) &&
    (typeof candidate.academic_status === "string" ||
      candidate.academic_status === null) &&
    typeof candidate.requires_ac === "boolean" &&
    Array.isArray(candidate.totals) &&
    candidate.totals.every(isDashboardHours) &&
    (candidate.metrics === undefined ||
      (Array.isArray(candidate.metrics) &&
        candidate.metrics.every(isDashboardMetric)))
  );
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
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "object" &&
    payload.detail !== null &&
    "message" in payload.detail &&
    typeof payload.detail.message === "string"
  ) {
    return payload.detail.message;
  }
  return "Não foi possível carregar o painel do aluno.";
}

function natureLabel(nature: RequirementNature): string {
  return nature;
}

function fullNatureLabel(nature: RequirementNature): string {
  return "Atividades Complementares";
}

function hoursLabel(value: number): string {
  return `${value}h`;
}

function metricValue(metric: DashboardMetric): string {
  if (metric.state !== "COMPLETE" || metric.value === null) {
    return "Inconclusivo";
  }
  return metric.unit === "HOURS" ? `${metric.value}h` : String(metric.value);
}

function sortTotals(totals: DashboardHours[]) { return [...totals]; }

export function StudentDashboard() {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [feedback, setFeedback] = useState<Feedback>(null);

  const totals = useMemo(() => sortTotals(summary?.totals ?? []), [summary]);

  useEffect(() => {
    let isMounted = true;

    async function loadDashboard() {
      setIsLoading(true);
      setFeedback(null);
      try {
        const response = await fetch("/sgi/api/academic/student-dashboard", {
          cache: "no-store",
        });
        const payload: unknown = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(readErrorMessage(payload));
        }
        if (!isDashboardSummary(payload)) {
          throw new Error(UNEXPECTED_DASHBOARD_RESPONSE_MESSAGE);
        }
        if (isMounted) {
          setSummary(payload);
        }
      } catch (error) {
        if (isMounted) {
          setSummary(null);
          setFeedback({
            kind: "error",
            message:
              error instanceof Error
                ? error.message
                : "Não foi possível carregar o painel do aluno.",
          });
        }
      } finally {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    }

    loadDashboard();
    window.addEventListener("sgi:academic-profile-updated", loadDashboard);
    window.addEventListener("sgi:certificate-submitted", loadDashboard);

    return () => {
      isMounted = false;
      window.removeEventListener("sgi:academic-profile-updated", loadDashboard);
      window.removeEventListener("sgi:certificate-submitted", loadDashboard);
    };
  }, []);

  return (
    <section className="student-dashboard" aria-labelledby="student-dashboard-title">
      <div>
        <p className="card-label">Painel do aluno</p>
        <h2 id="student-dashboard-title">Progresso curricular</h2>
        <p className="field-hint">
          Acompanhe as Atividades Complementares sem confundir requisito docente
          e confirmação institucional.
        </p>
      </div>

      {isLoading ? (
        <p className="form-feedback success" role="status">
          Carregando painel curricular...
        </p>
      ) : null}

      {feedback ? (
        <p className="form-feedback error" role="alert">
          {feedback.message}
        </p>
      ) : null}

      {!isLoading && !feedback && summary ? (
        <>
          <div className="dashboard-context" aria-label="Contexto do painel">
            <p>{statusMessages[summary.status]}</p>
            <dl>
              <div>
                <dt>Curso</dt>
                <dd>{summary.course_name ?? "Perfil acadêmico pendente"}</dd>
              </div>
              <div>
                <dt>Grade</dt>
                <dd>{summary.grade_name ?? "Regra curricular pendente"}</dd>
              </div>
            </dl>
            {summary.reference_at ? (
              <p className="field-hint">Referência dos dados: {summary.reference_at}</p>
            ) : null}
            {summary.rule_context ? (
              <p className="field-hint">
                Contexto de regras: {summary.rule_context.status} · {summary.rule_context.versions.length} versão(ões) contribuinte(s).
              </p>
            ) : null}
          </div>

          {summary.limitations?.length ? (
            <div className="form-feedback error" role="status">
              <h3>Limitações do recorte</h3>
              <ul>{summary.limitations.map((item) => <li key={`${item.code}-${item.message}`}>{item.message}</li>)}</ul>
            </div>
          ) : null}

          {summary.metrics?.length ? (
            <div
              className="dashboard-totals"
              aria-label="Métricas curriculares versionadas"
            >
              {summary.metrics.map((metric) => (
                <article className="dashboard-total-card" key={metric.key}>
                  <h3>{metric.label}</h3>
                  <p>{metricValue(metric)}</p>
                  {metric.drill_down ? (
                    <a href={withSgiBasePath(metric.drill_down.href)}>
                      Consultar histórico relacionado
                    </a>
                  ) : null}
                </article>
              ))}
            </div>
          ) : totals.length > 0 ? (
            <div className="dashboard-totals" aria-label="Totais curriculares">
              {totals.map((item) => (
                <article className="dashboard-total-card" key={item.nature}>
                  <div>
                    <span className="dashboard-total-kind">
                      {natureLabel(item.nature)}
                    </span>
                    <h3>{fullNatureLabel(item.nature)}</h3>
                    <p>
                      {item.mandatory
                        ? "Exigência obrigatória da grade."
                        : "Exigência não obrigatória na regra mínima disponível."}
                    </p>
                  </div>
                  <dl className="dashboard-hours-grid">
                    <div>
                      <dt>Exigidas</dt>
                      <dd>{hoursLabel(item.required_hours)}</dd>
                    </div>
                    <div>
                      <dt>Declaradas</dt>
                      <dd>{hoursLabel(item.declared_hours)}</dd>
                    </div>
                    <div>
                      <dt>Aprovadas</dt>
                      <dd>{hoursLabel(item.approved_hours)}</dd>
                    </div>
                    <div>
                      <dt>Aguardando confirmação institucional</dt>
                      <dd>{hoursLabel(item.awaiting_confirmation_hours)}</dd>
                    </div>
                    <div>
                      <dt>Confirmadas</dt>
                      <dd>{hoursLabel(item.confirmed_hours)}</dd>
                    </div>
                    <div>
                      <dt>Recusadas</dt>
                      <dd>{hoursLabel(item.refused_hours)}</dd>
                    </div>
                    <div>
                      <dt>Faltantes</dt>
                      <dd>{hoursLabel(item.missing_hours)}</dd>
                    </div>
                    <div>
                      <dt>Tipos reconhecidos</dt>
                      <dd>{item.recognized_type_count ?? 0}</dd>
                    </div>
                    <div>
                      <dt>Diversidade</dt>
                      <dd>{item.diversity_satisfied ? "Atingida" : "Pendente (mínimo 2 tipos)"}</dd>
                    </div>
                  </dl>
                  <div
                    className="dashboard-breakdown"
                    aria-label={`Detalhamento de ${fullNatureLabel(item.nature)}`}
                  >
                    <h4>Detalhamento por natureza das horas</h4>
                    <dl className="dashboard-breakdown-list">
                      {item.breakdown.map((entry) => (
                        <div className="dashboard-breakdown-row" key={entry.key}>
                          <dt>
                            <span>{entry.label}</span>
                            <strong>{hoursLabel(entry.hours)}</strong>
                          </dt>
                          <dd>{entry.description}</dd>
                        </div>
                      ))}
                    </dl>
                    <p
                      className={
                        !(item.requirement_satisfied ?? (item.missing_hours === 0))
                          ? "dashboard-insufficiency"
                          : "dashboard-complete"
                      }
                    >
                      {(item.requirement_satisfied ?? (item.missing_hours === 0))
                        ? "Requisito docente atingido: carga e diversidade satisfeitas."
                        : `Requisito docente pendente: faltam ${hoursLabel(item.missing_hours)} e/ou diversidade em dois tipos.`}
                    </p>
                  </div>
                </article>
              ))}
            </div>
          ) : (
            <p className="form-feedback success" role="status">
              Complete o perfil acadêmico e aguarde regra curricular ativa para
              visualizar os totais de Atividades Complementares.
            </p>
          )}

          <p className="dashboard-note">
            Certificados apenas submetidos entram como horas declaradas. Horas
            aprovadas, aguardando confirmação e confirmadas dependem de etapas
            próprias de validação docente e acompanhamento institucional.
          </p>
          <p><a href="#student-certificate-history">Consultar o histórico próprio de certificados</a></p>
        </>
      ) : null}
    </section>
  );
}
