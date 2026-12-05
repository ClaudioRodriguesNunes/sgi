import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CertificateMetadataForm } from "./CertificateMetadataForm";

const optionsPayload = {
  status: "SEM_PROGRESSO",
  course_id: "curso-ciencia-computacao",
  course_name: "Ciência da Computação",
  grade_id: "grade-ciencia-computacao-v0",
  grade_name: "Grade curricular V0",
  categories: [
    {
      category_id: "AC",
      name: "Atividades Complementares",
      nature: "AC",
      requires_subtype: false,
      subtypes: [],
    },
  ],
};

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers(headers),
    json: vi.fn().mockResolvedValue(body),
  };
}

const noDraftResponse = () =>
  jsonResponse(404, { detail: "Rascunho editável não encontrado." });

const metadataPayload = (version: number) => ({
  metadata_id: "metadata-1",
  course_id: "curso-ciencia-computacao",
  grade_id: "grade-ciencia-computacao-v0",
  category_nature: "AC",
  activity_title: "Semana Acadêmica de Computação",
  declared_hours: 12,
  realization_month: 4,
  realization_year: 2026,
  reference_semester: "2026.1",
  responsible_institution: "Instituto de Computação",
  proof_type: "Certificado digital",
  status: "METADADOS_PREENCHIDOS",
  version,
  created_at: "2026-04-01T12:00:00+00:00",
});

const evidence = (fileId: string, name: string, position: number) => ({
  file_id: fileId,
  original_filename: name,
  extension: "pdf",
  size_bytes: 17,
  mime_type: "application/pdf",
  uploaded_at: "2026-04-01T12:01:00+00:00",
  position,
});

async function fillRequiredFields(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByLabelText(/^sem projeto$/i));
  await user.click(screen.getByLabelText(/^sem bolsa$/i));
  await user.type(
    screen.getByLabelText(/nome da atividade/i),
    "Semana Acadêmica de Computação",
  );
  await user.clear(screen.getByLabelText(/carga horária declarada/i));
  await user.type(screen.getByLabelText(/carga horária declarada/i), "12");
  await user.type(screen.getByLabelText(/mês de realização/i), "4");
  await user.type(screen.getByLabelText(/ano de realização/i), "2026");
  await user.type(screen.getByLabelText(/semestre de referência/i), "2026.1");
  await user.type(
    screen.getByLabelText(/instituição responsável/i),
    "Instituto de Computação",
  );
  await user.type(
    screen.getByLabelText(/tipo de comprovante/i),
    "Certificado digital",
  );
}

describe("CertificateMetadataForm", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("salva, anexa a coleção sequencialmente e só então submete a versão autoritativa", async () => {
    const first = evidence("file-1", "certificado-1.pdf", 1);
    const second = evidence("file-2", "certificado-2.pdf", 2);
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, optionsPayload))
      .mockResolvedValueOnce(noDraftResponse())
      .mockResolvedValueOnce(jsonResponse(200, metadataPayload(1)))
      .mockResolvedValueOnce(jsonResponse(201, first, { etag: '"2"' }))
      .mockResolvedValueOnce(jsonResponse(200, { version: 2, files: [first] }))
      .mockResolvedValueOnce(jsonResponse(201, second, { etag: '"3"' }))
      .mockResolvedValueOnce(
        jsonResponse(200, { version: 3, files: [first, second] }),
      )
      .mockResolvedValueOnce(jsonResponse(200, metadataPayload(4)))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          certificate_id: "cert-1",
          metadata_id: "metadata-1",
          file_id: "file-1",
          docente_status: "SUBMETIDO",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);

    expect(await screen.findByText(/metadados do certificado/i)).toBeInTheDocument();
    const user = userEvent.setup();
    await fillRequiredFields(user);
    await user.upload(screen.getByLabelText(/arquivo comprobatório/i), [
      new File(["%PDF-1.4\nconteudo-1"], "certificado-1.pdf", {
        type: "application/pdf",
      }),
      new File(["%PDF-1.4\nconteudo-2"], "certificado-2.pdf", {
        type: "application/pdf",
      }),
    ]);

    await user.click(screen.getByRole("button", { name: /salvar rascunho/i }));
    expect(await screen.findByText(/rascunho salvo/i)).toHaveAttribute("role", "status");
    await user.click(
      screen.getByRole("button", { name: /anexar arquivos selecionados/i }),
    );
    expect(await screen.findByText(/2 arquivo\(s\) anexado\(s\)/i)).toHaveAttribute(
      "role",
      "status",
    );
    expect(screen.getByText(/coleção anexada \(2\/5\)/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /submeter certificado/i }));
    expect(await screen.findByText(/envio recebido pelo sgi/i)).toHaveAttribute(
      "role",
      "status",
    );

    const uploadCalls = fetchMock.mock.calls.filter(([url]) =>
      String(url).endsWith("/file"),
    );
    expect(uploadCalls).toHaveLength(2);
    expect(uploadCalls[0][1]).toEqual(
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({
          "If-Match": '"1"',
          "Idempotency-Key": expect.any(String),
        }),
      }),
    );
    expect(uploadCalls[1][1]).toEqual(
      expect.objectContaining({
        headers: expect.objectContaining({
          "If-Match": '"2"',
          "Idempotency-Key": expect.any(String),
        }),
      }),
    );
    expect(uploadCalls[0][1]?.headers["Idempotency-Key"]).not.toBe(
      uploadCalls[1][1]?.headers["Idempotency-Key"],
    );
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/certificate-metadata/metadata-1/submit",
      { method: "POST", headers: { "If-Match": '"4"' } },
    );
  });

  it("mantém arquivos ainda não enviados quando a sequência falha parcialmente", async () => {
    const first = evidence("file-1", "primeiro.pdf", 1);
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, optionsPayload))
      .mockResolvedValueOnce(noDraftResponse())
      .mockResolvedValueOnce(jsonResponse(200, metadataPayload(1)))
      .mockResolvedValueOnce(jsonResponse(201, first))
      .mockResolvedValueOnce(jsonResponse(200, { version: 2, files: [first] }))
      .mockResolvedValueOnce(
        jsonResponse(503, { detail: { code: "STORAGE_UNAVAILABLE", message: "Storage indisponível." } }),
      )
      .mockResolvedValueOnce(jsonResponse(200, { version: 2, files: [first] }));
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);

    await screen.findByText(/metadados do certificado/i);
    const user = userEvent.setup();
    await fillRequiredFields(user);
    await user.upload(screen.getByLabelText(/arquivo comprobatório/i), [
      new File(["%PDF-1.4\nprimeiro"], "primeiro.pdf", { type: "application/pdf" }),
      new File(["%PDF-1.4\nsegundo"], "segundo.pdf", { type: "application/pdf" }),
    ]);
    await user.click(screen.getByRole("button", { name: /salvar rascunho/i }));
    await screen.findByText(/rascunho salvo/i);
    await user.click(screen.getByRole("button", { name: /anexar arquivos selecionados/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/storage indisponível/i);
    expect(screen.getByText(/1 arquivo\(s\) permaneceram salvos/i)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /remover segundo\.pdf da seleção/i }),
    ).toBeInTheDocument();
    expect(screen.getByText(/coleção anexada \(1\/5\)/i)).toBeInTheDocument();
  });

  it("recusa seleção acima de cinco arquivos antes de criar o rascunho", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, optionsPayload))
      .mockResolvedValueOnce(noDraftResponse());
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);
    await screen.findByText(/metadados do certificado/i);

    const user = userEvent.setup();
    const files = Array.from({ length: 6 }, (_, index) =>
      new File(["%PDF-1.4"], `arquivo-${index + 1}.pdf`, {
        type: "application/pdf",
      }),
    );
    await user.upload(screen.getByLabelText(/arquivo comprobatório/i), files);

    expect(await screen.findByRole("alert")).toHaveTextContent(/no máximo cinco/i);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("recusa arquivo acima de 2.000.000 bytes antes do upload", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, optionsPayload))
      .mockResolvedValueOnce(noDraftResponse());
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);
    await screen.findByText(/metadados do certificado/i);

    const user = userEvent.setup();
    await user.upload(
      screen.getByLabelText(/arquivo comprobatório/i),
      new File([new Uint8Array(2_000_001)], "grande.pdf", {
        type: "application/pdf",
      }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(/no máximo 2 mb/i);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("bloqueia ações quando o perfil acadêmico está pendente", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse(200, {
          ...optionsPayload,
          status: "SEM_PERFIL_ACADEMICO",
          course_id: null,
          course_name: null,
          grade_id: null,
          grade_name: null,
          categories: [],
        }),
      )
      .mockResolvedValueOnce(noDraftResponse());
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);

    expect(await screen.findByText(/complete seu perfil acadêmico antes/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /salvar rascunho/i })).toBeDisabled();
  });

  it("exibe feedback acessível para validação local", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, optionsPayload))
      .mockResolvedValueOnce(noDraftResponse());
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);
    await screen.findByText(/metadados do certificado/i);

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /salvar rascunho/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/nome da atividade/i);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("exibe erro do backend ao salvar sem declarar envio concluído", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, optionsPayload))
      .mockResolvedValueOnce(noDraftResponse())
      .mockResolvedValueOnce(
        jsonResponse(400, {
          detail: "Não há regra curricular ativa para associar os metadados à grade do aluno.",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);
    await screen.findByText(/metadados do certificado/i);

    const user = userEvent.setup();
    await fillRequiredFields(user);
    await user.click(screen.getByRole("button", { name: /salvar rascunho/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/regra curricular ativa/i);
    expect(screen.queryByText(/envio recebido pelo sgi/i)).not.toBeInTheDocument();
  });

  it("retoma rascunho e coleção autoritativa antes de salvar com o ETag atual", async () => {
    const currentFile = evidence("file-retomado", "rascunho.pdf", 1);
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, optionsPayload))
      .mockResolvedValueOnce(
        jsonResponse(200, {
          metadata_id: "metadata-retomado",
          category_id: "AC",
          subtype: null,
          activity_title: "Rascunho persistido",
          declared_hours: 8,
          unit_count: null,
          realization_month: 5,
          realization_year: 2026,
          reference_semester: "2026.1",
          responsible_institution: "Instituto de Computação",
          proof_type: "Declaração",
          project_condition: "SEM_PROJETO",
          project_name: null,
          scholarship_condition: "SEM_BOLSA",
          version: 4,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse(200, { version: 4, files: [currentFile] }),
      )
      .mockResolvedValueOnce(
        jsonResponse(200, { metadata_id: "metadata-retomado", version: 5 }),
      );
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);

    expect(await screen.findByText(/rascunho salvo retomado/i)).toBeInTheDocument();
    expect(screen.getByText(/coleção anexada \(1\/5\)/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "rascunho.pdf" })).toHaveAttribute(
      "href",
      "/sgi/api/academic/certificate-metadata/metadata-retomado/files/file-retomado",
    );

    const user = userEvent.setup();
    await user.clear(screen.getByLabelText(/nome da atividade/i));
    await user.type(
      screen.getByLabelText(/nome da atividade/i),
      "Rascunho retomado e editado",
    );
    await user.click(screen.getByRole("button", { name: /salvar alterações/i }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(4));
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/certificate-metadata/metadata-retomado",
      expect.objectContaining({
        method: "PUT",
        headers: expect.objectContaining({ "If-Match": '"4"' }),
      }),
    );
  });

  it("mantém campo preenchido e exige ação explícita para usar sugestão OCR", async () => {
    const currentFile = evidence("file-ocr", "certificado.pdf", 1);
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, optionsPayload))
      .mockResolvedValueOnce(jsonResponse(200, {
        ...metadataPayload(4),
        category_id: "AC",
        subtype: null,
        unit_count: null,
        lifecycle_status: "DRAFT",
        project_condition: "SEM_PROJETO",
        project_name: null,
        scholarship_condition: "SEM_BOLSA",
      }))
      .mockResolvedValueOnce(jsonResponse(200, { version: 4, files: [currentFile] }))
      .mockResolvedValueOnce(jsonResponse(200, {
        metadata_id: "metadata-1",
        file_id: "file-ocr",
        base_version: 4,
        engine: "tesseract-5.5.3.20260724",
        model: "por.traineddata-4.1.0",
        state: "PARTIAL",
        duration_ms: 412,
        suggestions: [{
          field: "activity_title",
          value: "Título reconhecido",
          file_id: "file-ocr",
          pages: [1],
          state: "FOUND",
        }],
      }));
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);

    expect(await screen.findByText(/rascunho salvo retomado/i)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /usar ocr em certificado.pdf/i }));

    expect(await screen.findByText(/título reconhecido/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/nome da atividade/i)).toHaveValue("Semana Acadêmica de Computação");
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/certificate-metadata/metadata-1/files/file-ocr/ocr",
      expect.objectContaining({ method: "POST", headers: { "If-Match": '"4"' } }),
    );
    await user.click(screen.getByRole("button", { name: /usar sugestão/i }));
    expect(screen.getByLabelText(/nome da atividade/i)).toHaveValue("Título reconhecido");
  });

  it("mantém o preenchimento manual disponível quando o OCR não encontra texto", async () => {
    const currentFile = evidence("file-no-text", "comprovante-sem-texto.pdf", 1);
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, optionsPayload))
      .mockResolvedValueOnce(jsonResponse(200, {
        ...metadataPayload(4),
        category_id: "AC",
        subtype: null,
        unit_count: null,
        lifecycle_status: "DRAFT",
        project_condition: "SEM_PROJETO",
        project_name: null,
        scholarship_condition: "SEM_BOLSA",
      }))
      .mockResolvedValueOnce(jsonResponse(200, { version: 4, files: [currentFile] }))
      .mockResolvedValueOnce(jsonResponse(200, {
        metadata_id: "metadata-1",
        file_id: "file-no-text",
        base_version: 4,
        engine: "tesseract-5.5.3.20260724",
        model: "por.traineddata-4.1.0",
        state: "NO_TEXT",
        duration_ms: 120,
        suggestions: [],
      }))
      .mockResolvedValueOnce(jsonResponse(200, { metadata_id: "metadata-1", version: 5 }));
    vi.stubGlobal("fetch", fetchMock);
    render(<CertificateMetadataForm />);

    expect(await screen.findByText(/rascunho salvo retomado/i)).toBeInTheDocument();
    const user = userEvent.setup();
    const title = screen.getByLabelText(/nome da atividade/i);
    expect(title).toBeEnabled();
    await user.click(screen.getByRole("button", { name: /usar ocr em comprovante-sem-texto\.pdf/i }));
    expect(await screen.findByText(/nenhum texto útil foi encontrado/i)).toBeInTheDocument();
    expect(title).toBeEnabled();
    await user.clear(title);
    await user.type(title, "Preenchimento manual após OCR");
    await user.click(screen.getByRole("button", { name: /salvar alterações/i }));

    expect(await screen.findByText("Rascunho salvo. Você pode continuar editando antes da submissão.")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/sgi/api/academic/certificate-metadata/metadata-1",
      expect.objectContaining({ method: "PUT", headers: expect.objectContaining({ "If-Match": '"4"' }) }),
    );
    expect(JSON.parse(String(fetchMock.mock.calls.at(-1)?.[1]?.body))).toMatchObject({
      activity_title: "Preenchimento manual após OCR",
    });
  });
});
