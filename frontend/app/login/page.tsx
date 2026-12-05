import { LoginForm } from "./LoginForm";

export default function LoginPage() {
  return (
    <main className="first-access-shell">
      <section className="hero-panel">
        <article className="hero-copy">
          <p className="eyebrow">SGI · Login</p>
          <h1>Acesse o SGI com sua conta própria do sistema.</h1>
          <p className="hero-lead">
            Esta etapa abre uma sessão local para contas já criadas e ativas no SGI,
            usando e-mail e senha próprios do sistema.
          </p>
          <ul className="highlight-list" aria-label="Características do login">
            <li>As credenciais são validadas pelo backend do SGI.</li>
            <li>O redirecionamento respeita o perfil associado à conta.</li>
            <li>Não há autenticação real com IdUFF, SSO ou link mágico no V0.</li>
          </ul>
        </article>

        <aside className="notice-card" aria-label="Limites do login">
          <p className="card-label">Importante neste V0</p>
          <h2>Conta local, sem IdUFF</h2>
          <ul className="notice-list">
            <li>Não informe senha do IdUFF.</li>
            <li>Use apenas a senha própria criada para o SGI.</li>
            <li>Recuperação de senha usa e-mail transacional de segurança.</li>
          </ul>
        </aside>
      </section>

      <section className="registration-panel" aria-label="Formulário de login">
        <article className="transition-copy">
          <p className="card-label">Acesso autenticado</p>
          <h2>Entre com e-mail e senha do SGI.</h2>
          <p>
            O sistema valida a conta local, abre uma sessão autenticada e direciona
            o usuário para a área mínima correspondente ao perfil cadastrado.
          </p>
        </article>

        <LoginForm />
      </section>
    </main>
  );
}
