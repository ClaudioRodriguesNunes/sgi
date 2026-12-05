import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ValidatorCertificateAnalysis } from "./ValidatorCertificateAnalysis";
import { readValidatorAnalysisReturnTo } from "./validatorQueueNavigation";

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
  };
}

const certificatePayload = {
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
  responsible_institution: "Instituto de Computação",
  proof_type: "Certificado digital",
  original_filename: "certificado.pdf",
  file_extension: "pdf",
  file_size_bytes: 1024,
  file_mime_type: "application/pdf",
  file_uploaded_at: "2026-04-01T12:01:00+00:00",
  file_available: true,
  files: [
    {
      file_id: "file-1",
      position: 1,
      original_filename: "certificado.pdf",
      extension: "pdf",
      size_bytes: 1024,
      mime_type: "application/pdf",
      uploaded_at: "2026-04-01T12:01:00+00:00",
    },
  ],
  docente_status: "SUBMETIDO",
  institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
  homologated_hours: 0,
  decision_justification: null,
  decision_author_name: null,
  decided_at: null,
  decision_history: [],
  institutional_forwarding: null,
  submitted_at: "2026-04-01T12:02:00+00:00",
  revision_id: "revision-1",
  revision_number: 1,
  project_condition: "SEM_PROJETO",
  project_name: null,
  scholarship_condition: "SEM_BOLSA",
};

const certificateWithFinalClassification = {
  ...certificatePayload,
  proposed_category_id: "cat-ac",
  proposed_subtype: null,
  final_category_id: null,
  final_subtype: null,
  final_category_options: [
    {
      category_id: "cat-ac",
      name: "Atual",
      nature: "AC",
      requires_subtype: true,
      subtypes: ["subcat-interno", "subcat-externo"],
      subtype_options: [
        { subtype_id: "subcat-interno", name: "Curso Interno" },
        { subtype_id: "subcat-externo", name: "Curso Externo" },
      ],
      rule_text: "Carga definida pela regra vigente.",
    },
  ],
};

describe("ValidatorCertificateAnalysis", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("exibe nomes funcionais das modalidades e transporta a classificação selecionada", async () => {
    const user = userEvent.setup();
    const acceptedCertificate = {
      ...certificateWithFinalClassification,
      docente_status: "VALIDADO",
      homologated_hours: 12,
      final_category_id: "cat-ac",
      final_subtype: "subcat-interno",
      decision_justification: "Certificado compatível com a atividade.",
      decision_author_name: "Validadora Responsável",
      decided_at: "2026-04-02T13:00:00+00:00",
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, certificateWithFinalClassification))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, acceptedCertificate));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    const modalitySelect = await screen.findByLabelText("Modalidade final");
    expect(screen.getByRole("option", { name: "Curso Interno" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Curso Externo" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "subcat-interno" })).not.toBeInTheDocument();

    await user.selectOptions(modalitySelect, "subcat-interno");
    expect(modalitySelect).toHaveValue("subcat-interno");
    await user.selectOptions(await screen.findByLabelText("Decisão docente"), "VALIDADO");
    await user.type(
      screen.getByLabelText(/justificativa da decisão docente/i),
      "Certificado compatível com a atividade.",
    );
    await user.click(screen.getByRole("button", { name: /registrar decisão docente/i }));

    expect(await screen.findByText(/decisão docente registrada/i)).toHaveAttribute("role", "status");
    const sentBody = JSON.parse(String(fetchMock.mock.calls.at(-1)?.[1]?.body));
    expect(sentBody).toEqual({
      decision: "VALIDADO",
      justification: "Certificado compatível com a atividade.",
      final_category_id: "cat-ac",
      final_subtype: "subcat-interno",
    });
  });

  it("exibe estado de carregamento enquanto busca o certificado", () => {
    const fetchMock = vi.fn().mockReturnValue(new Promise(() => undefined));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    expect(
      screen.getByText("Carregando certificado para análise..."),
    ).toHaveAttribute("role", "status");
  });

  it("renderiza metadados, status separados, link mediado e formulário de decisão", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, certificatePayload));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ValidatorCertificateAnalysis
        certificateId="cert-1"
        returnTo="/validador"
      />,
    );

    expect(
      await screen.findByText(/semana acadêmica de computação/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/aluna validadora/i)).toBeInTheDocument();
    expect(screen.getByText("202611001")).toBeInTheDocument();
    expect(screen.getByText(/ccomp/i)).toBeInTheDocument();
    expect(screen.getByText(/ciência da computação/i)).toBeInTheDocument();
    expect(screen.getByText(/grade curricular v0/i)).toBeInTheDocument();
    expect(screen.getByText(/instituto de computação/i)).toBeInTheDocument();
    expect(screen.getByText(/certificado digital/i)).toBeInTheDocument();
    expect(screen.getAllByText(/enviado para análise docente/i).length).toBeGreaterThan(
      0,
    );
    expect(
      screen.getAllByText(/sem encaminhamento institucional/i).length,
    ).toBeGreaterThan(0);
    expect(
      screen.getByRole("link", { name: /abrir certificado\.pdf/i }),
    ).toHaveAttribute(
      "href",
      "/sgi/api/academic/validator-certificates/cert-1/files/file-1",
    );
    expect(screen.getAllByRole("link", { name: /voltar à fila/i })[0]).toHaveAttribute(
      "href",
      "/sgi/validador",
    );
    expect(screen.getByLabelText("Decisão docente")).toBeInTheDocument();
    expect(
      screen.getByLabelText(/justificativa da decisão docente/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/campo obrigatório/i)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /registrar decisão docente/i }),
    ).toBeInTheDocument();
    expect(screen.getByText("Validado parcialmente")).toBeInTheDocument();
    expect(screen.getByText("Duplicado")).toBeInTheDocument();
    expect(screen.getByText("Redundante")).toBeInTheDocument();
    expect(screen.getByText("Histórico docente")).toBeInTheDocument();
    expect(
      screen.getByText("Nenhuma alteração docente registrada."),
    ).toHaveAttribute("role", "status");
    expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/academic/validator-certificates/cert-1",
      {
        cache: "no-store",
      },
    );
  });

  it("exibe somente o componente institucional quando a capacidade docente é negada", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(403, { detail: "Capacidade docente ausente." }))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          certificate_id: "cert-1",
          institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
          institutional_forwarding: null,
          can_register_forwarding: true,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse(200, [
          {
            event_id: "event-1",
            revision_id: "revision-1",
            axis: "INSTITUCIONAL",
            new_state: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
            author_name: "Validadora Institucional",
            reason: null,
            occurred_at: "2026-04-01T12:00:00+00:00",
          },
        ]),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    expect(
      await screen.findByText("Componente institucional autorizado"),
    ).toBeInTheDocument();
    expect(screen.getByText(/revisão e o eixo docente não estão disponíveis/i))
      .toBeInTheDocument();
    expect(screen.getByText("Linha do tempo institucional")).toBeInTheDocument();
    expect(screen.queryByText("Aluna Validadora")).not.toBeInTheDocument();
    expect(screen.queryByText("Decisão docente")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /registrar encaminhamento institucional/i }),
    ).toBeEnabled();
  });

  it("registra encaminhamento institucional manual sem alterar decisão docente", async () => {
    const user = userEvent.setup();
    const approvedCertificate = {
      ...certificatePayload,
      docente_status: "VALIDADO",
      homologated_hours: 12,
      decision_justification: "Certificado aceito integralmente.",
      decision_author_name: "Validadora Responsável",
      decided_at: "2026-04-02T13:00:00+00:00",
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, approvedCertificate))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          ...approvedCertificate,
          institutional_status: "ENCAMINHADO_PARA_TRAMITACAO",
          institutional_forwarding: {
            protocol_reference: "PROTO 2026/001",
            forwarded_at: "2026-04-03",
            registered_at: "2026-04-03T14:00:00+00:00",
            responsible_name: "Validadora Responsável",
          },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    await screen.findByText(/tramitação manual ao iduff/i);
    await user.type(
      screen.getByLabelText(/protocolo ou referência do trâmite/i),
      "PROTO 2026/001",
    );
    await user.type(screen.getByLabelText(/data de encaminhamento/i), "2026-04-03");
    await user.click(
      screen.getByRole("button", {
        name: /registrar encaminhamento institucional/i,
      }),
    );

    expect(
      await screen.findByText(/encaminhamento institucional registrado/i),
    ).toHaveAttribute("role", "status");
    expect(screen.getByText("PROTO 2026/001")).toBeInTheDocument();
    expect(screen.getByText("03/04/2026")).toBeInTheDocument();
    expect(
      screen.getAllByText("Validadora Responsável").length,
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByText(/validado/i).length,
    ).toBeGreaterThan(0);
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/validator-certificates/cert-1/institutional-forwarding",
      {
        method: "POST",
        headers: {
          "content-type": "application/json",
        },
        body: JSON.stringify({
          protocol_reference: "PROTO 2026/001",
          forwarded_at: "2026-04-03",
        }),
      },
    );
  });

  it("exibe erro acessível quando o backend rejeita o encaminhamento institucional", async () => {
    const user = userEvent.setup();
    const approvedCertificate = {
      ...certificatePayload,
      docente_status: "VALIDADO",
      homologated_hours: 12,
      decision_justification: "Certificado aceito integralmente.",
      decision_author_name: "Validadora Responsável",
      decided_at: "2026-04-02T13:00:00+00:00",
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, approvedCertificate))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(
        jsonResponse(403, {
          detail:
            "Validador sem curso ativo atribuido para encaminhar certificado.",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    await screen.findByText(/tramitação manual ao iduff/i);
    await user.type(
      screen.getByLabelText(/protocolo ou referência do trâmite/i),
      "PROTO 2026/NEGADO",
    );
    await user.click(
      screen.getByRole("button", {
        name: /registrar encaminhamento institucional/i,
      }),
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Validador sem curso ativo atribuido para encaminhar certificado.",
    );
    expect(alert).not.toHaveTextContent(
      /traceback|sql|storage_path|file_id|metadata_id|sgi_/i,
    );
    expect(
      screen.queryByText(/encaminhamento institucional registrado manualmente/i),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: /registrar encaminhamento institucional/i,
      }),
    ).toBeEnabled();
    expect(
      screen.getByLabelText(/protocolo ou referência do trâmite/i),
    ).toHaveValue("PROTO 2026/NEGADO");
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/validator-certificates/cert-1/institutional-forwarding",
      {
        method: "POST",
        headers: {
          "content-type": "application/json",
        },
        body: JSON.stringify({
          protocol_reference: "PROTO 2026/NEGADO",
          forwarded_at: null,
        }),
      },
    );
  });

  it("exibe encaminhamento institucional já registrado sem novo formulário", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(200, {
        ...certificatePayload,
        docente_status: "VALIDADO",
        institutional_status: "ENCAMINHADO_PARA_TRAMITACAO",
        homologated_hours: 12,
        institutional_forwarding: {
          protocol_reference: null,
          forwarded_at: "2026-04-03",
          registered_at: "2026-04-03T14:00:00+00:00",
          responsible_name: "Validadora Responsável",
        },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    expect(await screen.findByText("Não informado")).toBeInTheDocument();
    expect(screen.getByText("03/04/2026")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: /registrar encaminhamento institucional/i,
      }),
    ).not.toBeInTheDocument();
  });

  it("atualiza manualmente o status institucional sem alterar o eixo docente", async () => {
    const user = userEvent.setup();
    const forwardedCertificate = {
      ...certificatePayload,
      docente_status: "VALIDADO",
      institutional_status: "ENCAMINHADO_PARA_TRAMITACAO",
      homologated_hours: 12,
      decision_justification: "Certificado aceito integralmente.",
      decision_author_name: "Validadora Responsável",
      decided_at: "2026-04-02T13:00:00+00:00",
      institutional_forwarding: {
        protocol_reference: "PROTO 2026/001",
        forwarded_at: "2026-04-03",
        registered_at: "2026-04-03T14:00:00+00:00",
        responsible_name: "Validadora Responsável",
      },
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, forwardedCertificate))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          ...forwardedCertificate,
          institutional_status: "AGUARDANDO_CONFIRMACAO_IDUFF",
          institutional_forwarding: {
            ...forwardedCertificate.institutional_forwarding,
            registered_at: "2026-04-04T14:00:00+00:00",
          },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    const statusSelect = await screen.findByLabelText(
      /atualização do eixo institucional/i,
    );
    expect(statusSelect).toHaveValue("AGUARDANDO_CONFIRMACAO_IDUFF");
    await user.click(
      screen.getByRole("button", { name: /atualizar status institucional/i }),
    );

    expect(
      await screen.findByText(/status institucional atualizado manualmente/i),
    ).toHaveAttribute("role", "status");
    expect(
      screen.getByText("Aguardando confirmação do IdUFF"),
    ).toBeInTheDocument();
    expect(screen.getAllByText(/validado/i).length).toBeGreaterThan(0);
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/validator-certificates/cert-1/institutional-forwarding",
      {
        method: "PATCH",
        headers: {
          "content-type": "application/json",
        },
        body: JSON.stringify({
          status: "AGUARDANDO_CONFIRMACAO_IDUFF",
        }),
      },
    );
  });

  it("registra validação parcial com carga homologada manual e atualiza o status", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, certificatePayload))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          ...certificatePayload,
          docente_status: "VALIDADO_PARCIAL",
          homologated_hours: 5,
          decision_justification: "Certificado compatível com parte da carga.",
          decision_author_name: "Validadora Responsável",
          decided_at: "2026-04-02T13:00:00+00:00",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    await user.selectOptions(
      await screen.findByLabelText("Decisão docente"),
      "VALIDADO_PARCIAL",
    );
    await user.type(screen.getByLabelText(/carga homologada manual/i), "5");
    await user.type(
      screen.getByLabelText(/justificativa da decisão docente/i),
      "Certificado compatível com parte da carga.",
    );
    await user.click(
      screen.getByRole("button", { name: /registrar decisão docente/i }),
    );

    expect(
      await screen.findByText(/decisão docente registrada/i),
    ).toHaveAttribute("role", "status");
    expect(screen.getByText("5h")).toBeInTheDocument();
    expect(
      screen.getAllByText("Certificado compatível com parte da carga."),
    ).toHaveLength(2);
    expect(screen.getByText("Validadora Responsável")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/validator-certificates/cert-1/decision",
      {
        method: "POST",
        headers: {
          "content-type": "application/json",
        },
        body: expect.any(String),
      },
    );
    const sentBody = JSON.parse(
      String(fetchMock.mock.calls.at(-1)?.[1]?.body),
    );
    expect(sentBody).toEqual({
      decision: "VALIDADO_PARCIAL",
      homologated_hours: 5,
      justification: "Certificado compatível com parte da carga.",
      final_category_id: "AC_ANTIGA_01",
      final_subtype: null,
    });
    expect(sentBody).not.toHaveProperty("decision_author_name");
    expect(sentBody).not.toHaveProperty("decided_at");
  });

  it("renderiza histórico docente com alteração, carga, responsável e justificativa", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(200, {
        ...certificatePayload,
        docente_status: "VALIDADO_PARCIAL",
        homologated_hours: 5,
        decision_justification: "Certificado compatível com parte da carga.",
        decision_author_name: "Validadora Responsável",
        decided_at: "2026-04-02T13:00:00+00:00",
        decision_history: [
          {
            status_type: "docente",
            previous_value: "SUBMETIDO",
            new_value: "VALIDADO_PARCIAL",
            responsible_name: "Validadora Responsável",
            reason: "Certificado compatível com parte da carga.",
            changed_at: "2026-04-02T13:00:00+00:00",
            homologated_hours: 5,
          },
        ],
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    expect(
      await screen.findByText(
        "Enviado para análise docente para Validado parcialmente",
      ),
    ).toBeInTheDocument();
    expect(screen.getAllByText("5h").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Validadora Responsável").length).toBeGreaterThan(0);
    expect(
      screen.getAllByText("Certificado compatível com parte da carga.").length,
    ).toBeGreaterThan(0);
  });

  it("renderiza múltiplos eventos do histórico em ordem do mais recente para o mais antigo", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(200, {
        ...certificatePayload,
        docente_status: "VALIDADO",
        homologated_hours: 12,
        decision_justification: "Decisão final de validação integral.",
        decision_author_name: "Validadora Responsável",
        decided_at: "2026-04-03T13:00:00+00:00",
        decision_history: [
          {
            status_type: "docente",
            previous_value: "DEVOLVIDO_PARA_CORRECAO",
            new_value: "VALIDADO",
            responsible_name: "Validadora Responsável",
            reason: "Decisão final de validação integral.",
            changed_at: "2026-04-03T13:00:00+00:00",
            homologated_hours: 12,
          },
          {
            status_type: "docente",
            previous_value: "VALIDADO_PARCIAL",
            new_value: "DEVOLVIDO_PARA_CORRECAO",
            responsible_name: "Validadora Responsável",
            reason: "Solicitação de correção documental.",
            changed_at: "2026-04-02T13:00:00+00:00",
            homologated_hours: null,
          },
          {
            status_type: "docente",
            previous_value: "SUBMETIDO",
            new_value: "VALIDADO_PARCIAL",
            responsible_name: "Validadora Responsável",
            reason: "Primeira decisão parcial.",
            changed_at: "2026-04-01T13:00:00+00:00",
            homologated_hours: 5,
          },
        ],
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    expect(
      await screen.findByText(
        "Devolvido para correção para Validado",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Validado parcialmente para Devolvido para correção"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Enviado para análise docente para Validado parcialmente"),
    ).toBeInTheDocument();
    expect(screen.getAllByText("Validadora Responsável")).toHaveLength(4);
    expect(screen.getAllByText("12h").length).toBeGreaterThan(0);
    expect(screen.getAllByText("5h").length).toBeGreaterThan(0);

    const historyItems = screen.getAllByRole("listitem");
    expect(historyItems[0]).toHaveTextContent(
      "Devolvido para correção para Validado",
    );
    expect(historyItems[1]).toHaveTextContent(
      "Validado parcialmente para Devolvido para correção",
    );
    expect(historyItems[2]).toHaveTextContent(
      "Enviado para análise docente para Validado parcialmente",
    );
  });

  it("exibe estado de carregamento e desabilita controles durante a submissão", async () => {
    const user = userEvent.setup();
    let resolveDecisionResponse!: (
      value: ReturnType<typeof jsonResponse>,
    ) => void;
    const pendingDecisionResponse = new Promise<ReturnType<typeof jsonResponse>>(
      (resolve) => {
        resolveDecisionResponse = resolve;
      },
    );
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, certificatePayload))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockReturnValueOnce(pendingDecisionResponse);
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    await user.selectOptions(await screen.findByLabelText("Decisão docente"), "VALIDADO");
    await user.type(
      screen.getByLabelText(/justificativa da decisão docente/i),
      "Certificado aceito integralmente.",
    );

    const submitButton = screen.getByRole("button", {
      name: /registrar decisão docente/i,
    });
    const justificationField = screen.getByLabelText(
      /justificativa da decisão docente/i,
    );
    await user.click(submitButton);

    expect(
      await screen.findByText("Registrando decisão docente..."),
    ).toHaveAttribute("role", "status");
    expect(
      screen.getByRole("button", { name: "Registrando..." }),
    ).toBeDisabled();
    expect(justificationField).toBeDisabled();

    resolveDecisionResponse(
      jsonResponse(200, {
        ...certificatePayload,
        docente_status: "VALIDADO",
        homologated_hours: 12,
        decision_justification: "Certificado aceito integralmente.",
        decision_author_name: "Validadora Responsável",
        decided_at: "2026-04-02T13:05:00+00:00",
      }),
    );

    expect(
      await screen.findByText(/decisão docente registrada/i),
    ).toHaveAttribute("role", "status");
  });

  it("registra decisão não parcial sem exigir carga homologada manual", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, certificatePayload))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          ...certificatePayload,
          docente_status: "VALIDADO",
          homologated_hours: 12,
          decision_justification: "Certificado aceito integralmente.",
          decision_author_name: "Validadora Responsável",
          decided_at: "2026-04-02T13:05:00+00:00",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    const decisionSelect = await screen.findByLabelText("Decisão docente");
    await user.selectOptions(decisionSelect, "VALIDADO");
    await user.type(
      screen.getByLabelText(/justificativa da decisão docente/i),
      "Certificado aceito integralmente.",
    );

    expect(
      screen.queryByLabelText(/carga homologada manual/i),
    ).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: /registrar decisão docente/i }),
    );

    expect(
      await screen.findByText(/decisão docente registrada/i),
    ).toHaveAttribute("role", "status");
    expect((decisionSelect as HTMLSelectElement).value).toBe("VALIDADO");
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/validator-certificates/cert-1/decision",
      {
        method: "POST",
        headers: {
          "content-type": "application/json",
        },
        body: JSON.stringify({
          decision: "VALIDADO",
          justification: "Certificado aceito integralmente.",
          final_category_id: "AC_ANTIGA_01",
          final_subtype: null,
        }),
      },
    );
  });

  it("exibe erro textual quando a carga parcial excede a carga declarada", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, certificatePayload));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    await user.selectOptions(
      await screen.findByLabelText("Decisão docente"),
      "VALIDADO_PARCIAL",
    );
    await user.type(screen.getByLabelText(/carga homologada manual/i), "13");
    await user.type(
      screen.getByLabelText(/justificativa da decisão docente/i),
      "Carga parcial acima do limite declarado.",
    );
    await user.click(
      screen.getByRole("button", { name: /registrar decisão docente/i }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A carga horária homologada não pode exceder a carga declarada.",
    );
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("exibe erro acessível quando o backend rejeita a decisão", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, certificatePayload))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(
        jsonResponse(400, {
          detail: "Decisão docente rejeitada pelo backend.",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    await user.selectOptions(await screen.findByLabelText("Decisão docente"), "VALIDADO");
    await user.type(
      screen.getByLabelText(/justificativa da decisão docente/i),
      "Justificativa que o backend vai rejeitar.",
    );
    await user.click(
      screen.getByRole("button", { name: /registrar decisão docente/i }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Decisão docente rejeitada pelo backend.",
    );
  });

  it("bloqueia submissão sem justificativa obrigatória", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, certificatePayload));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    await user.selectOptions(await screen.findByLabelText("Decisão docente"), "VALIDADO");
    await user.click(
      screen.getByRole("button", { name: /registrar decisão docente/i }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Informe a justificativa da decisão docente.",
    );
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("exibe erro operacional quando a submissão da decisão falha por rede ou proxy", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, certificatePayload))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockResolvedValueOnce(jsonResponse(200, []))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    await user.selectOptions(
      await screen.findByLabelText("Decisão docente"),
      "RECUSADO",
    );
    await user.type(
      screen.getByLabelText(/justificativa da decisão docente/i),
      "Certificado recusado por inconsistência documental.",
    );
    await user.click(
      screen.getByRole("button", { name: /registrar decisão docente/i }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Não foi possível conectar ao serviço para registrar a decisão docente. Tente novamente em instantes.",
    );
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/validator-certificates/cert-1/decision",
      {
        method: "POST",
        headers: {
          "content-type": "application/json",
        },
        body: JSON.stringify({
          decision: "RECUSADO",
          justification: "Certificado recusado por inconsistência documental.",
          final_category_id: "AC_ANTIGA_01",
          final_subtype: null,
        }),
      },
    );
  });

  it("aceita apenas retorno interno seguro para a fila do validador", () => {
    expect(
      readValidatorAnalysisReturnTo(
        "/sgi/validador?student=Aluna+Validadora&docente_status=SUBMETIDO#fila",
      ),
    ).toBe("/sgi/validador?student=Aluna+Validadora&docente_status=SUBMETIDO#fila");
    expect(readValidatorAnalysisReturnTo("https://example.com/validador")).toBe(
      "/sgi/validador",
    );
    expect(readValidatorAnalysisReturnTo("//example.com/validador")).toBe(
      "/sgi/validador",
    );
    expect(readValidatorAnalysisReturnTo("/validadorevil")).toBe("/sgi/validador");
    expect(readValidatorAnalysisReturnTo("/validador?student=legacy")).toBe(
      "/sgi/validador?student=legacy",
    );
  });

  it("exibe estado de arquivo indisponível sem criar link de abertura", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(200, {
        ...certificatePayload,
        file_available: false,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    expect(
      await screen.findByText(/arquivo comprobatório indisponível/i),
    ).toHaveAttribute("role", "status");
    expect(
      screen.queryByRole("link", { name: /abrir comprovante/i }),
    ).not.toBeInTheDocument();
  });

  it("exibe erro acessível quando o backend nega o acesso", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(403, {
        detail: "Validador sem curso ativo atribuido para analisar certificados.",
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Validador sem curso ativo atribuido para analisar certificados.",
    );
  });

  it("exibe erro acessível quando a resposta 200 vem malformada", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, { certificate_id: "cert-1" }));
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorCertificateAnalysis certificateId="cert-1" />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Resposta inesperada ao carregar o certificado para análise.",
    );
  });
});
