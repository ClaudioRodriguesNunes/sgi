import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { StudentDashboard } from "./StudentDashboard";

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
  };
}

function breakdown({
  declared,
  approved = 0,
  awaiting = 0,
  confirmed = 0,
  refused = 0,
}: {
  declared: number;
  approved?: number;
  awaiting?: number;
  confirmed?: number;
  refused?: number;
}) {
  return [
    {
      key: "declared",
      label: "Declaradas",
      hours: declared,
      description:
        "Certificados submetidos pelo aluno; ainda não equivalem a aprovação.",
    },
    {
      key: "approved",
      label: "Aprovadas",
      hours: approved,
      description: "Horas dependentes da análise docente da atividade.",
    },
    {
      key: "awaiting_confirmation",
      label: "Aguardando confirmação institucional",
      hours: awaiting,
      description:
        "Horas aprovadas pela professora e ainda pendentes de confirmação.",
    },
    {
      key: "confirmed",
      label: "Confirmadas academicamente",
      hours: confirmed,
      description: "Horas confirmadas no registro institucional.",
    },
    {
      key: "refused",
      label: "Recusadas",
      hours: refused,
      description: "Horas recusadas e não contabilizadas como cumprimento.",
    },
  ];
}

const dashboardPayload = {
  status: "SEM_PROGRESSO",
  course_id: "curso-ciencia-computacao",
  course_name: "Ciência da Computação",
  grade_id: "grade-ciencia-computacao-v0",
  grade_name: "Grade curricular V0",
  admission_year: 2026,
  current_period: 2,
  academic_status: "ATIVO",
  requires_ac: true,
  totals: [
    {
      nature: "AC",
      required_hours: 32,
      declared_hours: 12,
      approved_hours: 0,
      awaiting_confirmation_hours: 0,
      confirmed_hours: 0,
      refused_hours: 0,
      missing_hours: 32,
      mandatory: true,
      breakdown: breakdown({ declared: 12 }),
    },
  ],
};

describe("StudentDashboard", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("exibe estado de carregamento enquanto busca o resumo do painel", () => {
    const fetchMock = vi.fn().mockReturnValue(new Promise(() => undefined));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentDashboard />);

    expect(screen.getByText("Carregando painel curricular...")).toHaveAttribute(
      "role",
      "status",
    );
  });

  it("exibe totais curriculares sem transformar submissão em aprovação", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(jsonResponse(200, dashboardPayload));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentDashboard />);

    expect(await screen.findByText("Ciência da Computação")).toBeInTheDocument();
    expect(screen.getByText("Grade curricular V0")).toBeInTheDocument();
    expect(screen.getByText("Atividades Complementares")).toBeInTheDocument();
    expect(screen.getAllByText("32h")).toHaveLength(2);
    expect(screen.getAllByText("12h")).toHaveLength(2);
    expect(screen.getAllByText("0h").length).toBeGreaterThanOrEqual(5);
    expect(
      screen.getAllByText("Detalhamento por natureza das horas"),
    ).toHaveLength(1);
    expect(
      screen.getAllByText("Aguardando confirmação institucional").length,
    ).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText("Aguardando IdUFF")).not.toBeInTheDocument();
    expect(screen.getAllByText("Declaradas")).toHaveLength(2);
    expect(
      screen.getByText(/requisito docente pendente: faltam 32h/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/certificados apenas submetidos entram como horas declaradas/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/confirmado automaticamente/i)).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/sgi/api/academic/student-dashboard", {
      cache: "no-store",
    });
  });

  it("prefere métricas versionadas e preserva inconclusão e drill-down próprio", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(200, {
        ...dashboardPayload,
        metrics: [
          {
            key: "REQUIRED_HOURS",
            label: "Carga exigida",
            unit: "HOURS",
            value: 32,
            state: "COMPLETE",
            drill_down: {
              kind: "STUDENT_CERTIFICATE_HISTORY",
              href: "/aluno#student-certificate-history",
            },
          },
          {
            key: "CALCULATED_HOURS",
            label: "Carga calculada",
            unit: "HOURS",
            value: null,
            state: "INCONCLUSIVE",
            drill_down: null,
          },
        ],
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentDashboard />);

    expect(await screen.findByText("Carga exigida")).toBeInTheDocument();
    expect(screen.getByText("32h")).toBeInTheDocument();
    expect(screen.getByText("Inconclusivo")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Consultar histórico relacionado" }),
    ).toHaveAttribute("href", "/sgi/aluno#student-certificate-history");
    expect(screen.queryByText("Atividades Complementares")).not.toBeInTheDocument();
  });

  it("orienta quando não há perfil ou regra para exibir totais", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(200, {
        status: "SEM_PERFIL_ACADEMICO",
        course_id: null,
        course_name: null,
        grade_id: null,
        grade_name: null,
        admission_year: null,
        current_period: null,
        academic_status: null,
        requires_ac: false,
        totals: [],
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentDashboard />);

    expect(
      await screen.findByText(/complete o perfil acadêmico e aguarde regra/i),
    ).toBeInTheDocument();
  });

  it("exibe erro acessível quando o painel falha", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(500, {
        detail: "Falha controlada",
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentDashboard />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Falha controlada");
  });

  it("exibe erro acessível quando a resposta 200 vem malformada", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, { status: "SEM_PROGRESSO" }));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentDashboard />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Resposta inesperada ao carregar o painel do aluno.",
    );
  });

  it("retorna somente a exigência funcional de AC", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(200, {
        ...dashboardPayload,
        totals: [dashboardPayload.totals[0]],
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentDashboard />);

    expect(await screen.findByText("Atividades Complementares")).toBeInTheDocument();
    expect(
      screen.queryByText("Atividades Complementares de Extensão"),
    ).not.toBeInTheDocument();
  });
});
