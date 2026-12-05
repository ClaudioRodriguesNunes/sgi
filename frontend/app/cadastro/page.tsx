import { CadastroForm } from "./CadastroForm";

type CadastroPageProps = {
  searchParams?: Promise<{
    email?: string | string[];
  }>;
};

function readInstitutionalEmail(email: string | string[] | undefined): string {
  if (Array.isArray(email)) {
    return email[0] ?? "";
  }

  return email ?? "";
}

export default async function CadastroPage({ searchParams }: CadastroPageProps) {
  const params = (await searchParams) ?? {};
  const institutionalEmail = readInstitutionalEmail(params.email);

  return (
    <main className="first-access-shell">
      <section className="hero-panel">
        <article className="hero-copy">
          <p className="eyebrow">SGI · Cadastro de aluno</p>
          <h1>Crie sua conta própria do SGI sem usar senha institucional.</h1>
          <p className="hero-lead">
            Esta etapa materializa o cadastro inicial real do aluno no V0,
            usando e-mail institucional e senha própria do SGI.
          </p>
          <ul className="highlight-list" aria-label="Características do cadastro">
            <li>O e-mail informado no primeiro acesso pode vir pré-preenchido.</li>
            <li>O backend valida o domínio institucional id.uff.br.</li>
            <li>O cadastro cria uma conta local de aluno, sem login automático.</li>
          </ul>
        </article>

        <aside className="notice-card" aria-label="Limites do cadastro">
          <p className="card-label">Importante</p>
          <h2>Conta própria, sem IdUFF</h2>
          <ul className="notice-list">
            <li>Não informe senha institucional.</li>
            <li>Não há integração real com IdUFF ou SIGA.</li>
            <li>O formulário público cria apenas conta de aluno.</li>
          </ul>
        </aside>
      </section>

      <section className="registration-panel" aria-label="Formulário de cadastro de aluno">
        <article className="transition-copy">
          <p className="card-label">Dados obrigatórios</p>
          <h2>Informe apenas os dados necessários para criar a conta inicial.</h2>
          <p>
            Este formulário coleta nome completo, e-mail institucional, senha
            própria do SGI e confirmação da senha. Matrícula, curso, grade e
            demais dados acadêmicos ficam para a etapa própria da US-04.
          </p>
        </article>

        <CadastroForm initialEmail={institutionalEmail} />
      </section>

      <section className="content-grid" aria-label="Contexto e limites do cadastro">
        <article className="content-card">
          <p className="card-label">Perfil nesta rodada</p>
          <h2>Cadastro público restrito ao aluno</h2>
          <p>
            O fluxo público não permite escolher perfil de validador ou
            administrador. A conta criada aqui é sempre de aluno.
          </p>
        </article>

        <article className="content-card accent-card">
          <p className="card-label">Mensagem obrigatória</p>
          <h2>Sem senha do IdUFF</h2>
          <p>
            O SGI não solicita senha institucional e não autentica o usuário via
            IdUFF nesta etapa do V0. A senha informada é somente da conta local do SGI.
          </p>
        </article>

        <article className="content-card">
          <p className="card-label">Fora desta onda</p>
          <h2>Sem login e sem vínculo acadêmico</h2>
          <p>
            Esta rodada não abre sessão, não redireciona por perfil e não coleta
            matrícula, curso ou grade curricular.
          </p>
        </article>
      </section>
    </main>
  );
}
