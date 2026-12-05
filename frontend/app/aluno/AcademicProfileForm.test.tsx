import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AcademicProfileForm } from "./AcademicProfileForm";

const coursesPayload = [
  {
    course_id: "curso-ciencia-computacao",
    name: "Ciência da Computação",
    code: "CCOMP",
    active: true,
    grades: [
      {
        grade_id: "grade-ciencia-computacao-v0",
        name: "Grade curricular V0",
        active: true,
      },
    ],
  },
];

const curricularContextPayload = {
  status: "SEM_PROGRESSO",
  course_id: "curso-ciencia-computacao",
  course_name: "Ciência da Computação",
  grade_id: "grade-ciencia-computacao-v0",
  grade_name: "Grade curricular V0",
  admission_year: 2026,
  current_period: 2,
  academic_status: "ATIVO",
  requires_ac: true,
  ac_required_hours: 32,
  ac_computed_hours: 0,
  ac_missing_hours: 32,
  progress: [
    {
      nature: "AC",
      required_hours: 32,
      computed_hours: 0,
      missing_hours: 32,
      mandatory: true,
    },
  ],
};

const noProfileContextPayload = {
  ...curricularContextPayload,
  status: "SEM_PERFIL_ACADEMICO",
  course_id: null,
  course_name: null,
  grade_id: null,
  grade_name: null,
  admission_year: null,
  current_period: null,
  academic_status: null,
  requires_ac: false,
  ac_required_hours: 0,
  ac_missing_hours: 0,
  progress: [],
};

const noRuleContextPayload = {
  ...curricularContextPayload,
  status: "SEM_REGRA_CURRICULAR",
  requires_ac: false,
  ac_required_hours: 0,
  ac_computed_hours: 0,
  ac_missing_hours: 0,
  progress: [],
};

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
  };
}

describe("AcademicProfileForm", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("renderiza estado vazio e salva perfil acadêmico sem enviar user_id", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, coursesPayload))
      .mockResolvedValueOnce(jsonResponse(404, { detail: "Perfil acadêmico não cadastrado." }))
      .mockResolvedValueOnce(jsonResponse(200, noProfileContextPayload))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          course_id: "curso-ciencia-computacao",
          course_name: "Ciência da Computação",
          grade_id: "grade-ciencia-computacao-v0",
          grade_name: "Grade curricular V0",
          enrollment: "202600001",
          current_period: 2,
          academic_status: "ATIVO",
          admission_year: 2026,
        }),
      )
      .mockResolvedValueOnce(jsonResponse(200, curricularContextPayload));

    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicProfileForm />);

    expect(
      screen.getByRole("heading", { name: /como funciona o processo de AC no SGI/i }),
    ).toBeInTheDocument();
    expect(screen.getByText(/o envio de certificados é manual/i)).toBeInTheDocument();
    expect(screen.getByText(/a análise é feita por uma pessoa responsável/i)).toBeInTheDocument();
    expect(
      screen.getByText(/aprovação docente não significa confirmação automática no IdUFF/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/evite deixar certificados para o fim da graduação/i)).toBeInTheDocument();

    expect(await screen.findByText(/perfil pendente/i)).toBeInTheDocument();
    expect(
      screen.getByText(/complete seu perfil acadêmico para que o sistema identifique/i),
    ).toBeInTheDocument();

    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/matrícula/i), "202600001");
    await user.clear(screen.getByLabelText(/período atual/i));
    await user.type(screen.getByLabelText(/período atual/i), "2");
    await user.clear(screen.getByLabelText(/ano de ingresso/i));
    await user.type(screen.getByLabelText(/ano de ingresso/i), "2026");
    await user.click(screen.getByRole("button", { name: /salvar perfil acadêmico/i }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(
        /perfil acadêmico salvo com sucesso/i,
      );
    });

    const [, requestInit] = fetchMock.mock.calls[3];
    const body = JSON.parse(String(requestInit.body));

    expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/academic/profile",
      expect.objectContaining({ method: "PUT" }),
    );
    expect(body).toEqual({
      course_id: "curso-ciencia-computacao",
      grade_id: "grade-ciencia-computacao-v0",
      enrollment: "202600001",
      current_period: 2,
      academic_status: "ATIVO",
      admission_year: 2026,
    });
    expect(body).not.toHaveProperty("user_id");
    expect(await screen.findByText(/perfil persistido/i)).toBeInTheDocument();
    expect(screen.getByText(/matrícula: 202600001/i)).toBeInTheDocument();
    expect(screen.getByText(/AC: 32h exigidas, 32h faltantes/i)).toBeInTheDocument();
    expect(
      screen.getByText(
        /AC corresponde às Atividades Complementares exigidas pela sua trajetória acadêmica/i,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/AC: 32h exigidas, 0h cumpridas no contexto atual e 32h faltantes/i),
    ).toBeInTheDocument();
  });

  it("carrega e exibe perfil acadêmico persistido", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, coursesPayload))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          course_id: "curso-ciencia-computacao",
          course_name: "Ciência da Computação",
          grade_id: "grade-ciencia-computacao-v0",
          grade_name: "Grade curricular V0",
          enrollment: "202600002",
          current_period: 4,
          academic_status: "TRANCADO",
          admission_year: 2024,
        }),
      )
      .mockResolvedValueOnce(jsonResponse(200, curricularContextPayload));

    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicProfileForm />);

    expect(await screen.findByText(/perfil persistido/i)).toBeInTheDocument();
    expect(screen.getAllByText(/curso: Ciência da Computação/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/estado técnico: SEM_PROGRESSO/i)).toBeInTheDocument();
    expect(
      screen.getByText(/as exigências curriculares já podem ser exibidas/i),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/matrícula/i)).toHaveValue("202600002");
    expect(screen.getByLabelText(/situação acadêmica/i)).toHaveValue("TRANCADO");
  });

  it("exibe mensagem clara quando não há regra curricular cadastrada", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, coursesPayload))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          course_id: "curso-ciencia-computacao",
          course_name: "Ciência da Computação",
          grade_id: "grade-ciencia-computacao-v0",
          grade_name: "Grade curricular V0",
          enrollment: "202600003",
          current_period: 2,
          academic_status: "ATIVO",
          admission_year: 2026,
        }),
      )
      .mockResolvedValueOnce(jsonResponse(200, noRuleContextPayload));

    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicProfileForm />);

    expect(
      await screen.findByText(/ainda não há regra de Atividades Complementares cadastrada para sua grade/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/estado técnico: SEM_REGRA_CURRICULAR/i)).toBeInTheDocument();
    expect(screen.getByText(/AC: não exigida na regra mínima disponível/i)).toBeInTheDocument();
    expect(
      screen.getByText(/não inventa exigências nem simula horas faltantes/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/perfil acadêmico salvo com sucesso/i)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/as exigências curriculares já podem ser exibidas/i),
    ).not.toBeInTheDocument();
  });

  it("explica apenas a exigência de Atividades Complementares", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, coursesPayload))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          course_id: "curso-ciencia-computacao",
          course_name: "Ciência da Computação",
          grade_id: "grade-ciencia-computacao-v0",
          grade_name: "Grade curricular V0",
          enrollment: "202600004",
          current_period: 2,
          academic_status: "ATIVO",
          admission_year: 2026,
        }),
      )
      .mockResolvedValueOnce(jsonResponse(200, curricularContextPayload));

    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicProfileForm />);

    expect(await screen.findByText(/perfil persistido/i)).toBeInTheDocument();
    expect(screen.getByText(/AC corresponde às Atividades Complementares/i)).toBeInTheDocument();
  });

  it("exibe feedback acessível para erro de validação", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, coursesPayload))
      .mockResolvedValueOnce(jsonResponse(404, { detail: "Perfil acadêmico não cadastrado." }))
      .mockResolvedValueOnce(jsonResponse(200, noProfileContextPayload));

    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicProfileForm />);

    await screen.findByText(/perfil pendente/i);

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /salvar perfil acadêmico/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/matrícula/i);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("exibe erro retornado pela API com semântica acessível", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, coursesPayload))
      .mockResolvedValueOnce(jsonResponse(404, { detail: "Perfil acadêmico não cadastrado." }))
      .mockResolvedValueOnce(jsonResponse(200, noProfileContextPayload))
      .mockResolvedValueOnce(
        jsonResponse(409, {
          detail: "Matrícula já cadastrada.",
        }),
      );

    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicProfileForm />);

    expect(await screen.findByText(/perfil pendente/i)).toBeInTheDocument();

    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/matrícula/i), "202600001");
    await user.clear(screen.getByLabelText(/período atual/i));
    await user.type(screen.getByLabelText(/período atual/i), "2");
    await user.clear(screen.getByLabelText(/ano de ingresso/i));
    await user.type(screen.getByLabelText(/ano de ingresso/i), "2026");
    await user.click(screen.getByRole("button", { name: /salvar perfil acadêmico/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /matrícula já cadastrada/i,
    );
    expect(screen.queryByText(/perfil acadêmico salvo com sucesso/i)).not.toBeInTheDocument();
  });
});
