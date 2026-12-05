"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

export function LogoutButton() {
  const router = useRouter();
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleLogout() {
    setIsSubmitting(true);
    try {
      await fetch("/sgi/api/auth/logout", { method: "POST" });
    } finally {
      router.push("/");
    }
  }

  return (
    <button
      className="secondary-action"
      type="button"
      onClick={handleLogout}
      disabled={isSubmitting}
    >
      {isSubmitting ? "Saindo..." : "Sair do SGI"}
    </button>
  );
}
