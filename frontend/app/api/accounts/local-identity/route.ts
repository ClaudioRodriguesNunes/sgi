import { NextResponse } from "next/server";

import { buildBackendUrl } from "../../_backend";

const publicRegistrationFailureDetail =
  "Não foi possível concluir o cadastro com os dados informados. Confira as informações ou use Entrar se já possuir conta.";

export async function POST(request: Request) {
  const payload = await request.json();

  try {
    const response = await fetch(buildBackendUrl("/accounts/local-identity"), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        name: payload.name,
        email: payload.email,
        plain_password: payload.plain_password,
        profile: "ALUNO",
      }),
    });

    const responseBody = await response.json().catch(() => null);

    if (!response.ok) {
      return NextResponse.json(
        { detail: publicRegistrationFailureDetail },
        { status: response.status === 409 ? 400 : response.status },
      );
    }

    return NextResponse.json(responseBody, { status: response.status });
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para criar a conta local.",
      },
      { status: 502 },
    );
  }
}
