"use client";

import { type FormEvent, useEffect, useState } from "react";

import {
  buildValidatorCertificateAnalysisUrl,
  buildValidatorQueueApiUrl,
  buildValidatorQueuePageUrl,
  DOCENTE_STATUS_OPTIONS,
  EMPTY_VALIDATOR_QUEUE_FILTERS,
  hasValidatorQueueFilters,
  INSTITUTIONAL_STATUS_OPTIONS,
  normalizeValidatorQueueFilters,
  type ValidatorQueueFilters,
} from "./validatorQueueNavigation";

type ValidatorQueueCertificate = {
  certificate_id: string;
  category_id?: string;
  student_name: string;
  student_enrollment: string;
  course_name: string;
  course_code: string;
  grade_name: string;
  category_nature: "AC";
  subtype: string | null;
  activity_title: string;
  declared_hours: number;
  realization_month: number;
  realization_year: number;
  reference_semester: string;
  docente_status: string;
  institutional_status: string;
  submitted_at: string;
};

type Feedback = {
  kind: "error";
  message: string;
} | null;

const UNEXPECTED_VALIDATOR_QUEUE_RESPONSE_MESSAGE =
  "Resposta inesperada ao carregar a fila do validador.";

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isValidatorQueueCertificate(
  value: unknown,
): value is ValidatorQueueCertificate {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<ValidatorQueueCertificate>;

  return (
    isNonEmptyString(candidate.certificate_id) &&
    isNonEmptyString(candidate.student_name) &&
    isNonEmptyString(candidate.student_enrollment) &&
    isNonEmptyString(candidate.course_name) &&
    isNonEmptyString(candidate.course_code) &&
    isNonEmptyString(candidate.grade_name) &&
    candidate.category_nature === "AC" &&
    (typeof candidate.subtype === "string" || candidate.subtype === null) &&
    isNonEmptyString(candidate.activity_title) &&
    isFiniteNumber(candidate.declared_hours) &&
    isFiniteNumber(candidate.realization_month) &&
    isFiniteNumber(candidate.realization_year) &&
    isNonEmptyString(candidate.reference_semester) &&
    isNonEmptyString(candidate.docente_status) &&
    isNonEmptyString(candidate.institutional_status) &&
    isNonEmptyString(candidate.submitted_at)
  );
}

function isValidatorQueueCertificateList(
  payload: unknown,
): payload is ValidatorQueueCertificate[] {
  return Array.isArray(payload) && payload.every(isValidatorQueueCertificate);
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
  return "Não foi possível carregar a fila do validador.";
}

function categoryAndSubtypeLabel(certificate: ValidatorQueueCertificate): string {
  const category = certificate.category_id
    ? `Atividades Complementares · ${certificate.category_id}`
    : "Atividades Complementares";
  return certificate.subtype ? `${category} · ${certificate.subtype}` : category;
}

function realizationPeriodLabel(month: number, year: number): string {
  return `${String(month).padStart(2, "0")}/${year}`;
}

function submittedAtLabel(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat("pt-BR", {
    dateStyle: "short",
    timeStyle: "short",
  }).format(date);
}

function docenteStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    SUBMETIDO: "Enviado para análise docente",
  };
  return labels[status] ?? status;
}

function institutionalStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    SEM_ENCAMINHAMENTO_INSTITUCIONAL: "Sem encaminhamento institucional",
  };
  return labels[status] ?? status;
}

type ValidatorQueueProps = {
  initialFilters?: Partial<ValidatorQueueFilters>;
};

export function ValidatorQueue({ initialFilters }: ValidatorQueueProps) {
  const normalizedInitialFilters =
    normalizeValidatorQueueFilters(initialFilters);
  const [certificates, setCertificates] = useState<ValidatorQueueCertificate[]>([]);
  const [filters, setFilters] = useState<ValidatorQueueFilters>(
    normalizedInitialFilters,
  );
  const [appliedFilters, setAppliedFilters] = useState<ValidatorQueueFilters>(
    normalizedInitialFilters,
  );
  const [isLoading, setIsLoading] = useState(true);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const hasAppliedFilters = hasValidatorQueueFilters(appliedFilters);

  useEffect(() => {
    window.history.replaceState(
      null,
      "",
      buildValidatorQueuePageUrl(appliedFilters),
    );
  }, [appliedFilters]);

  useEffect(() => {
    let isMounted = true;

    async function loadQueue() {
      setIsLoading(true);
      setFeedback(null);
      try {
        const response = await fetch(buildValidatorQueueApiUrl(appliedFilters), {
          cache: "no-store",
        });
        const payload: unknown = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(readErrorMessage(payload));
        }
        if (!isValidatorQueueCertificateList(payload)) {
          throw new Error(UNEXPECTED_VALIDATOR_QUEUE_RESPONSE_MESSAGE);
        }
        if (isMounted) {
          setCertificates(payload);
        }
      } catch (error) {
        if (isMounted) {
          setFeedback({
            kind: "error",
            message:
              error instanceof Error
                ? error.message
                : "Não foi possível carregar a fila do validador.",
          });
          setCertificates([]);
        }
      } finally {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    }

    loadQueue();

    return () => {
      isMounted = false;
    };
  }, [appliedFilters]);

  function updateFilter(name: keyof ValidatorQueueFilters, value: string) {
    setFilters((currentFilters) => ({
      ...currentFilters,
      [name]: value,
    }));
  }

  function applyFilters(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAppliedFilters(normalizeValidatorQueueFilters(filters));
  }

  function clearFilters() {
    setFilters(EMPTY_VALIDATOR_QUEUE_FILTERS);
    setAppliedFilters(EMPTY_VALIDATOR_QUEUE_FILTERS);
  }

  return (
    <section className="registration-form" aria-labelledby="validator-queue-title">
      <div>
        <p className="card-label">Fila do validador</p>
        <h2 id="validator-queue-title">Certificados submetidos</h2>
        <p className="field-hint">
          Lista base dos certificados submetidos nos cursos ativos atribuídos ao
          validador autenticado.
        </p>
      </div>

      <form className="validator-queue-filters" onSubmit={applyFilters}>
        <label className="form-field">
          <span className="field-label">Aluno</span>
          <input
            name="student"
            type="search"
            value={filters.student}
            onChange={(event) => updateFilter("student", event.target.value)}
            placeholder="Nome ou matrícula"
          />
        </label>

        <label className="form-field">
          <span className="field-label">Período de referência</span>
          <input
            name="reference_semester"
            value={filters.reference_semester}
            onChange={(event) =>
              updateFilter("reference_semester", event.target.value)
            }
            placeholder="2026.1"
            inputMode="decimal"
          />
        </label>

        <label className="form-field">
          <span className="field-label">Categoria</span>
          <select
            name="category_nature"
            value={filters.category_nature}
            onChange={(event) =>
              updateFilter("category_nature", event.target.value)
            }
          >
            <option value="">Todas</option>
            <option value="AC">Atividades Complementares</option>
          </select>
        </label>

        <label className="form-field">
          <span className="field-label">Grade</span>
          <input
            name="grade"
            type="search"
            value={filters.grade}
            onChange={(event) => updateFilter("grade", event.target.value)}
            placeholder="Nome da grade"
          />
        </label>

        <label className="form-field">
          <span className="field-label">Status docente</span>
          <select
            name="docente_status"
            value={filters.docente_status}
            onChange={(event) =>
              updateFilter("docente_status", event.target.value)
            }
          >
            <option value="">Todos</option>
            {DOCENTE_STATUS_OPTIONS.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>

        <label className="form-field">
          <span className="field-label">Status institucional</span>
          <select
            name="institutional_status"
            value={filters.institutional_status}
            onChange={(event) =>
              updateFilter("institutional_status", event.target.value)
            }
          >
            <option value="">Todos</option>
            {INSTITUTIONAL_STATUS_OPTIONS.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>

        <div className="validator-queue-filter-actions">
          <button type="submit">Aplicar filtros</button>
          <button type="button" className="secondary-action" onClick={clearFilters}>
            Limpar filtros
          </button>
        </div>
      </form>

      {isLoading ? (
        <p className="form-feedback success" role="status">
          Carregando fila do validador...
        </p>
      ) : null}

      {feedback ? (
        <p className="form-feedback error" role="alert">
          {feedback.message}
        </p>
      ) : null}

      {!isLoading && !feedback && certificates.length === 0 ? (
        <p className="form-feedback success" role="status">
          {hasAppliedFilters
            ? "Nenhum certificado encontrado para os filtros aplicados."
            : "Nenhum certificado submetido nos cursos atribuídos ao validador."}
        </p>
      ) : null}

      {certificates.length > 0 ? (
        <ul className="certificate-history-list">
          {certificates.map((certificate) => (
            <li key={certificate.certificate_id} className="certificate-history-item">
              <div>
                <h3>{certificate.activity_title}</h3>
                <p>
                  {certificate.student_name} · Matrícula{" "}
                  {certificate.student_enrollment}
                </p>
                <p>
                  {certificate.course_code} · {certificate.course_name} ·{" "}
                  {certificate.grade_name}
                </p>
              </div>
              <dl className="certificate-history-details">
                <div>
                  <dt>Categoria</dt>
                  <dd>{categoryAndSubtypeLabel(certificate)}</dd>
                </div>
                <div>
                  <dt>Carga declarada</dt>
                  <dd>{certificate.declared_hours}h</dd>
                </div>
                <div>
                  <dt>Semestre</dt>
                  <dd>{certificate.reference_semester}</dd>
                </div>
                <div>
                  <dt>Realização</dt>
                  <dd>
                    {realizationPeriodLabel(
                      certificate.realization_month,
                      certificate.realization_year,
                    )}
                  </dd>
                </div>
                <div>
                  <dt>Submissão</dt>
                  <dd>{submittedAtLabel(certificate.submitted_at)}</dd>
                </div>
                <div>
                  <dt>Eixo docente</dt>
                  <dd>
                    <span className="certificate-status-label">
                      {docenteStatusLabel(certificate.docente_status)}
                    </span>
                    <span className="certificate-status-hint">
                      Fila read-only nesta rodada. A análise docente não foi
                      implementada.
                    </span>
                  </dd>
                </div>
                <div>
                  <dt>Eixo institucional</dt>
                  <dd>
                    <span className="certificate-status-label">
                      {institutionalStatusLabel(certificate.institutional_status)}
                    </span>
                    <span className="certificate-status-hint">
                      Estado separado da confirmação institucional.
                    </span>
                  </dd>
                </div>
              </dl>
              <div className="certificate-history-actions">
                <a
                  className="secondary-action"
                  href={buildValidatorCertificateAnalysisUrl(
                    certificate.certificate_id,
                    appliedFilters,
                  )}
                >
                  Abrir certificado para análise
                </a>
              </div>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
