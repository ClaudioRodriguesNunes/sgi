"use client";

import Link from "next/link";
import { FormEvent, useState } from "react";

type Feedback = {
  kind: "success" | "error";
  message: string;
} | null;

type ResetPasswordFormProps = {
  initialToken: string;
};

const minimumPasswordLength = 8;

function readErrorMessage(payload: unknown): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }

  return "Não foi possível redefinir a senha.";
}

export function ResetPasswordForm({ initialToken }: ResetPasswordFormProps) {
  const [password, setPassword] = useState("");
  const [passwordConfirmation, setPasswordConfirmation] = useState("");
  const [feedback, setFeedback] = useState<Feedback>(
    initialToken
      ? null
      : {
          kind: "error",
          message:
            "Link de redefinição ausente. Solicite uma nova recuperação de senha.",
        },
  );
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (!initialToken) {
      setFeedback({
        kind: "error",
        message: "Link de redefinição ausente ou inválido.",
      });
      return;
    }

    if (password.length < minimumPasswordLength) {
      setFeedback({
        kind: "error",
        message: "A nova senha própria do SGI deve ter pelo menos 8 caracteres.",
      });
      return;
    }

    if (password !== passwordConfirmation) {
      setFeedback({ kind: "error", message: "As senhas informadas não conferem." });
      return;
    }

    setIsSubmitting(true);
    setFeedback(null);

    try {
      const response = await fetch("/sgi/api/auth/password-recovery/reset", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          token: initialToken,
          plain_password: password,
        }),
      });
      const payload: unknown = await response.json().catch(() => null);

      if (!response.ok) {
        setFeedback({ kind: "error", message: readErrorMessage(payload) });
        return;
      }

      setPassword("");
      setPasswordConfirmation("");
      setFeedback({
        kind: "success",
        message:
          "Senha redefinida com sucesso. Entre novamente usando a senha própria do SGI.",
      });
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
      <input type="hidden" name="token" value={initialToken} />

      <div className="form-field">
        <label className="field-label" htmlFor="new-password">
          Nova senha própria do SGI
        </label>
        <input
          id="new-password"
          name="password"
          type="password"
          autoComplete="new-password"
          minLength={minimumPasswordLength}
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          required
        />
      </div>

      <div className="form-field">
        <label className="field-label" htmlFor="new-password-confirmation">
          Confirme a nova senha própria do SGI
        </label>
        <input
          id="new-password-confirmation"
          name="passwordConfirmation"
          type="password"
          autoComplete="new-password"
          minLength={minimumPasswordLength}
          value={passwordConfirmation}
          onChange={(event) => setPasswordConfirmation(event.target.value)}
          required
        />
        <p className="field-hint">
          Use pelo menos 8 caracteres. A redefinição troca a senha local do SGI e
          não abre sessão automaticamente.
        </p>
      </div>

      <button type="submit" disabled={isSubmitting || !initialToken}>
        {isSubmitting ? "Redefinindo..." : "Redefinir senha"}
      </button>

      {feedback ? (
        <p
          className={`form-feedback ${feedback.kind}`}
          role={feedback.kind === "error" ? "alert" : "status"}
        >
          {feedback.message}
        </p>
      ) : null}

      <p className="field-hint">
        <Link href="/login">Voltar ao login</Link>
      </p>
    </form>
  );
}
