import { withSgiBasePath } from "../_components/sgiPath";

export type ValidatorQueueFilters = {
  student: string;
  reference_semester: string;
  category_nature: string;
  grade: string;
  docente_status: string;
  institutional_status: string;
};

export type ValidatorQueueSearchParams = Partial<
  Record<keyof ValidatorQueueFilters, string | string[] | undefined>
>;

export const EMPTY_VALIDATOR_QUEUE_FILTERS: ValidatorQueueFilters = {
  student: "",
  reference_semester: "",
  category_nature: "",
  grade: "",
  docente_status: "",
  institutional_status: "",
};

export const DOCENTE_STATUS_OPTIONS = [
  ["SUBMETIDO", "Enviado para análise docente"],
  ["EM_ANALISE", "Em análise"],
  ["DEVOLVIDO_PARA_CORRECAO", "Devolvido para correção"],
  ["VALIDADO", "Validado"],
  ["VALIDADO_PARCIAL", "Validado parcialmente"],
  ["RECUSADO", "Recusado"],
  ["DUPLICADO", "Duplicado"],
  ["REDUNDANTE", "Redundante"],
  ["ARQUIVADO", "Arquivado"],
] as const;

export const INSTITUTIONAL_STATUS_OPTIONS = [
  [
    "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
    "Sem encaminhamento institucional",
  ],
  ["ENCAMINHADO_PARA_TRAMITACAO", "Encaminhado para tramitação"],
  ["AGUARDANDO_CONFIRMACAO_IDUFF", "Aguardando confirmação do IdUFF"],
  ["CONFIRMADO_ACADEMICAMENTE", "Confirmado academicamente"],
] as const;

const CATEGORY_NATURE_OPTIONS = ["", "AC"] as const;
const DOCENTE_STATUS_VALUES = DOCENTE_STATUS_OPTIONS.map(([value]) => value);
const INSTITUTIONAL_STATUS_VALUES = INSTITUTIONAL_STATUS_OPTIONS.map(
  ([value]) => value,
);

function firstSearchParam(value: string | string[] | undefined): string {
  return Array.isArray(value) ? value[0] ?? "" : value ?? "";
}

function sanitizeOption(value: string, allowedValues: readonly string[]): string {
  return allowedValues.includes(value) ? value : "";
}

export function normalizeValidatorQueueFilters(
  filters: Partial<ValidatorQueueFilters> = EMPTY_VALIDATOR_QUEUE_FILTERS,
): ValidatorQueueFilters {
  return {
    student: (filters.student ?? "").trim(),
    reference_semester: (filters.reference_semester ?? "").trim(),
    category_nature: sanitizeOption(
      filters.category_nature ?? "",
      CATEGORY_NATURE_OPTIONS,
    ),
    grade: (filters.grade ?? "").trim(),
    docente_status: sanitizeOption(
      filters.docente_status ?? "",
      DOCENTE_STATUS_VALUES,
    ),
    institutional_status: sanitizeOption(
      filters.institutional_status ?? "",
      INSTITUTIONAL_STATUS_VALUES,
    ),
  };
}

export function readValidatorQueueFilters(
  searchParams: ValidatorQueueSearchParams,
): ValidatorQueueFilters {
  return normalizeValidatorQueueFilters({
    student: firstSearchParam(searchParams.student),
    reference_semester: firstSearchParam(searchParams.reference_semester),
    category_nature: firstSearchParam(searchParams.category_nature),
    grade: firstSearchParam(searchParams.grade),
    docente_status: firstSearchParam(searchParams.docente_status),
    institutional_status: firstSearchParam(searchParams.institutional_status),
  });
}

export function hasValidatorQueueFilters(filters: ValidatorQueueFilters): boolean {
  return Object.values(filters).some((value) => value.trim().length > 0);
}

function buildValidatorQueueSearchParams(
  filters: ValidatorQueueFilters,
): URLSearchParams {
  const params = new URLSearchParams();
  const normalizedFilters = normalizeValidatorQueueFilters(filters);
  for (const [key, value] of Object.entries(normalizedFilters)) {
    if (value.length > 0) {
      params.set(key, value);
    }
  }
  return params;
}

export function buildValidatorQueueApiUrl(
  filters: ValidatorQueueFilters,
): string {
  const search = buildValidatorQueueSearchParams(filters).toString();
  return search
    ? `/sgi/api/academic/validator-queue?${search}`
    : "/sgi/api/academic/validator-queue";
}

export function buildValidatorQueuePageUrl(
  filters: ValidatorQueueFilters,
): string {
  const search = buildValidatorQueueSearchParams(filters).toString();
  return withSgiBasePath(search ? `/validador?${search}` : "/validador");
}

export function buildValidatorCertificateAnalysisUrl(
  certificateId: string,
  returnFilters: ValidatorQueueFilters,
): string {
  const analysisPath = withSgiBasePath(
    `/validador/certificados/${encodeURIComponent(certificateId)}`,
  );
  const returnTo = buildValidatorQueuePageUrl(returnFilters);
  if (returnTo === withSgiBasePath("/validador")) {
    return analysisPath;
  }
  const params = new URLSearchParams({ returnTo });
  return `${analysisPath}?${params.toString()}`;
}

export function readValidatorAnalysisReturnTo(
  value: string | string[] | undefined,
): string {
  const candidate = firstSearchParam(value);
  if (candidate.length === 0 || candidate.startsWith("//")) {
    return withSgiBasePath("/validador");
  }

  try {
    const url = new URL(withSgiBasePath(candidate), "http://sgi.local");
    if (
      url.origin !== "http://sgi.local" ||
      url.pathname !== withSgiBasePath("/validador")
    ) {
      return withSgiBasePath("/validador");
    }
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return withSgiBasePath("/validador");
  }
}
