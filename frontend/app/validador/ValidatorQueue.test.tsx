import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ValidatorQueue } from "./ValidatorQueue";

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
  };
}

const queuePayload = {
  certificate_id: "cert-1",
  student_name: "Aluna Validadora",
  student_enrollment: "202611001",
  course_name: "Ciência da Computação",
  course_code: "CCOMP",
  grade_name: "Grade curricular V0",
  category_nature: "AC",
  subtype: null,
  activity_title: "Semana Acadêmica de Computação",
  declared_hours: 12,
  realization_month: 4,
  realization_year: 2026,
  reference_semester: "2026.1",
  docente_status: "SUBMETIDO",
  institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
  submitted_at: "2026-04-01T12:02:00+00:00",
};

describe("ValidatorQueue", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("exibe estado de carregamento enquanto busca a fila", () => {
    const fetchMock = vi.fn().mockReturnValue(new Promise(() => undefined));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorQueue />);

    expect(screen.getByText("Carregando fila do validador...")).toHaveAttribute(
      "role",
      "status",
    );
  });

  it("lista certificados submetidos da fila sem expor ações de análise", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(jsonResponse(200, [queuePayload]));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorQueue />);

    expect(
      await screen.findByText(/semana acadêmica de computação/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/aluna validadora/i)).toBeInTheDocument();
    expect(screen.getByText(/matrícula 202611001/i)).toBeInTheDocument();
    expect(screen.getByText(/ccomp/i)).toBeInTheDocument();
    expect(screen.getByText(/ciência da computação/i)).toBeInTheDocument();
    expect(screen.getByText(/grade curricular v0/i)).toBeInTheDocument();
    expect(screen.getAllByText("Atividades Complementares").length).toBeGreaterThan(0);
    expect(screen.getByText("12h")).toBeInTheDocument();
    expect(screen.getByText("2026.1")).toBeInTheDocument();
    expect(screen.getByText("04/2026")).toBeInTheDocument();
    expect(screen.getByText("Eixo docente")).toBeInTheDocument();
    expect(
      screen.getAllByText("Enviado para análise docente").length,
    ).toBeGreaterThan(0);
    expect(screen.getByText("Eixo institucional")).toBeInTheDocument();
    expect(
      screen.getAllByText("Sem encaminhamento institucional").length,
    ).toBeGreaterThan(0);
    expect(
      screen.getByRole("button", { name: /aplicar filtros/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /limpar filtros/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /abrir certificado para análise/i }),
    ).toHaveAttribute("href", "/sgi/validador/certificados/cert-1");
    expect(screen.queryByText(/aprovar/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/recusar/i)).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/sgi/api/academic/validator-queue", {
      cache: "no-store",
    });
  });

  it("renderiza controles separados para filtros operacionais", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(jsonResponse(200, []));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorQueue />);

    await screen.findByText(/nenhum certificado submetido/i);

    expect(screen.getByLabelText("Aluno")).toBeInTheDocument();
    expect(screen.getByLabelText("Período de referência")).toBeInTheDocument();
    expect(screen.getByLabelText("Categoria")).toBeInTheDocument();
    expect(screen.getByLabelText("Grade")).toBeInTheDocument();
    expect(screen.getByLabelText("Status docente")).toBeInTheDocument();
    expect(screen.getByLabelText("Status institucional")).toBeInTheDocument();
  });

  it("aplica filtros operacionais na chamada da fila", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, [queuePayload]));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorQueue />);

    await screen.findByText(/nenhum certificado submetido/i);

    await user.type(screen.getByLabelText("Aluno"), "Aluna Validadora");
    await user.type(screen.getByLabelText("Período de referência"), "2026.1");
    await user.selectOptions(screen.getByLabelText("Categoria"), "AC");
    await user.type(screen.getByLabelText("Grade"), "Grade curricular V0");
    await user.selectOptions(screen.getByLabelText("Status docente"), "SUBMETIDO");
    await user.selectOptions(
      screen.getByLabelText("Status institucional"),
      "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
    );
    await user.click(screen.getByRole("button", { name: /aplicar filtros/i }));

    expect(
      await screen.findByText(/semana acadêmica de computação/i),
    ).toBeInTheDocument();

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const filteredUrl = String(fetchMock.mock.calls[1][0]);
    expect(filteredUrl).toContain("/sgi/api/academic/validator-queue?");
    expect(filteredUrl).toContain("student=Aluna+Validadora");
    expect(filteredUrl).toContain("reference_semester=2026.1");
    expect(filteredUrl).toContain("category_nature=AC");
    expect(filteredUrl).toContain("grade=Grade+curricular+V0");
    expect(filteredUrl).toContain("docente_status=SUBMETIDO");
    expect(filteredUrl).toContain(
      "institutional_status=SEM_ENCAMINHAMENTO_INSTITUCIONAL",
    );
    const analysisHref =
      screen
        .getByRole("link", { name: /abrir certificado para análise/i })
        .getAttribute("href") ?? "";
    const analysisUrl = new URL(analysisHref, "http://localhost");
    expect(analysisUrl.pathname).toBe("/sgi/validador/certificados/cert-1");
    expect(analysisUrl.searchParams.get("returnTo")).toContain(
      "/sgi/validador?student=Aluna+Validadora",
    );
    expect(analysisUrl.searchParams.get("returnTo")).toContain(
      "institutional_status=SEM_ENCAMINHAMENTO_INSTITUCIONAL",
    );
  });

  it("restaura filtros iniciais da URL e preserva contexto no link de análise", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(jsonResponse(200, [queuePayload]));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ValidatorQueue
        initialFilters={{
          student: " Aluna Validadora ",
          reference_semester: "2026.1",
          category_nature: "AC",
          grade: "Grade curricular V0",
          docente_status: "SUBMETIDO",
          institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        }}
      />,
    );

    expect(
      await screen.findByText(/semana acadêmica de computação/i),
    ).toBeInTheDocument();

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const filteredUrl = String(fetchMock.mock.calls[0][0]);
    expect(filteredUrl).toContain("/sgi/api/academic/validator-queue?");
    expect(filteredUrl).toContain("student=Aluna+Validadora");
    expect(screen.getByLabelText("Aluno")).toHaveValue("Aluna Validadora");

    const analysisHref =
      screen
        .getByRole("link", { name: /abrir certificado para análise/i })
        .getAttribute("href") ?? "";
    const analysisUrl = new URL(analysisHref, "http://localhost");
    expect(analysisUrl.pathname).toBe("/sgi/validador/certificados/cert-1");
    expect(analysisUrl.searchParams.get("returnTo")).toContain(
      "/sgi/validador?student=Aluna+Validadora",
    );
    expect(analysisUrl.searchParams.get("returnTo")).toContain(
      "reference_semester=2026.1",
    );
    expect(analysisUrl.searchParams.get("returnTo")).toContain(
      "category_nature=AC",
    );
  });

  it("limpa filtros e recarrega a fila sem query string", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorQueue />);

    await screen.findByText(/nenhum certificado submetido/i);

    await user.type(screen.getByLabelText("Aluno"), "Aluna Validadora");
    await user.click(screen.getByRole("button", { name: /aplicar filtros/i }));
    await screen.findByText(/nenhum certificado encontrado para os filtros aplicados/i);
    await user.click(screen.getByRole("button", { name: /limpar filtros/i }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    expect(fetchMock.mock.calls[2][0]).toBe("/sgi/api/academic/validator-queue");
    expect(screen.getByLabelText("Aluno")).toHaveValue("");
  });

  it("exibe estado vazio quando não há certificados nos cursos atribuídos", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(jsonResponse(200, []));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorQueue />);

    expect(
      await screen.findByText(/nenhum certificado submetido nos cursos atribuídos/i),
    ).toBeInTheDocument();
  });

  it("exibe estado vazio contextualizado quando filtro não retorna resultados", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorQueue />);

    await screen.findByText(/nenhum certificado submetido/i);
    await user.type(screen.getByLabelText("Aluno"), "Sem Resultado");
    await user.click(screen.getByRole("button", { name: /aplicar filtros/i }));

    expect(
      await screen.findByText(/nenhum certificado encontrado para os filtros aplicados/i),
    ).toBeInTheDocument();
  });

  it("exibe erro acessível quando a fila falha", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(403, {
        detail: "Apenas contas de validador podem acessar a fila.",
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorQueue />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Apenas contas de validador podem acessar a fila.",
    );
  });

  it("exibe erro acessível quando a resposta 200 vem malformada", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, [{ certificate_id: "cert-1" }]));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorQueue />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Resposta inesperada ao carregar a fila do validador.",
    );
    expect(screen.queryByText(/undefined/i)).not.toBeInTheDocument();
  });
});
