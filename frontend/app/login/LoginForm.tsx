"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";

type Feedback = {
  kind: "success" | "error";
  message: string;
} | null;

function readErrorMessage(payload: unknown): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }

  return "Não foi possível autenticar a conta. Revise os dados e tente novamente.";
}

function readRedirect(payload: unknown): string | null {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "redirect_to" in payload &&
    typeof payload.redirect_to === "string"
  ) {
    return payload.redirect_to;
  }

  return null;
}

export function LoginForm() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFeedback(null);

    const normalizedEmail = email.trim().toLowerCase();

    if (!normalizedEmail) {
      setFeedback({ kind: "error", message: "Informe o e-mail da conta SGI." });
      return;
    }

    if (!password) {
      setFeedback({ kind: "error", message: "Informe a senha própria do SGI." });
      return;
    }

    setIsSubmitting(true);

    try {
      const response = await fetch("/sgi/api/auth/login", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          email: normalizedEmail,
          plain_password: password,
        }),
      });
      const payload: unknown = await response.json().catch(() => null);

      if (!response.ok) {
        setFeedback({ kind: "error", message: readErrorMessage(payload) });
        return;
      }

      const redirectTo = readRedirect(payload);
      if (!redirectTo) {
        setFeedback({
          kind: "error",
          message:
            "O backend autenticou a conta, mas não informou o destino por perfil.",
        });
        return;
      }

      setPassword("");
      setFeedback({
        kind: "success",
        message: "Login realizado com sucesso. Redirecionando para sua área do SGI.",
      });
      router.push(redirectTo);
    } catch {
      setFeedback({
        kind: "error",
        message:
          "Não foi possível alcançar o backend do SGI. Verifique se a API está em execução.",
      });
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <form className="registration-form" onSubmit={handleSubmit} noValidate>
      <div className="form-field">
        <label className="field-label" htmlFor="login-email">
          E-mail da conta SGI
        </label>
        <input
          id="login-email"
          name="email"
          type="email"
          autoComplete="email"
          inputMode="email"
          placeholder="email@exemplo.com"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          required
        />
      </div>

      <div className="form-field">
        <label className="field-label" htmlFor="login-password">
          Senha própria do SGI
        </label>
        <input
          id="login-password"
          name="password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          required
        />
        <p className="field-hint">
          Use a senha criada para a conta local do SGI. Este login não autentica via
          IdUFF e não exige e-mail institucional para contas privilegiadas já
          cadastradas.
        </p>
      </div>

      <button type="submit" disabled={isSubmitting}>
        {isSubmitting ? "Entrando..." : "Entrar no SGI"}
      </button>

      <p className="field-hint">
        <Link href="/recuperar-senha">Esqueci minha senha do SGI</Link>
      </p>
      <p className="field-hint">
        <Link href="/recuperar-confirmacao">Reenviar confirmação do e-mail</Link>
      </p>

      {feedback ? (
        <p
          className={`form-feedback ${feedback.kind}`}
          role={feedback.kind === "error" ? "alert" : "status"}
        >
          {feedback.message}
        </p>
      ) : null}
    </form>
  );
}
