import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { buildBackendUrl } from "../api/_backend";
import { SESSION_COOKIE_NAME } from "../api/_sessionCookie";
import { LogoutButton } from "./LogoutButton";

type UserProfile = "ALUNO" | "VALIDADOR" | "ADMINISTRADOR";

type CurrentAccount = {
  name: string;
  email: string;
  profile: UserProfile;
};

type AuthenticatedLandingProps = {
  expectedProfile: UserProfile;
  label: string;
  title: string;
  description: string;
  sessionNote?: string;
};

const profileDestinations: Record<UserProfile, string> = {
  ALUNO: "/aluno",
  VALIDADOR: "/validador",
  ADMINISTRADOR: "/admin",
};

async function readCurrentAccount(): Promise<CurrentAccount> {
  const cookieStore = await cookies();
  const sessionCookie = cookieStore.get(SESSION_COOKIE_NAME);

  if (!sessionCookie) {
    redirect("/login");
  }

  try {
    const response = await fetch(buildBackendUrl("/auth/me"), {
      headers: {
        cookie: `${sessionCookie.name}=${sessionCookie.value}`,
      },
      cache: "no-store",
    });

    if (!response.ok) {
      redirect("/login");
    }

    return (await response.json()) as CurrentAccount;
  } catch {
    redirect("/login");
  }
}

export async function AuthenticatedLanding({
  expectedProfile,
  label,
  title,
  description,
  sessionNote = "Sessão autenticada e redirecionada conforme o perfil.",
}: AuthenticatedLandingProps) {
  const account = await readCurrentAccount();

  if (account.profile !== expectedProfile) {
    redirect(profileDestinations[account.profile] ?? "/login");
  }

  return (
    <main className="first-access-shell">
      <section className="hero-panel">
        <article className="hero-copy">
          <p className="eyebrow">{label}</p>
          <h1>{title}</h1>
          <p className="hero-lead">{description}</p>
        </article>

        <aside className="notice-card" aria-label="Sessão autenticada">
          <p className="card-label">Sessão ativa</p>
          <h2>{account.name}</h2>
          <ul className="notice-list">
            <li>{account.email}</li>
            <li>Perfil: {account.profile}</li>
            <li>{sessionNote}</li>
          </ul>
          <LogoutButton />
        </aside>
      </section>
    </main>
  );
}
