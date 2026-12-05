import Link from "next/link";

import { PasswordRecoveryRequestForm } from "./PasswordRecoveryRequestForm";

export default function PasswordRecoveryPage() {
  return (
    <main className="first-access-shell">
      <section className="hero-panel">
        <article className="hero-copy">
          <p className="eyebrow">SGI · Recuperação</p>
          <h1>Recupere o acesso à conta local do SGI.</h1>
          <p className="hero-lead">
            Informe o e-mail da conta própria do SGI para receber uma mensagem
            transacional de segurança com o link de redefinição de senha.
          </p>
          <ul className="highlight-list" aria-label="Características da recuperação">
            <li>O fluxo não autentica com IdUFF.</li>
            <li>O link de redefinição serve apenas para troca de senha.</li>
            <li>A redefinição não abre sessão automaticamente.</li>
          </ul>
        </article>

        <aside className="notice-card" aria-label="Limites da recuperação">
          <p className="card-label">Conta própria</p>
          <h2>Não use senha institucional</h2>
          <ul className="notice-list">
            <li>Use apenas o e-mail cadastrado no SGI.</li>
            <li>A resposta não confirma se o e-mail existe na base.</li>
            <li>
              <Link href="/login">Voltar ao login</Link>
            </li>
          </ul>
        </aside>
      </section>

      <section className="registration-panel" aria-label="Solicitação de recuperação">
        <article className="transition-copy">
          <p className="card-label">Redefinição segura</p>
          <h2>Solicite um link temporário.</h2>
          <p>
            O artefato de recuperação tem validade limitada, não funciona como login
            mágico e não substitui a senha própria do SGI.
          </p>
        </article>

        <PasswordRecoveryRequestForm />
      </section>
    </main>
  );
}
