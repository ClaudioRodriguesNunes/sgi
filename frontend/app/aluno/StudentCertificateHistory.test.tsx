import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { StudentCertificateHistory } from "./StudentCertificateHistory";

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
  };
}

function historyResponse(items: unknown[], nextCursor: string | null = null) {
  return jsonResponse(200, {
    items,
    page: { page_size: 25, has_more: nextCursor !== null, next_cursor: nextCursor },
    query_definition: {
      report_type: "STUDENT_CERTIFICATE_HISTORY",
      filters: { q: null, reference_semester: null, category_id: null, docente_status: null, institutional_status: null, page_size: 25 },
      order: ["submitted_at:desc", "certificate_id:desc"],
      reference_at: "2026-10-06T12:00:00Z",
    },
    metric: { name: "PAGE_ITEMS", unit: "CERTIFICATES", value: items.length },
  });
}

const certificatePayload = {
  certificate_id: "cert-1",
  category_nature: "AC",
  subtype: "Curso",
  activity_title: "Semana Acadêmica de Computação",
  declared_hours: 12,
  realization_month: 4,
  realization_year: 2026,
  reference_semester: "2026.1",
  responsible_institution: "Instituto de Computação",
  proof_type: "Certificado digital",
  original_filename: "certificado.pdf",
  docente_status: "SUBMETIDO",
  institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
  submitted_at: "2026-04-01T12:02:00+00:00",
  revision_id: "revision-1",
  revision_number: 1,
  project_condition: "SEM_PROJETO",
  project_name: null,
  scholarship_condition: "SEM_BOLSA",
};

const historyItem = {
  certificate_id: "cert-1",
  current_revision_id: "revision-1",
  revision_number: 1,
  student: { user_id: "student-1", name: "Aluna", enrollment: "202611001" },
  course: { course_id: "course-1", code: "CCOMP", name: "Ciência da Computação" },
  grade: { grade_id: "grade-1", name: "Grade curricular V0" },
  category: { category_id: "AC_ANTIGA_01", nature: "AC", subtype: "Curso" },
  activity_title: certificatePayload.activity_title,
  declared_hours: certificatePayload.declared_hours,
  reference_semester: certificatePayload.reference_semester,
  docente_status: certificatePayload.docente_status,
  institutional_status: certificatePayload.institutional_status,
  submitted_at: certificatePayload.submitted_at,
  decided_at: null,
};

const revisionPayload = {
  revision_id: "revision-1",
  certificate_id: "cert-1",
  revision_number: 1,
  author_user_id: "student-1",
  submitted_at: certificatePayload.submitted_at,
  file_id: "file-1",
  original_filename: certificatePayload.original_filename,
  activity_title: certificatePayload.activity_title,
  category_id: "AC_ANTIGA_01",
  category_nature: "AC",
  subtype: "Curso",
  declared_hours: certificatePayload.declared_hours,
  realization_month: certificatePayload.realization_month,
  realization_year: certificatePayload.realization_year,
  reference_semester: certificatePayload.reference_semester,
  responsible_institution: certificatePayload.responsible_institution,
  proof_type: certificatePayload.proof_type,
  project_condition: certificatePayload.project_condition,
  project_name: certificatePayload.project_name,
  scholarship_condition: certificatePayload.scholarship_condition,
  is_current: true,
  files: [],
};

describe("StudentCertificateHistory", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("exibe estado de carregamento enquanto busca certificados submetidos", () => {
    const fetchMock = vi.fn().mockReturnValue(new Promise(() => undefined));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);

    expect(
      screen.getByText("Carregando certificados submetidos..."),
    ).toHaveAttribute("role", "status");
  });

  it("lista certificados submetidos sem depender de campos internos", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(historyResponse([historyItem]))
      .mockResolvedValueOnce(jsonResponse(200, [revisionPayload]))
      .mockResolvedValueOnce(jsonResponse(200, []));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);

    expect(
      await screen.findByText(/semana acadêmica de computação/i),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ver detalhes" }));
    expect(await screen.findByText("Instituto de Computação")).toBeInTheDocument();
    expect(
      screen.getByText(/atividades complementares · curso/i),
    ).toBeInTheDocument();
    expect(screen.getByText("Instituto de Computação")).toBeInTheDocument();
    expect(screen.getByText("04/2026")).toBeInTheDocument();
    expect(screen.getByText("Certificado digital")).toBeInTheDocument();
    expect(screen.getByText(/certificado.pdf/i)).toBeInTheDocument();
    expect(
      screen.getByText("Enviado para análise docente"),
    ).toBeInTheDocument();
    expect(screen.getByText("Eixo docente")).toBeInTheDocument();
    expect(
      screen.getByText("Aguardando análise manual. Não representa confirmação no IdUFF."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Sem encaminhamento institucional"),
    ).toBeInTheDocument();
    expect(screen.getByText("Eixo institucional")).toBeInTheDocument();
    expect(
      screen.getByText("Ainda sem encaminhamento ou confirmação acadêmica institucional."),
    ).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/sgi/api/academic/certificates/history?page_size=25", {
      cache: "no-store",
    });
  });

  it("traduz estados institucionais de acompanhamento sem colapsar aprovação docente", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      historyResponse([
        {
          ...historyItem,
          certificate_id: "cert-aguardando",
          docente_status: "VALIDADO",
          institutional_status: "AGUARDANDO_CONFIRMACAO_IDUFF",
        },
        {
          ...historyItem,
          certificate_id: "cert-confirmado",
          activity_title: "Projeto de Extensão",
          docente_status: "VALIDADO_PARCIAL",
          institutional_status: "CONFIRMADO_ACADEMICAMENTE",
        },
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);

    expect(
      await screen.findByText("Aguardando confirmação do IdUFF"),
    ).toBeInTheDocument();
    expect(screen.getByText("Confirmado academicamente")).toBeInTheDocument();
    expect(
      screen.getByText("Validado pela professora"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Validado parcialmente pela professora"),
    ).toBeInTheDocument();
    expect(
      screen.getAllByText(
        "Aprovação docente não representa confirmação acadêmica no IdUFF.",
      ),
    ).toHaveLength(2);
    expect(
      screen.getByText("Aprovado no eixo docente e aguardando confirmação do IdUFF."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Confirmação acadêmica registrada manualmente no SGI."),
    ).toBeInTheDocument();
  });

  it("mantém os eixos separados sem prometer validação ou confirmação automática", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(historyResponse([historyItem]));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);

    expect(await screen.findByText("Eixo docente")).toBeInTheDocument();
    expect(screen.getByText("Eixo institucional")).toBeInTheDocument();
    expect(
      screen.queryByText(/confirmado automaticamente/i),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/validado pela professora/i)).not.toBeInTheDocument();
  });

  it("envia filtros normalizados para a consulta de histórico", async () => {
    const fetchMock = vi.fn().mockResolvedValue(historyResponse([]));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);
    await screen.findByText(/nenhum certificado submetido/i);
    fireEvent.change(screen.getByLabelText("Buscar no histórico"), { target: { value: "curso" } });
    fireEvent.change(screen.getByLabelText("Semestre"), { target: { value: "2026.1" } });
    fireEvent.change(screen.getByLabelText("Estado docente"), { target: { value: "VALIDADO" } });

    await waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/certificates/history?page_size=25&q=curso&reference_semester=2026.1&docente_status=VALIDADO",
      { cache: "no-store" },
    ));
  });

  it("transporta o cursor retornado para a próxima página", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(historyResponse([historyItem], "opaque-next-cursor"))
      .mockResolvedValueOnce(historyResponse([]));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);
    await screen.findByRole("button", { name: "Carregar próxima página" });
    fireEvent.click(screen.getByRole("button", { name: "Carregar próxima página" }));

    await waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/certificates/history?page_size=25&cursor=opaque-next-cursor",
      { cache: "no-store" },
    ));
  });

  it("exibe estado vazio quando não há certificados submetidos", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(historyResponse([]));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);

    expect(
      await screen.findByText(/nenhum certificado submetido/i),
    ).toBeInTheDocument();
  });

  it("exibe erro acessível quando a listagem falha", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(500, {
        detail: "Falha controlada",
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Falha controlada");
  });

  it("exibe erro acessível quando a resposta 200 vem malformada", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, { certificates: [] }));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Resposta inesperada ao carregar certificados submetidos.",
    );
    expect(
      screen.queryByText(/nenhum certificado submetido/i),
    ).not.toBeInTheDocument();
  });

  it("exibe erro acessível quando a resposta 200 contém item malformado", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(historyResponse([{ certificate_id: "cert-1" }]));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Resposta inesperada ao carregar certificados submetidos.",
    );
    expect(
      screen.queryByText(/nenhum certificado submetido/i),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/undefined/i),
    ).not.toBeInTheDocument();
  });

  it("rejeita item legado ACEX fora do contrato ativo do histórico do aluno", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      historyResponse([
        {
          ...historyItem,
          category: { ...historyItem.category, nature: "ACEX" },
          activity_title: "Registro legado de extensão",
        },
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentCertificateHistory />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Resposta inesperada ao carregar certificados submetidos.",
    );
    expect(
      screen.queryByText(/atividades complementares de extensão/i),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/registro legado de extensão/i),
    ).not.toBeInTheDocument();
  });
});
