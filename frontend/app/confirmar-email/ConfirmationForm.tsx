"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

export function ConfirmationForm() {
  const [message, setMessage] = useState("Processando a confirmação...");

  useEffect(() => {
    const token = new URLSearchParams(window.location.hash.slice(1)).get("token");
    history.replaceState(null, "", window.location.pathname);
    if (!token) {
      setMessage("O link não contém uma confirmação válida. Solicite um novo link.");
      return;
    }
    fetch("/sgi/api/accounts/confirmation/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    }).then((response) => response.json()).then((body) => {
      setMessage(body?.message ?? "A solicitação foi processada.");
    }).catch(() => setMessage("Não foi possível processar a confirmação agora."));
  }, []);

  return <div>
    <p role="status">{message}</p>
    <p><Link href="/login">Ir para o login</Link></p>
  </div>;
}
