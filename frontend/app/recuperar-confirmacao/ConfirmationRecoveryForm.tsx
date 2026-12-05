"use client";

import { FormEvent, useState } from "react";

export function ConfirmationRecoveryForm() {
  const [email, setEmail] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitting(true);
    setMessage(null);
    try {
      const response = await fetch("/sgi/api/accounts/confirmation/request", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: email.trim().toLowerCase() }),
      });
      const body = await response.json().catch(() => null);
      setMessage(body?.message ?? "Se os dados forem elegíveis, enviaremos instruções de confirmação.");
    } catch {
      setMessage("Não foi possível processar a solicitação agora. Tente novamente.");
    } finally {
      setSubmitting(false);
    }
  }

  return <form className="registration-form" onSubmit={submit} noValidate>
    <div className="form-field">
      <label className="field-label" htmlFor="confirmation-email">E-mail institucional</label>
      <input id="confirmation-email" type="email" autoComplete="email" value={email}
        onChange={(event) => setEmail(event.target.value)} required />
      <p className="field-hint">A resposta é a mesma exista ou não uma conta elegível.</p>
    </div>
    <button type="submit" disabled={submitting}>{submitting ? "Solicitando..." : "Enviar confirmação"}</button>
    {message ? <p role="status" className="form-feedback success">{message}</p> : null}
  </form>;
}
