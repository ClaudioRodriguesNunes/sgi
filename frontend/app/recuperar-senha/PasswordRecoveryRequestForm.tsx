"use client";

import { FormEvent, useState } from "react";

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

  return "Não foi possível solicitar a recuperação de senha.";
}

function readSuccessMessage(payload: unknown): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "message" in payload &&
    typeof payload.message === "string"
  ) {
    return payload.message;
  }

  return "Se existir uma conta local ativa para esse e-mail, enviaremos as instruções.";
}

export function PasswordRecoveryRequestForm() {
  const [email, setEmail] = useState("");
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

    setIsSubmitting(true);

    try {
      const response = await fetch("/sgi/api/auth/password-recovery/request", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ email: normalizedEmail }),
      });
      const payload: unknown = await response.json().catch(() => null);

      if (!response.ok) {
        setFeedback({ kind: "error", message: readErrorMessage(payload) });
        return;
      }

      setFeedback({ kind: "success", message: readSuccessMessage(payload) });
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
        <label className="field-label" htmlFor="recovery-email">
          E-mail da conta SGI
        </label>
        <input
          id="recovery-email"
          name="email"
          type="email"
          autoComplete="email"
          inputMode="email"
          placeholder="seu.nome@id.uff.br"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          required
        />
        <p className="field-hint">
          Se houver conta local ativa para esse e-mail, o SGI enviará uma mensagem
          transacional de segurança para redefinir a senha.
        </p>
      </div>

      <button type="submit" disabled={isSubmitting}>
        {isSubmitting ? "Solicitando..." : "Solicitar recuperação"}
      </button>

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
