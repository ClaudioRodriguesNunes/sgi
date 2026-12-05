"use client";

import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import { createIdempotencyKey } from "../_components/idempotencyKey";

type CategoryNature = "AC";

type CategoryOption = {
  category_id: string;
  name: string;
  nature: CategoryNature;
  requires_subtype: boolean;
  subtypes: string[];
  description: string | null;
  rule_text: string;
  calculation_unit: string;
  hours_per_unit: number | null;
  semester_limit: number | null;
  requires_unit_count: boolean;
  manual_review: boolean;
};

type MetadataOptions = {
  status:
    | "SEM_PERFIL_ACADEMICO"
    | "SEM_REGRA_CURRICULAR"
    | "SEM_PROGRESSO"
    | "COM_PROGRESSO";
  course_id: string | null;
  course_name: string | null;
  grade_id: string | null;
  grade_name: string | null;
  categories: CategoryOption[];
};

type Feedback = {
  kind: "success" | "error" | "conflict";
  message: string;
} | null;

type MetadataDraft = {
  metadata_id: string;
  category_id: string;
  subtype: string | null;
  activity_title: string;
  declared_hours: number;
  unit_count: number | null;
  realization_month: number;
  realization_year: number;
  reference_semester: string;
  responsible_institution: string;
  proof_type: string;
  version: number;
  lifecycle_status: "DRAFT" | "SUBMITTED" | "CORRECTION" | "WITHDRAWN" | null;
  project_condition: "COM_PROJETO" | "SEM_PROJETO" | "DESCONHECIDO" | null;
  project_name: string | null;
  scholarship_condition: "COM_BOLSA" | "SEM_BOLSA" | "DESCONHECIDO" | null;
};

type EvidenceFile = {
  file_id: string;
  position: number;
  original_filename: string;
  extension: string;
  size_bytes: number;
  mime_type: string;
  uploaded_at: string;
};

type PendingFile = { file: File; idempotencyKey: string };

type OcrField = "activity_title" | "responsible_institution" | "declared_hours" | "realization_month" | "realization_year";
type OcrSuggestion = { field: OcrField; value: string | number | null; file_id: string; pages: number[]; state: "FOUND" | "AMBIGUOUS" | "CONFLICT" };
type OcrResult = { metadata_id: string; file_id: string; base_version: number; engine: string; model: string; state: "COMPLETE" | "PARTIAL" | "NO_TEXT"; duration_ms: number; suggestions: OcrSuggestion[] };

function readErrorMessage(payload: unknown): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }
  if (typeof payload === "object" && payload !== null && "detail" in payload && typeof payload.detail === "object" && payload.detail !== null && "message" in payload.detail && typeof payload.detail.message === "string") return payload.detail.message;
  return "Não foi possível registrar a submissão do certificado.";
}

function currentYear() {
  return new Date().getFullYear();
}

const MAX_FILE_SIZE_BYTES = 2_000_000;
const MAX_FILES = 5;
const ACCEPTED_FILE_TYPES = ".pdf,.jpg,.jpeg,.png";

export function CertificateMetadataForm() {
  const [options, setOptions] = useState<MetadataOptions | null>(null);
  const [activityTitle, setActivityTitle] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const [subtype, setSubtype] = useState("");
  const [declaredHours, setDeclaredHours] = useState("");
  const [unitCount, setUnitCount] = useState("");
  const [realizationMonth, setRealizationMonth] = useState("");
  const [realizationYear, setRealizationYear] = useState("");
  const [referenceSemester, setReferenceSemester] = useState("");
  const [responsibleInstitution, setResponsibleInstitution] = useState("");
  const [proofType, setProofType] = useState("");
  const [projectCondition, setProjectCondition] = useState<"COM_PROJETO" | "SEM_PROJETO" | "">("");
  const [projectName, setProjectName] = useState("");
  const [scholarshipCondition, setScholarshipCondition] = useState<"COM_BOLSA" | "SEM_BOLSA" | "">("");
  const [pendingFiles, setPendingFiles] = useState<PendingFile[]>([]);
  const [evidenceFiles, setEvidenceFiles] = useState<EvidenceFile[]>([]);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [metadataId, setMetadataId] = useState<string | null>(null);
  const [version, setVersion] = useState<number | null>(null);
  const [isSubmitted, setIsSubmitted] = useState(false);
  const [isCorrection, setIsCorrection] = useState(false);
  const feedbackRef = useRef<HTMLParagraphElement>(null);
  const [ocrResult, setOcrResult] = useState<OcrResult | null>(null);
  const [ocrFileId, setOcrFileId] = useState<string | null>(null);
  const ocrAbortRef = useRef<AbortController | null>(null);

  async function reloadEvidenceCollection(currentMetadataId: string) {
    const response = await fetch(
      `/sgi/api/academic/certificate-metadata/${encodeURIComponent(currentMetadataId)}/files`,
      { cache: "no-store" },
    );
    const payload = await response.json().catch(() => null) as { version?: number; files?: EvidenceFile[] } | null;
    if (!response.ok || !payload) throw new Error(readErrorMessage(payload));
    setEvidenceFiles(Array.isArray(payload.files) ? payload.files : []);
    if (typeof payload.version === "number") setVersion(payload.version);
    return payload;
  }

  const selectedCategory = useMemo(() => {
    return options?.categories.find((category) => category.category_id === categoryId);
  }, [categoryId, options]);

  const canSubmit =
    !isLoading &&
    !isSubmitting &&
    !isSubmitted &&
    options?.status !== "SEM_PERFIL_ACADEMICO" &&
    options?.status !== "SEM_REGRA_CURRICULAR" &&
    Boolean(options?.categories.length);
  const canConfirmSubmission =
    canSubmit && evidenceFiles.length >= 1 && evidenceFiles.length <= MAX_FILES && pendingFiles.length === 0;

  useEffect(() => {
    let isMounted = true;

    async function loadOptions() {
      setIsLoading(true);
      setFeedback(null);
      try {
        const response = await fetch("/sgi/api/academic/certificate-metadata", {
          cache: "no-store",
        });
        const payload: unknown = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(readErrorMessage(payload));
        }

        const loadedOptions = payload as MetadataOptions;
        if (!isMounted) {
          return;
        }
        setOptions(loadedOptions);
        setCategoryId(loadedOptions.categories[0]?.category_id ?? "");

        const draftResponse = await fetch(
          "/sgi/api/academic/certificate-metadata/current",
          { cache: "no-store" },
        );
        if (draftResponse.ok) {
          const draft = (await draftResponse.json()) as MetadataDraft;
          if (!isMounted) return;
          setMetadataId(draft.metadata_id);
          setVersion(draft.version);
          setCategoryId(draft.category_id);
          setSubtype(draft.subtype ?? "");
          setActivityTitle(draft.activity_title);
          setDeclaredHours(String(draft.declared_hours));
          setUnitCount(draft.unit_count == null ? "" : String(draft.unit_count));
          setRealizationMonth(String(draft.realization_month));
          setRealizationYear(String(draft.realization_year));
          setReferenceSemester(draft.reference_semester);
          setResponsibleInstitution(draft.responsible_institution);
          setProofType(draft.proof_type);
          setIsCorrection(draft.lifecycle_status === "CORRECTION");
          setProjectCondition(
            draft.project_condition === "COM_PROJETO" ||
              draft.project_condition === "SEM_PROJETO"
              ? draft.project_condition
              : "",
          );
          setProjectName(draft.project_name ?? "");
          setScholarshipCondition(
            draft.scholarship_condition === "COM_BOLSA" ||
              draft.scholarship_condition === "SEM_BOLSA"
              ? draft.scholarship_condition
              : "",
          );
          setFeedback({
            kind: "success",
            message: "Rascunho salvo retomado com a versão atual.",
          });
          await reloadEvidenceCollection(draft.metadata_id);
        }
      } catch (error) {
        if (!isMounted) {
          return;
        }
        setFeedback({
          kind: "error",
          message:
            error instanceof Error
              ? error.message
              : "Não foi possível carregar as opções de metadados.",
        });
      } finally {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    }

    loadOptions();
    window.addEventListener("sgi:academic-profile-updated", loadOptions);

    return () => {
      isMounted = false;
      window.removeEventListener("sgi:academic-profile-updated", loadOptions);
    };
  }, []);

  useEffect(() => () => ocrAbortRef.current?.abort(), []);

  function currentOcrFieldValue(field: OcrField): string {
    if (field === "activity_title") return activityTitle;
    if (field === "responsible_institution") return responsibleInstitution;
    if (field === "declared_hours") return declaredHours;
    if (field === "realization_month") return realizationMonth;
    return realizationYear;
  }

  function applyOcrSuggestion(suggestion: OcrSuggestion, force = false) {
    if (suggestion.state !== "FOUND" || suggestion.value === null) return;
    if (!force && currentOcrFieldValue(suggestion.field).trim()) return;
    const value = String(suggestion.value);
    if (suggestion.field === "activity_title") setActivityTitle(value);
    else if (suggestion.field === "responsible_institution") setResponsibleInstitution(value);
    else if (suggestion.field === "declared_hours") setDeclaredHours(value);
    else if (suggestion.field === "realization_month") setRealizationMonth(value);
    else setRealizationYear(value);
  }

  async function requestOcr(fileId: string) {
    if (!metadataId || version === null) return;
    ocrAbortRef.current?.abort();
    const controller = new AbortController();
    ocrAbortRef.current = controller;
    const requestedVersion = version;
    setOcrFileId(fileId);
    setOcrResult(null);
    setFeedback({ kind: "success", message: "OCR local em processamento. Você pode continuar pelo preenchimento manual." });
    try {
      const response = await fetch(`/sgi/api/academic/certificate-metadata/${encodeURIComponent(metadataId)}/files/${encodeURIComponent(fileId)}/ocr`, {
        method: "POST",
        headers: { "If-Match": `"${requestedVersion}"` },
        signal: controller.signal,
      });
      const payload = await response.json().catch(() => null) as OcrResult | null;
      if (!response.ok || !payload) throw new Error(readErrorMessage(payload));
      if (version !== requestedVersion || payload.base_version !== requestedVersion || metadataId !== payload.metadata_id || !evidenceFiles.some((file) => file.file_id === fileId)) {
        setFeedback({ kind: "conflict", message: "O rascunho ou o anexo mudou. As sugestões tardias foram descartadas." });
        return;
      }
      payload.suggestions.forEach((suggestion) => applyOcrSuggestion(suggestion));
      setOcrResult(payload);
      setFeedback({ kind: "success", message: payload.state === "NO_TEXT" ? "Nenhum texto útil foi encontrado. Continue manualmente." : "Sugestões locais recebidas. Revise cada valor antes de salvar." });
    } catch (error) {
      if (controller.signal.aborted) {
        setFeedback({ kind: "success", message: "OCR cancelado localmente. O preenchimento manual foi preservado." });
      } else {
        setFeedback({ kind: "error", message: error instanceof Error ? error.message : "O OCR falhou. Continue manualmente." });
      }
    } finally {
      if (ocrAbortRef.current === controller) ocrAbortRef.current = null;
      setOcrFileId(null);
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFeedback(null);

    if (!activityTitle.trim()) {
      setFeedback({ kind: "error", message: "Informe o nome da atividade." });
      return;
    }
    if (!selectedCategory) {
      setFeedback({ kind: "error", message: "Selecione uma categoria." });
      return;
    }
    if (selectedCategory?.requires_subtype && !subtype.trim()) {
      setFeedback({ kind: "error", message: "Informe o subtipo da atividade." });
      return;
    }
    const parsedUnitCount = unitCount ? Number(unitCount) : null;
    if (
      selectedCategory.requires_unit_count &&
      (!Number.isInteger(parsedUnitCount) || (parsedUnitCount ?? 0) < 1)
    ) {
      setFeedback({
        kind: "error",
        message: `Informe a quantidade de ${selectedCategory.calculation_unit}.`,
      });
      return;
    }

    const parsedHours = Number(declaredHours);
    if (!Number.isInteger(parsedHours) || parsedHours < 1 || parsedHours > 1000) {
      setFeedback({
        kind: "error",
        message: "Informe uma carga horária declarada entre 1 e 1000 horas.",
      });
      return;
    }

    const parsedMonth = Number(realizationMonth);
    if (!Number.isInteger(parsedMonth) || parsedMonth < 1 || parsedMonth > 12) {
      setFeedback({ kind: "error", message: "Informe um mês de realização válido." });
      return;
    }

    const parsedYear = Number(realizationYear);
    if (
      !Number.isInteger(parsedYear) ||
      parsedYear < 1950 ||
      parsedYear > currentYear() + 1
    ) {
      setFeedback({ kind: "error", message: "Informe um ano de realização válido." });
      return;
    }

    if (!/^\d{4}\.[12]$/.test(referenceSemester.trim())) {
      setFeedback({
        kind: "error",
        message: "Informe o semestre de referência no formato AAAA.1 ou AAAA.2.",
      });
      return;
    }

    if (!responsibleInstitution.trim()) {
      setFeedback({
        kind: "error",
        message: "Informe a instituição responsável.",
      });
      return;
    }

    if (!proofType.trim()) {
      setFeedback({ kind: "error", message: "Informe o tipo de comprovante." });
      return;
    }
    if (!projectCondition) {
      setFeedback({ kind: "error", message: "Informe se a atividade possui vínculo com projeto." });
      return;
    }
    if (projectCondition === "COM_PROJETO" && !projectName.trim()) {
      setFeedback({ kind: "error", message: "Informe o nome do projeto." });
      return;
    }
    if (!scholarshipCondition) {
      setFeedback({ kind: "error", message: "Informe se a atividade foi realizada com bolsa." });
      return;
    }
    const intent = (event.nativeEvent as SubmitEvent).submitter instanceof HTMLButtonElement
      ? ((event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement).value
      : "save";
    if (intent === "submit" && evidenceFiles.length < 1) {
      setFeedback({ kind: "error", message: "Anexe de 1 a 5 arquivos antes de submeter." });
      return;
    }

    setIsSubmitting(true);
    try {
      const metadataResponse = await fetch(metadataId ? `/sgi/api/academic/certificate-metadata/${encodeURIComponent(metadataId)}` : "/sgi/api/academic/certificate-metadata", {
        method: metadataId ? "PUT" : "POST",
        headers: {
          "Content-Type": "application/json",
          ...(metadataId && version ? { "If-Match": `"${version}"` } : {}),
        },
        body: JSON.stringify({
          activity_title: activityTitle.trim(),
          category_id: selectedCategory.category_id,
          subtype: subtype.trim() || null,
          unit_count: parsedUnitCount,
          declared_hours: parsedHours,
          realization_month: parsedMonth,
          realization_year: parsedYear,
          reference_semester: referenceSemester.trim(),
          responsible_institution: responsibleInstitution.trim(),
          proof_type: proofType.trim(),
          project_condition: projectCondition,
          project_name: projectCondition === "COM_PROJETO" ? projectName.trim() : null,
          scholarship_condition: scholarshipCondition,
        }),
      });
      const metadataPayload: unknown = await metadataResponse.json().catch(() => null);
      if (metadataResponse.status === 412) {
        setFeedback({ kind: "conflict", message: `${readErrorMessage(metadataPayload)} Seus campos locais foram preservados.` });
        requestAnimationFrame(() => feedbackRef.current?.focus());
        return;
      }
      if (!metadataResponse.ok) {
        setFeedback({ kind: "error", message: readErrorMessage(metadataPayload) });
        return;
      }
      if (
        typeof metadataPayload !== "object" ||
        metadataPayload === null ||
        !("metadata_id" in metadataPayload) ||
        typeof metadataPayload.metadata_id !== "string"
      ) {
        setFeedback({
          kind: "error",
          message: "Não foi possível identificar os metadados registrados.",
        });
        return;
      }
      setMetadataId(metadataPayload.metadata_id);
      const persistedVersion = "version" in metadataPayload && typeof metadataPayload.version === "number" ? metadataPayload.version : version;
      if (persistedVersion !== null) setVersion(persistedVersion);
      if (intent === "save") {
        setFeedback({ kind: "success", message: "Rascunho salvo. Você pode continuar editando antes da submissão." });
        return;
      }
      const submitResponse = await fetch(
        `/sgi/api/academic/certificate-metadata/${encodeURIComponent(
          metadataPayload.metadata_id,
        )}/submit`,
        {
          method: "POST",
          headers: { "If-Match": `"${persistedVersion}"` },
        },
      );
      const submitPayload: unknown = await submitResponse.json().catch(() => null);
      if (!submitResponse.ok) {
        setFeedback({ kind: "error", message: readErrorMessage(submitPayload) });
        return;
      }

      setFeedback({
        kind: "success",
        message:
          "Envio recebido pelo SGI. O certificado ficará disponível para análise docente, sem confirmação automática no IdUFF.",
      });
      if (persistedVersion !== null) setVersion(persistedVersion + 1);
      setIsSubmitted(true);
      window.dispatchEvent(new Event("sgi:certificate-submitted"));
    } catch {
      setFeedback({
        kind: "error",
        message: "Não foi possível alcançar o backend do SGI.",
      });
    } finally {
      setIsSubmitting(false);
    }
  }

  async function uploadPendingFiles() {
    if (!metadataId || version === null || pendingFiles.length === 0) {
      setFeedback({ kind: "error", message: "Salve o rascunho e selecione os arquivos antes de anexar." });
      return;
    }
    if (evidenceFiles.length + pendingFiles.length > MAX_FILES) {
      setFeedback({ kind: "error", message: "A coleção aceita de 1 a 5 arquivos." });
      return;
    }
    setIsSubmitting(true);
    let currentVersion = version;
    let completed = 0;
    try {
      for (const pending of pendingFiles) {
        const response = await fetch(`/sgi/api/academic/certificate-metadata/${encodeURIComponent(metadataId)}/file`, {
          method: "POST",
          headers: {
            "Content-Type": pending.file.type || "application/octet-stream",
            "X-SGI-Filename": pending.file.name,
            "If-Match": `"${currentVersion}"`,
            "Idempotency-Key": pending.idempotencyKey,
          },
          body: pending.file,
        });
        const payload = await response.json().catch(() => null);
        const collection = await reloadEvidenceCollection(metadataId);
        if (typeof collection.version === "number") currentVersion = collection.version;
        if (!response.ok) throw new Error(readErrorMessage(payload));
        completed += 1;
      }
      setPendingFiles([]);
      setFeedback({ kind: "success", message: `${completed} arquivo(s) anexado(s). Revise a coleção antes de submeter.` });
    } catch (error) {
      setPendingFiles((current) => current.slice(completed));
      setFeedback({ kind: "error", message: `${error instanceof Error ? error.message : "Falha no anexo."} ${completed} arquivo(s) permaneceram salvos no rascunho.` });
    } finally {
      setIsSubmitting(false);
    }
  }

  async function detachEvidence(fileId: string) {
    if (!metadataId || version === null) return;
    if (ocrFileId === fileId) ocrAbortRef.current?.abort();
    if (ocrResult?.file_id === fileId) setOcrResult(null);
    const response = await fetch(`/sgi/api/academic/certificate-metadata/${encodeURIComponent(metadataId)}/files/${encodeURIComponent(fileId)}`, {
      method: "DELETE", headers: { "If-Match": `"${version}"` },
    });
    const payload = response.status === 204 ? null : await response.json().catch(() => null);
    if (!response.ok) { setFeedback({ kind: "error", message: readErrorMessage(payload) }); return; }
    await reloadEvidenceCollection(metadataId);
    setFeedback({ kind: "success", message: "Arquivo removido da coleção editável. Revisões anteriores foram preservadas." });
  }

  async function reloadCurrentDraft() {
    if (!metadataId) return;
    const response = await fetch(`/sgi/api/academic/certificate-metadata/${encodeURIComponent(metadataId)}`, { cache: "no-store" });
    const payload = await response.json().catch(() => null) as Record<string, unknown> | null;
    if (!response.ok || !payload) { setFeedback({ kind: "error", message: readErrorMessage(payload) }); return; }
    setActivityTitle(String(payload.activity_title ?? ""));
    setCategoryId(String(payload.category_id ?? "")); setSubtype(String(payload.subtype ?? ""));
    setDeclaredHours(String(payload.declared_hours ?? "")); setUnitCount(payload.unit_count == null ? "" : String(payload.unit_count));
    setRealizationMonth(String(payload.realization_month ?? "")); setRealizationYear(String(payload.realization_year ?? ""));
    setReferenceSemester(String(payload.reference_semester ?? "")); setResponsibleInstitution(String(payload.responsible_institution ?? "")); setProofType(String(payload.proof_type ?? ""));
    setIsCorrection(payload.lifecycle_status === "CORRECTION");
    setProjectCondition(payload.project_condition === "COM_PROJETO" || payload.project_condition === "SEM_PROJETO" ? payload.project_condition : "");
    setProjectName(String(payload.project_name ?? ""));
    setScholarshipCondition(payload.scholarship_condition === "COM_BOLSA" || payload.scholarship_condition === "SEM_BOLSA" ? payload.scholarship_condition : "");
    if (typeof payload.version === "number") setVersion(payload.version);
    setFeedback({ kind: "success", message: "Versão atual carregada para revisão." });
  }

  async function withdrawSubmission() {
    if (!metadataId || version === null) return;
    const response = await fetch(`/sgi/api/academic/certificate-metadata/${encodeURIComponent(metadataId)}/withdraw`, { method: "POST", headers: { "If-Match": `"${version}"` } });
    const payload = await response.json().catch(() => null);
    if (response.status === 412) { setFeedback({ kind: "conflict", message: `${readErrorMessage(payload)} O formulário local foi preservado.` }); requestAnimationFrame(() => feedbackRef.current?.focus()); return; }
    if (!response.ok) { setFeedback({ kind: "error", message: readErrorMessage(payload) }); return; }
    setIsSubmitted(false);
    setFeedback({ kind: "success", message: "Submissão retirada. A ação ficou registrada e não representa decisão docente." });
    window.dispatchEvent(new Event("sgi:certificate-submitted"));
  }

  return (
    <form
      className="registration-form"
      aria-label="Metadados da submissão de certificado"
      onSubmit={handleSubmit}
      noValidate
    >
      <div>
        <p className="card-label">Submissão manual</p>
        <h2>Metadados do certificado</h2>
        <p className="field-hint">
          Esta etapa registra os dados obrigatórios da atividade e anexa o arquivo
          comprobatório ao contexto acadêmico do aluno.
        </p>
      </div>

      {options?.status === "SEM_PERFIL_ACADEMICO" ? (
        <p className="form-feedback error" role="alert">
          Complete seu perfil acadêmico antes de preencher metadados de certificado.
        </p>
      ) : null}

      {options?.status === "SEM_REGRA_CURRICULAR" || options?.categories.length === 0 ? (
        <p className="form-feedback error" role="alert">
          Não há categorias disponíveis para sua grade curricular nesta etapa.
        </p>
      ) : null}

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-activity-title">
            Nome da atividade
          </label>
          <input
            id="certificate-activity-title"
            value={activityTitle}
            onChange={(event) => setActivityTitle(event.target.value)}
            maxLength={160}
            required
          />
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-category">
            Categoria
          </label>
          <select
            id="certificate-category"
            value={categoryId}
            onChange={(event) => {
              setCategoryId(event.target.value);
              setSubtype("");
              setUnitCount("");
            }}
            disabled={isLoading || !options?.categories.length}
            required
          >
            <option value="">Selecione uma categoria</option>
            {options?.categories.map((category) => (
              <option key={category.category_id} value={category.category_id}>
                {category.name}
              </option>
            ))}
          </select>
        </div>

        {selectedCategory ? (
          <div className="form-feedback success">
            <strong>Regra desta categoria:</strong>{" "}
            {selectedCategory.description ?? selectedCategory.rule_text}
            <br />
            <span>{selectedCategory.rule_text}.</span>{" "}
            <span>
              A categoria e a carga efetivas dependem da análise docente.
            </span>
          </div>
        ) : null}

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-subtype">
            Subtipo
          </label>
          <select
            id="certificate-subtype"
            value={subtype}
            onChange={(event) => setSubtype(event.target.value)}
            disabled={!selectedCategory?.subtypes.length}
            required={selectedCategory?.requires_subtype}
          >
            <option value="">Selecione uma subcategoria</option>
            {selectedCategory?.subtypes.map((subcategory) => (
              <option key={subcategory} value={subcategory}>
                {subcategory}
              </option>
            ))}
          </select>
          <p className="field-hint">
            {selectedCategory?.requires_subtype
              ? "Selecione uma das subcategorias ativas da categoria."
              : selectedCategory?.subtypes.length
                ? "A subcategoria é opcional para esta categoria."
                : "Não aplicável às categorias disponíveis nesta versão."}
          </p>
        </div>

        {selectedCategory?.requires_unit_count ? (
          <div className="form-field">
            <label className="field-label" htmlFor="certificate-unit-count">
              Quantidade de {selectedCategory.calculation_unit}
            </label>
            <input
              id="certificate-unit-count"
              type="number"
              min={1}
              max={1000}
              value={unitCount}
              onChange={(event) => setUnitCount(event.target.value)}
              required
            />
          </div>
        ) : null}

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-hours">
            Carga horária declarada
          </label>
          <input
            id="certificate-hours"
            type="number"
            min={1}
            max={1000}
            value={declaredHours}
            onChange={(event) => setDeclaredHours(event.target.value)}
            required
          />
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-month">
            Mês de realização
          </label>
          <input
            id="certificate-month"
            type="number"
            min={1}
            max={12}
            value={realizationMonth}
            onChange={(event) => setRealizationMonth(event.target.value)}
            required
          />
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-year">
            Ano de realização
          </label>
          <input
            id="certificate-year"
            type="number"
            min={1950}
            max={currentYear() + 1}
            value={realizationYear}
            onChange={(event) => setRealizationYear(event.target.value)}
            required
          />
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-semester">
            Semestre de referência
          </label>
          <input
            id="certificate-semester"
            placeholder="2026.1"
            value={referenceSemester}
            onChange={(event) => setReferenceSemester(event.target.value)}
            required
          />
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-institution">
            Instituição responsável
          </label>
          <input
            id="certificate-institution"
            value={responsibleInstitution}
            onChange={(event) => setResponsibleInstitution(event.target.value)}
            maxLength={160}
            required
          />
        </div>

        <fieldset className="form-field">
          <legend className="field-label">Vínculo com projeto</legend>
          <label>
            <input
              type="radio"
              name="project-condition"
              value="COM_PROJETO"
              checked={projectCondition === "COM_PROJETO"}
              onChange={() => setProjectCondition("COM_PROJETO")}
              required
            />
            Com projeto
          </label>
          <label>
            <input
              type="radio"
              name="project-condition"
              value="SEM_PROJETO"
              checked={projectCondition === "SEM_PROJETO"}
              onChange={() => {
                setProjectCondition("SEM_PROJETO");
                setProjectName("");
              }}
              required
            />
            Sem projeto
          </label>
        </fieldset>

        {projectCondition === "COM_PROJETO" ? (
          <div className="form-field">
            <label className="field-label" htmlFor="certificate-project-name">
              Nome do projeto
            </label>
            <input
              id="certificate-project-name"
              value={projectName}
              onChange={(event) => setProjectName(event.target.value)}
              maxLength={160}
              required
            />
          </div>
        ) : null}

        <fieldset className="form-field">
          <legend className="field-label">Condição de bolsa</legend>
          <label>
            <input
              type="radio"
              name="scholarship-condition"
              value="COM_BOLSA"
              checked={scholarshipCondition === "COM_BOLSA"}
              onChange={() => setScholarshipCondition("COM_BOLSA")}
              required
            />
            Com bolsa
          </label>
          <label>
            <input
              type="radio"
              name="scholarship-condition"
              value="SEM_BOLSA"
              checked={scholarshipCondition === "SEM_BOLSA"}
              onChange={() => setScholarshipCondition("SEM_BOLSA")}
              required
            />
            Sem bolsa
          </label>
        </fieldset>

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-proof-type">
            Tipo de comprovante
          </label>
          <input
            id="certificate-proof-type"
            value={proofType}
            onChange={(event) => setProofType(event.target.value)}
            maxLength={80}
            required
          />
        </div>

        <div className="form-field">
          <label className="field-label" htmlFor="certificate-file">
            Arquivo comprobatório
          </label>
          <input
            id="certificate-file"
            type="file"
            accept={ACCEPTED_FILE_TYPES}
            multiple
            onChange={(event) => {
              const selected = Array.from(event.target.files ?? []);
              if (evidenceFiles.length + selected.length > MAX_FILES) {
                setFeedback({ kind: "error", message: "Selecione no máximo cinco arquivos considerando os já anexados." });
                event.target.value = "";
                return;
              }
              const oversized = selected.find((file) => file.size > MAX_FILE_SIZE_BYTES);
              if (oversized) {
                setFeedback({ kind: "error", message: `${oversized.name}: cada arquivo deve ter no máximo 2 MB.` });
                event.target.value = "";
                return;
              }
              try {
                setPendingFiles(
                  selected.map((file) => ({
                    file,
                    idempotencyKey: createIdempotencyKey(),
                  })),
                );
              } catch (error) {
                setPendingFiles([]);
                setFeedback({
                  kind: "error",
                  message:
                    error instanceof Error
                      ? error.message
                      : "Não foi possível preparar o arquivo para envio.",
                });
                event.target.value = "";
              }
            }}
          />
          <p className="field-hint">
            Selecione de 1 a 5 arquivos PDF, JPG, JPEG ou PNG. Cada arquivo pode ter
            no máximo 2 MB. Em correção, mudanças afetam apenas a coleção editável.
          </p>
          {pendingFiles.length ? (
            <div aria-live="polite">
              <strong>Seleção ainda não enviada</strong>
              <ul>{pendingFiles.map((pending) => (
                <li key={pending.idempotencyKey}>
                  {pending.file.name} ({Math.ceil(pending.file.size / 1000)} kB){" "}
                  <button type="button" onClick={() => setPendingFiles((current) => current.filter((item) => item.idempotencyKey !== pending.idempotencyKey))}>
                    Remover {pending.file.name} da seleção
                  </button>
                </li>
              ))}</ul>
            </div>
          ) : null}
          {evidenceFiles.length ? (
            <div aria-live="polite">
              <strong>Coleção anexada ({evidenceFiles.length}/{MAX_FILES})</strong>
              <ol>{evidenceFiles.map((file) => (
                <li key={file.file_id}>
                  <a href={`/sgi/api/academic/certificate-metadata/${encodeURIComponent(metadataId ?? "")}/files/${encodeURIComponent(file.file_id)}`}>{file.original_filename}</a>{" "}
                  ({Math.ceil(file.size_bytes / 1000)} kB){" "}
                  <button type="button" disabled={isSubmitting || isSubmitted} onClick={() => detachEvidence(file.file_id)}>
                    Remover {file.original_filename} da coleção
                  </button>
                  {" "}
                  <button type="button" disabled={isSubmitting || isSubmitted || ocrFileId !== null} onClick={() => requestOcr(file.file_id)}>
                    {ocrFileId === file.file_id ? "Processando OCR..." : `Usar OCR em ${file.original_filename}`}
                  </button>
                </li>
              ))}</ol>
              {ocrFileId ? <button type="button" onClick={() => ocrAbortRef.current?.abort()}>Cancelar OCR</button> : null}
              {ocrResult ? (
                <section aria-live="polite" aria-label="Sugestões do OCR">
                  <h3>Sugestões do OCR</h3>
                  <p>Resultado {ocrResult.state.toLowerCase()} em {ocrResult.duration_ms} ms. Nada será submetido automaticamente.</p>
                  <ul>{ocrResult.suggestions.map((suggestion) => (
                    <li key={suggestion.field}>
                      <strong>{suggestion.field}</strong>: {suggestion.state === "FOUND" ? String(suggestion.value) : suggestion.state === "CONFLICT" ? "valores divergentes; campo preservado" : "valor ambíguo; campo preservado"}
                      {` (arquivo ${evidenceFiles.find((file) => file.file_id === suggestion.file_id)?.original_filename ?? suggestion.file_id}, página(s) ${suggestion.pages.join(", ")})`}
                      {suggestion.state === "FOUND" && currentOcrFieldValue(suggestion.field).trim() ? (
                        <> <button type="button" onClick={() => applyOcrSuggestion(suggestion, true)}>Usar sugestão</button></>
                      ) : null}
                    </li>
                  ))}</ul>
                </section>
              ) : null}
            </div>
          ) : <p>Nenhum arquivo anexado ao rascunho.</p>}
        </div>

        <button type="submit" name="intent" value="save" disabled={!canSubmit}>
          {isSubmitting ? "Salvando..." : metadataId ? "Salvar alterações" : "Salvar rascunho"}
        </button>
        <button type="button" onClick={uploadPendingFiles} disabled={!canSubmit || !metadataId || pendingFiles.length === 0}>
          {isSubmitting ? "Anexando..." : "Anexar arquivos selecionados"}
        </button>
        <button type="submit" name="intent" value="submit" disabled={!canConfirmSubmission}>
          {isSubmitting ? "Confirmando envio..." : isCorrection ? "Confirmar reenvio" : "Submeter certificado"}
        </button>
        {isSubmitted ? <button type="button" onClick={withdrawSubmission}>Retirar submissão</button> : null}

        {isLoading ? (
          <p className="form-feedback success" role="status">
            Carregando opções de submissão...
          </p>
        ) : null}

        {feedback ? (
          <div>
          <p
            ref={feedbackRef}
            tabIndex={feedback.kind === "error" ? -1 : undefined}
            className={`form-feedback ${feedback.kind === "success" ? "success" : "error"}`}
            role={feedback.kind === "success" ? "status" : "alert"}
          >
            {feedback.message}
          </p>
          {feedback.kind === "conflict" ? <button type="button" onClick={reloadCurrentDraft}>Carregar versão atual para revisar</button> : null}
          </div>
        ) : null}
    </form>
  );
}
