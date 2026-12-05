import { ResetPasswordForm } from "./ResetPasswordForm";

type ResetPasswordPageProps = {
  searchParams?: Promise<{
    token?: string | string[];
  }>;
};

export default async function ResetPasswordPage({
  searchParams,
}: ResetPasswordPageProps) {
  const params = await searchParams;
  const token = Array.isArray(params?.token) ? params?.token[0] : params?.token;

  return (
    <main className="first-access-shell">
      <section className="hero-panel">
        <article className="hero-copy">
          <p className="eyebrow">SGI · Nova senha</p>
          <h1>Defina uma nova senha própria do SGI.</h1>
          <p className="hero-lead">
            O link recebido autoriza apenas a troca da senha local. Ele não autentica
            automaticamente e não tem relação com credenciais do IdUFF.
          </p>
          <ul className="highlight-list" aria-label="Características da redefinição">
            <li>O token tem validade limitada.</li>
            <li>O token não é exibido na interface pública.</li>
            <li>Após redefinir, volte ao login para abrir uma nova sessão.</li>
          </ul>
        </article>

        <aside className="notice-card" aria-label="Limites da redefinição">
          <p className="card-label">Segurança</p>
          <h2>Sem sessão automática</h2>
          <ul className="notice-list">
            <li>A nova senha vale apenas para a conta local do SGI.</li>
            <li>Não informe senha institucional.</li>
            <li>Solicite novo link se a validade tiver expirado.</li>
          </ul>
        </aside>
      </section>

      <section className="registration-panel" aria-label="Formulário de nova senha">
        <article className="transition-copy">
          <p className="card-label">Redefinição</p>
          <h2>Troque sua senha local.</h2>
          <p>
            A senha será atualizada no backend do SGI usando armazenamento seguro por
            hash. O link de recuperação não funciona como magic link.
          </p>
        </article>

        <ResetPasswordForm initialToken={token ?? ""} />
      </section>
    </main>
  );
}
