import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { StudentSubmissionWorkspace } from "./StudentSubmissionWorkspace";

function response(status: number, body: unknown) {
  return { ok: status >= 200 && status < 300, status, json: vi.fn().mockResolvedValue(body) };
}

const binding = { status: "CONFIRMED", course_id: "course-1", current_grade_id: "grade-1" };
const activities = [{ activity_id: "activity-1", name: "Semana Acadêmica", description: "Atividade", required_hours: 20, state: "ACTIVE" }];
const catalog = { version: { activity_version_id: "version-1", version_number: 1, checksum: "sha256:abc" }, items: [], global_rules: [{ rule_kind: "HOURS", rule_content: { max: 20 } }] };

describe("StudentSubmissionWorkspace", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it("bloqueia Submissão antes do vínculo confirmado", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(response(200, { ...binding, status: "PENDING_CONFIRMATION" })));
    render(<StudentSubmissionWorkspace />);
    expect(await screen.findByText(/só pode ser iniciada após o vínculo estar CONFIRMED/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/observações/i)).not.toBeInTheDocument();
  });

  it("cria, anexa e envia Submissão com Observações opcionais", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(200, binding))
      .mockResolvedValueOnce(response(200, activities))
      .mockResolvedValueOnce(response(200, []))
      .mockResolvedValueOnce(response(200, catalog))
      .mockResolvedValueOnce(response(201, { submission_id: "sub-1", status: "DRAFT", state_version: 0, recognized_hours: 0, course_id: "course-1", grade_id: "grade-1", activity_id: "activity-1", activity_version_id: "version-1" }))
      .mockResolvedValueOnce(response(201, { evidence_id: "ev-1", original_filename: "certificado.pdf" }))
      .mockResolvedValueOnce(response(200, { submission_id: "sub-1", status: "SUBMITTED", state_version: 2, recognized_hours: 0, course_id: "course-1", grade_id: "grade-1", activity_id: "activity-1", activity_version_id: "version-1" }));
    vi.stubGlobal("fetch", fetchMock);
    render(<StudentSubmissionWorkspace />);
    await screen.findByRole("option", { name: /semana acadêmica/i });
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText(/AC \/ Atividade/i), "activity-1");
    await user.type(screen.getByLabelText(/carga horária declarada/i), "8");
    await user.type(screen.getByLabelText(/mês de realização/i), "4");
    await user.type(screen.getByLabelText(/ano de realização/i), "2026");
    await user.type(screen.getByLabelText(/semestre de referência/i), "2026.1");
    await user.type(screen.getByLabelText(/instituição ou projeto responsável/i), "UFF");
    await user.type(screen.getByLabelText(/tipo do comprovante/i), "PDF");
    await user.type(screen.getByLabelText(/observações/i), "Observação opcional");
    await user.upload(screen.getByLabelText(/comprovante digital/i), new File(["%PDF-1.7 evidence"], "certificado.pdf", { type: "application/pdf" }));
    await user.click(screen.getByRole("button", { name: /criar e enviar submissão/i }));
    expect(await screen.findByText(/submissão enviada para análise/i)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/evidence"))).toBe(true);
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/submit"))).toBe(true);
    const createCall = fetchMock.mock.calls[4];
    expect(JSON.parse(createCall[1].body)).toEqual(expect.objectContaining({ observations: "Observação opcional", activity_id: "activity-1", activity_version_id: "version-1" }));
  });

  it("rejeita upload inválido antes de chamar a API", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response(200, binding)).mockResolvedValueOnce(response(200, activities)).mockResolvedValueOnce(response(200, [])).mockResolvedValueOnce(response(200, catalog));
    vi.stubGlobal("fetch", fetchMock);
    render(<StudentSubmissionWorkspace />);
    await screen.findByRole("option", { name: /semana acadêmica/i });
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText(/AC \/ Atividade/i), "activity-1");
    await user.upload(screen.getByLabelText(/comprovante digital/i), new File(["texto"], "fraude.pdf", { type: "application/pdf" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/conteúdo do arquivo não corresponde/i);
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("responde somente aos itens solicitados e envia o comprovante na mesma operação", async () => {
    const pending = {
      submission_id: "sub-1",
      status: "NEEDS_INFORMATION",
      state_version: 3,
      course_id: "course-1",
      grade_id: "grade-1",
      activity_id: "activity-1",
      activity_version_id: "version-1",
      form_data: {
        activity_title: "Semana Acadêmica",
        declared_hours: 8,
        realization_month: 4,
        realization_year: 2026,
        reference_semester: "2026.1",
        institution: "UFF",
        proof_type: "Certificado",
      },
      observations: "Observação original",
      recognized_hours: 0,
      decision_reason: "",
      created_at: "2026-01-01T00:00:00Z",
      submitted_at: "2026-01-01T00:00:00Z",
      decided_at: null,
    };
    const fetchMock = vi.fn((input: RequestInfo | URL, _init?: RequestInit) => {
      const path = String(input);
      if (path.endsWith("/binding")) return Promise.resolve(response(200, binding));
      if (path.endsWith("/activities")) return Promise.resolve(response(200, activities));
      if (path === "/sgi/api/academic/submissions") return Promise.resolve(response(200, [pending]));
      if (path.endsWith("/catalog")) return Promise.resolve(response(200, catalog));
      if (path.endsWith("/complement-requests")) return Promise.resolve(response(200, [{ request_id: "req-1", requested_form_fields: ["institution"], request_evidence: true, request_observations: false, instruction: "Envie um certificado legível e corrija a instituição.", round_number: 1, response_id: null }]));
      if (path.endsWith("/evidence")) return Promise.resolve(response(200, [{ evidence_id: "ev-1", original_filename: "antigo.pdf", size_bytes: 10, mime_type: "application/pdf" }]));
      if (path.endsWith("/complement")) return Promise.resolve(response(200, { ...pending, status: "UNDER_REVIEW", state_version: 4, form_data: { ...pending.form_data, institution: "UFF atualizada" } }));
      return Promise.resolve(response(404, { detail: "not found" }));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<StudentSubmissionWorkspace />);
    expect(await screen.findByText(/Complementação solicitada pelo Professor/i)).toBeInTheDocument();
    const user = userEvent.setup();
    expect(screen.getByLabelText(/carga horária declarada/i)).toBeDisabled();
    const institution = screen.getByLabelText(/instituição ou projeto responsável/i);
    expect(institution).toHaveValue("UFF");
    expect(institution).not.toBeDisabled();
    await user.clear(institution);
    await user.type(institution, "UFF atualizada");
    await user.upload(screen.getByLabelText(/novo comprovante solicitado/i), new File(["%PDF-1.7 legível"], "novo.pdf", { type: "application/pdf" }));
    await user.click(screen.getByRole("button", { name: /enviar complemento/i }));
    expect(await screen.findByText(/complemento enviado na mesma submissão/i)).toBeInTheDocument();
    const complementCall = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/complement"));
    expect(complementCall).toBeDefined();
    const payload = JSON.parse(complementCall?.[1]?.body as string);
    expect(payload.request_id).toBe("req-1");
    expect(payload.form_data).toEqual({ institution: "UFF atualizada" });
    expect(payload.evidence.original_filename).toBe("novo.pdf");
    expect(fetchMock.mock.calls.some(([url, options]) => String(url).endsWith("/evidence") && (options as RequestInit | undefined)?.method === "POST")).toBe(false);
  });

  it("exige seleção explícita quando há mais de um rascunho ou pendência", async () => {
    const submissions = [
      { submission_id: "draft-1", status: "DRAFT", activity_id: "activity-1", activity_version_id: "version-1", course_id: "course-1", grade_id: "grade-1", form_data: {}, observations: null, state_version: 1, recognized_hours: 0, decision_reason: null, created_at: "2026-01-01T00:00:00Z", submitted_at: null, decided_at: null },
      { submission_id: "pending-2", status: "NEEDS_INFORMATION", activity_id: "activity-2", activity_version_id: "version-2", course_id: "course-1", grade_id: "grade-old", form_data: { institution: "UFF" }, observations: null, state_version: 2, recognized_hours: 0, decision_reason: null, created_at: "2026-01-01T00:00:00Z", submitted_at: "2026-01-01T00:00:00Z", decided_at: null },
    ];
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path.endsWith("/binding")) return Promise.resolve(response(200, binding));
      if (path.endsWith("/activities")) return Promise.resolve(response(200, activities));
      if (path === "/sgi/api/academic/submissions") return Promise.resolve(response(200, submissions));
      if (path.endsWith("/complement-requests")) return Promise.resolve(response(200, [{ request_id: "req-2", requested_form_fields: ["institution"], request_evidence: false, request_observations: false, instruction: "Corrija a instituição.", round_number: 1, response_id: null }]));
      if (path.endsWith("/evidence")) return Promise.resolve(response(200, []));
      return Promise.resolve(response(404, { detail: "not found" }));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<StudentSubmissionWorkspace />);
    const selector = await screen.findByLabelText("Submissão em edição");
    expect(screen.getByText(/selecione uma submissão para continuar/i)).toBeInTheDocument();
    await userEvent.setup().selectOptions(selector, "pending-2");
    expect(await screen.findByRole("button", { name: /enviar complemento/i })).toBeInTheDocument();
    expect(screen.getByLabelText(/instituição ou projeto responsável/i)).toHaveValue("UFF");
  });

  it("permite responder uma pendência histórica mesmo sem vínculo ou catálogo atual", async () => {
    const pending = { submission_id: "pending-history", status: "NEEDS_INFORMATION", activity_id: "activity-old", activity_version_id: "version-old", course_id: "course-1", grade_id: "grade-old", form_data: { institution: "UFF" }, observations: null, state_version: 2, recognized_hours: 0, decision_reason: null, created_at: "2025-01-01T00:00:00Z", submitted_at: "2025-01-01T00:00:00Z", decided_at: null };
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path.endsWith("/binding")) return Promise.resolve(response(200, { ...binding, status: "PENDING_CONFIRMATION" }));
      if (path === "/sgi/api/academic/submissions") return Promise.resolve(response(200, [pending]));
      if (path.endsWith("/complement-requests")) return Promise.resolve(response(200, [{ request_id: "req-history", requested_form_fields: ["institution"], request_evidence: false, request_observations: false, instruction: "Corrija a instituição.", round_number: 2, response_id: null }]));
      if (path.endsWith("/evidence")) return Promise.resolve(response(200, []));
      return Promise.resolve(response(404, { detail: "catálogo indisponível" }));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<StudentSubmissionWorkspace />);
    expect(await screen.findByText(/complementação solicitada pelo professor/i)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /enviar complemento/i })).toBeInTheDocument();
    expect(screen.getByLabelText(/instituição ou projeto responsável/i)).toHaveValue("UFF");
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/catalog"))).toBe(false);
  });
});
