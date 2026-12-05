import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AcademicDashboard } from "./AcademicDashboard";

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
  };
}

const envelope = {
  dashboard_type: "VALIDATOR",
  reference_at: "2026-10-14T12:00:00Z",
  generated_at: "2026-10-14T12:00:01Z",
  query_definition: { scope_type: "SINGLE_COURSE", course_ids: ["course-1"] },
  rule_context: {
    status: "COMPLETE",
    versions: [{ version_id: "rule-1", checksum: "a".repeat(64) }],
  },
  metrics: [
    {
      key: "PENDING_VALIDATION",
      label: "Pendentes de validação",
      unit: "CERTIFICATES",
      value: 2,
      state: "COMPLETE",
      drill_down: {
        kind: "OPERATIONAL_REPORT",
        href: "/validador?report=pending-validation&course_id=course-1#academic-operational-reports-title",
      },
    },
  ],
  breakdowns: [],
  limitations: [],
  correlation_id: "corr-1",
};

describe("AcademicDashboard OV2-07", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("renderiza envelope, referência e filtros sem oferecer exportação", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/reports/capabilities") {
        return Promise.resolve(jsonResponse(200, { can_view_dashboards: true, can_reprocess: false }));
      }
      if (url === "/sgi/api/academic/validators/me/courses") {
        return Promise.resolve(
          jsonResponse(200, [
            { course_id: "course-1", code: "CC", name: "Computação", active: true },
          ]),
        );
      }
      if (url.startsWith("/sgi/api/academic/validator-dashboard?")) {
        return Promise.resolve(jsonResponse(200, envelope));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("crypto", { randomUUID: () => "idem-dashboard-1234" });

    render(
      <AcademicDashboard
        mode="VALIDATOR"
        courseSource="/sgi/api/academic/validators/me/courses"
      />,
    );

    expect(await screen.findByText("Pendentes de validação")).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Ver detalhes de pendentes de validação" }),
    ).toHaveAttribute(
      "href",
      "/sgi/validador?report=pending-validation&course_id=course-1#academic-operational-reports-title",
    );
    expect(screen.getByText(/2026-10-14T12:00:00Z/)).toBeInTheDocument();
    expect(await screen.findByRole("option", { name: "CC — Computação" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /exportar/i })).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringMatching(/^\/sgi\/api\/academic\/validator-dashboard\?/),
      expect.objectContaining({
        headers: { "idempotency-key": "idem-dashboard-1234" },
        cache: "no-store",
      }),
    );
  });

  it("distingue resultado vazio de carregamento e erro", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/reports/capabilities") {
        return Promise.resolve(jsonResponse(200, { can_view_dashboards: true, can_reprocess: false }));
      }
      if (url === "/sgi/api/academic/courses") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url.startsWith("/sgi/api/academic/admin-dashboard?")) {
        return Promise.resolve(
          jsonResponse(200, {
            ...envelope,
            dashboard_type: "ADMIN",
            metrics: envelope.metrics.map((metric) => ({
              ...metric,
              value: 0,
              drill_down: null,
            })),
          }),
        );
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("crypto", { randomUUID: () => "idem-dashboard-empty" });

    render(
      <AcademicDashboard mode="ADMIN" courseSource="/sgi/api/academic/courses" />,
    );

    expect(
      await screen.findByText("Nenhum registro encontrado para o recorte informado."),
    ).toBeInTheDocument();
  });

  it("anuncia processamento multicurso e expõe cancelamento autorizado", async () => {
    const task = {
      task_id: "task-1",
      status: "QUEUED",
      progress: { current: 0, total: null, unit: "ROWS" },
      cancellable: true,
      reprocessable: false,
    };
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/reports/capabilities") {
        return Promise.resolve(jsonResponse(200, { can_view_dashboards: true, can_reprocess: false }));
      }
      if (url === "/sgi/api/academic/courses") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url.startsWith("/sgi/api/academic/admin-dashboard?")) {
        return Promise.resolve(jsonResponse(202, { task }));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("crypto", { randomUUID: () => "idem-dashboard-5678" });

    render(
      <AcademicDashboard mode="ADMIN" courseSource="/sgi/api/academic/courses" />,
    );

    expect(await screen.findByText(/QUEUED/)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Cancelar processamento" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /exportar/i })).not.toBeInTheDocument();
  });

  it("coloca foco no retry após erro seguro", async () => {
    const user = userEvent.setup();
    let attempts = 0;
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/reports/capabilities") {
        return Promise.resolve(jsonResponse(200, { can_view_dashboards: true, can_reprocess: false }));
      }
      if (url === "/sgi/api/academic/courses") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url.startsWith("/sgi/api/academic/admin-dashboard?")) {
        attempts += 1;
        return Promise.resolve(
          attempts === 1
            ? jsonResponse(503, { detail: { message: "Dashboard indisponível." } })
            : jsonResponse(200, { ...envelope, dashboard_type: "ADMIN" }),
        );
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("crypto", { randomUUID: () => "idem-dashboard-9012" });

    render(
      <AcademicDashboard mode="ADMIN" courseSource="/sgi/api/academic/courses" />,
    );

    const retry = await screen.findByRole("button", { name: "Tentar novamente" });
    await waitFor(() => expect(retry).toHaveFocus());
    await user.click(retry);
    expect(await screen.findByText("Pendentes de validação")).toBeInTheDocument();
  });

  it("falha de forma segura quando não há autorização efetiva", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/reports/capabilities") {
        return Promise.resolve(jsonResponse(200, { can_view_dashboards: false, can_reprocess: false }));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AcademicDashboard mode="ADMIN" courseSource="/sgi/api/academic/courses" />);

    expect(await screen.findByText(/dashboard indisponível para a autorização efetiva/i)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
