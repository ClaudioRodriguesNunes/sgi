import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CertificateMetadataForm } from "./CertificateMetadataForm";

const response = (status: number, body: unknown) => ({
  ok: status >= 200 && status < 300,
  status,
  headers: new Headers(),
  json: vi.fn().mockResolvedValue(body),
});

describe("OV2-09 A11Y harness", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("expõe nomes acessíveis, estados e regiões de feedback do fluxo", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(response(200, {
        status: "SEM_PROGRESSO", course_id: "course-1", course_name: "Curso",
        grade_id: "grade-1", grade_name: "Grade", categories: [],
      }))
      .mockResolvedValueOnce(response(404, { detail: "Rascunho não encontrado" })));

    render(<CertificateMetadataForm />);

    expect(await screen.findByRole("heading", { name: /metadados do certificado/i })).toBeInTheDocument();
    expect(screen.getByRole("form")).toHaveAccessibleName(/metadados da submissão de certificado/i);
    expect(screen.getByLabelText(/nome da atividade/i)).toBeRequired();
    expect(screen.getByLabelText(/arquivo comprobatório/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /salvar rascunho/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /anexar arquivos selecionados/i })).toBeDisabled();
    expect(screen.getByText(/selecione de 1 a 5 arquivos/i)).toBeInTheDocument();
  });
});
