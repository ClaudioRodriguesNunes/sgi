"use client";

import { FormEvent, useState } from "react";

type CadastroFormProps = {
  initialEmail: string;
};

type Feedback = {
  kind: "success" | "error";
  message: string;
} | null;

const institutionalEmailPattern = /^[^@\s]+@id\.uff\.br$/i;
const minimumPasswordLength = 8;
const genericRegistrationErrorMessage =
  "Não foi possível concluir o cadastro com os dados informados. Confira as informações ou use Entrar se já possuir conta.";
const sensitiveDuplicateErrorPatterns = [
  /já está cadastrado/i,
  /conta já existente/i,
  /conta existente/i,
  /usuário já existe/i,
  /usuário existente/i,
  /e-?mail em uso/i,
];

function isSensitiveDuplicateError(message: string): boolean {
  return sensitiveDuplicateErrorPatterns.some((pattern) => pattern.test(message));
}

function readErrorMessage(payload: unknown): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    if (isSensitiveDuplicateError(payload.detail)) {
      return genericRegistrationErrorMessage;
    }

    return payload.detail;
  }

  return genericRegistrationErrorMessage;
}

export function CadastroForm({ initialEmail }: CadastroFormProps) {
  const [name, setName] = useState("");
  const [email, setEmail] = useState(initialEmail);
  const [password, setPassword] = useState("");
  const [passwordConfirmation, setPasswordConfirmation] = useState("");
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFeedback(null);

    const normalizedEmail = email.trim().toLowerCase();

    if (!name.trim()) {
      setFeedback({ kind: "error", message: "Informe seu nome completo." });
      return;
    }

    if (!institutionalEmailPattern.test(normalizedEmail)) {
      setFeedback({
        kind: "error",
        message: "Informe um e-mail institucional do domínio id.uff.br.",
      });
      return;
    }

    if (password.length < minimumPasswordLength) {
      setFeedback({
        kind: "error",
        message: "A senha própria do SGI deve ter pelo menos 8 caracteres.",
      });
      return;
    }

    if (password !== passwordConfirmation) {
      setFeedback({ kind: "error", message: "A confirmação da senha não confere." });
      return;
    }

    setIsSubmitting(true);

    try {
      const response = await fetch("/sgi/api/accounts/local-identity", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          name: name.trim(),
          email: normalizedEmail,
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
          "Cadastro recebido. Enviamos um link de confirmação para o e-mail institucional informado. Confirme-o antes de entrar.",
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
      <div className="form-field">
        <label className="field-label" htmlFor="full-name">
          Nome completo
        </label>
        <input
          id="full-name"
          name="name"
          type="text"
          autoComplete="name"
          value={name}
          onChange={(event) => setName(event.target.value)}
          required
        />
      </div>

      <div className="form-field">
        <label className="field-label" htmlFor="registration-email">
          E-mail institucional
        </label>
        <input
          id="registration-email"
          name="email"
          type="email"
          autoComplete="email"
          inputMode="email"
          placeholder="seu.nome@id.uff.br"
          pattern=".+@id\.uff\.br"
          title="Informe um e-mail institucional do domínio id.uff.br."
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          required
        />
        <p className="field-hint">
          Este e-mail será validado no backend e deve pertencer ao domínio id.uff.br.
        </p>
      </div>

      <div className="form-field">
        <label className="field-label" htmlFor="sgi-password">
          Senha própria do SGI
        </label>
        <input
          id="sgi-password"
          name="password"
          type="password"
          autoComplete="new-password"
          minLength={minimumPasswordLength}
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          required
        />
        <p className="field-hint">
          Use pelo menos 8 caracteres. Não informe senha do IdUFF; esta senha
          pertence apenas à conta local do SGI.
        </p>
      </div>

      <div className="form-field">
        <label className="field-label" htmlFor="sgi-password-confirmation">
          Confirmação da senha própria do SGI
        </label>
        <input
          id="sgi-password-confirmation"
          name="passwordConfirmation"
          type="password"
          autoComplete="new-password"
          minLength={minimumPasswordLength}
          value={passwordConfirmation}
          onChange={(event) => setPasswordConfirmation(event.target.value)}
          required
        />
      </div>

      <button type="submit" disabled={isSubmitting}>
        {isSubmitting ? "Criando conta..." : "Criar conta própria do SGI"}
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
