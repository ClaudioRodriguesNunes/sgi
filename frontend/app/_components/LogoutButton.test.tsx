import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LogoutButton } from "./LogoutButton";

const pushMock = vi.hoisted(() => vi.fn());

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: pushMock }),
}));

describe("LogoutButton", () => {
  afterEach(() => {
    cleanup();
    pushMock.mockReset();
    vi.unstubAllGlobals();
  });

  it("encerra a sessão pelo endpoint e retorna à página pública inicial", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true });
    vi.stubGlobal("fetch", fetchMock);

    render(<LogoutButton />);
    await userEvent.setup().click(screen.getByRole("button", { name: /sair do sgi/i }));

    await waitFor(() => expect(pushMock).toHaveBeenCalledWith("/"));
    expect(fetchMock).toHaveBeenCalledWith("/sgi/api/auth/logout", { method: "POST" });
  });
});
