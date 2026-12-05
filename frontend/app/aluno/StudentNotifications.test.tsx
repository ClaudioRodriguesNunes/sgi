import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { StudentNotifications } from "./StudentNotifications";

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
  };
}

const notificationPayload = {
  notification_id: "notificacao-1",
  event_type: "SUBMISSAO_RECEBIDA",
  title: "Certificado enviado",
  message:
    "Envio recebido pelo SGI. O certificado ficará disponível para análise docente, sem confirmação automática no IdUFF.",
  related_entity_type: "submitted_certificate",
  related_entity_id: "certificado-1",
  created_at: "2026-05-26T12:00:00+00:00",
  recipient_user_id: "student-1",
  channel: "INTERNAL",
  event_reason: "NOVA_SUBMISSAO",
  academic_state: "SUBMETIDO",
  operational_state: null,
  revision_id: "revision-1",
  course_id: "course-1",
};

describe("StudentNotifications", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("exibe estado de carregamento enquanto busca notificações internas", () => {
    const fetchMock = vi.fn().mockReturnValue(new Promise(() => undefined));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentNotifications />);

    expect(
      screen.getByText("Carregando notificações internas..."),
    ).toHaveAttribute("role", "status");
  });

  it("lista notificações internas com contexto do processo", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, [notificationPayload]));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentNotifications />);

    expect(await screen.findByText("Certificado enviado")).toBeInTheDocument();
    expect(screen.getByText(/envio recebido pelo SGI/i)).toBeInTheDocument();
    expect(screen.getByText("Contexto")).toBeInTheDocument();
    expect(
      screen.getByText("Relacionado a certificado submetido no histórico."),
    ).toBeInTheDocument();
    expect(screen.getByText("Data")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/sgi/api/academic/notifications", {
      cache: "no-store",
    });
  });

  it("exibe estado vazio orientativo sem prometer canal externo", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(jsonResponse(200, []));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentNotifications />);

    expect(
      await screen.findByText(/nenhuma notificação interna disponível/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/não há envio por e-mail, SMS ou push no V0/i))
      .toBeInTheDocument();
  });

  it("exibe erro acessível quando a listagem falha", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(500, {
        detail: "Falha controlada",
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentNotifications />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Falha controlada");
  });

  it("exibe erro acessível quando a resposta 200 vem malformada", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(200, { notifications: [] }));
    vi.stubGlobal("fetch", fetchMock);

    render(<StudentNotifications />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Resposta inesperada ao carregar notificações internas.",
    );
    expect(
      screen.queryByText(/nenhuma notificação interna disponível/i),
    ).not.toBeInTheDocument();
  });
});
