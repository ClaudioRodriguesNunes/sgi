"use client";

import { useState } from "react";

import { CadastroForm } from "./cadastro/CadastroForm";
import { LoginForm } from "./login/LoginForm";

type AccessMode = "login" | "cadastro";

const guidedHighlights = [
  "Fluxo inicial simples para reduzir atrito no primeiro acesso.",
  "Conta própria do SGI, separada de credenciais institucionais.",
  "Acompanhamento contínuo do processo acadêmico em um sistema próprio."
];

const firstAccessBoundaries = [
  "O SGI não integra de forma real com o IdUFF nesta etapa do V0.",
  "A tela não solicita senha institucional.",
  "O acesso inicial acontece em um fluxo próprio do SGI."
];

const transitionSteps = [
  "Escolha Entrar antes de informar dados quando a conta SGI já existir.",
  "Use Cadastrar apenas para autocadastro público de aluno com e-mail @id.uff.br.",
  "Validador e administrador entram com conta local previamente provisionada, sem autocadastro público."
];

const systemScope = [
  "Centralizar certificados de Atividades Complementares.",
  "Apoiar o acompanhamento do processo sem confundir etapa docente e etapa institucional.",
  "Oferecer uma entrada clara para o uso contínuo do sistema ao longo do curso."
];

export default function FirstAccessPage() {
  const [accessMode, setAccessMode] = useState<AccessMode>("login");
  const isLoginMode = accessMode === "login";

  return (
    <main className="first-access-shell">
      <section className="hero-panel">
        <div className="hero-copy">
          <p className="eyebrow">SGI · Primeiro acesso</p>
          <h1>Entre no SGI por um fluxo próprio, claro e sem senha institucional.</h1>
          <p className="hero-lead">
            O Sistema de Gestão de Atividades Complementares foi pensado para
            acompanhar a jornada acadêmica do aluno desde o início, com uma
            entrada pública simples e aderente ao V0 do projeto.
          </p>
          <ul className="highlight-list" aria-label="Características do primeiro acesso">
            {guidedHighlights.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>

        <aside className="notice-card" aria-label="Limites do primeiro acesso">
          <p className="card-label">Importante neste V0</p>
          <h2>Sem integração institucional real</h2>
          <ul className="notice-list">
            {firstAccessBoundaries.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </aside>
      </section>

      <section className="transition-panel" aria-label="Entrada pública do SGI">
        <article className="transition-copy">
          <p className="card-label">Entrada pública</p>
          <h2>Escolha entre entrar na conta existente ou iniciar o cadastro de aluno.</h2>
          <p>
            O SGI continua sem autenticação real com o IdUFF e sem uso de senha
            institucional. A tela pública não consulta se uma conta existe antes da
            escolha: quem já possui conta usa o login local; quem é aluno e ainda
            não possui conta usa o cadastro público com e-mail institucional.
          </p>
          <p className="field-hint">
            Contas de validador e administrador não são criadas pelo cadastro público.
            Elas devem existir antes do login.
          </p>
          <ul className="transition-list">
            {transitionSteps.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </article>

        <section className="access-choice-card" aria-label="Escolha de acesso ao SGI">
          <p className="card-label">Escolha antes de informar dados</p>
          <div className="access-tabs" role="tablist" aria-label="Tipo de acesso">
            <button
              id="access-login-tab"
              className={`access-tab${isLoginMode ? " active" : ""}`}
              type="button"
              role="tab"
              aria-selected={isLoginMode}
              aria-controls="access-panel"
              onClick={() => setAccessMode("login")}
            >
              Entrar
            </button>
            <button
              id="access-cadastro-tab"
              className={`access-tab${!isLoginMode ? " active" : ""}`}
              type="button"
              role="tab"
              aria-selected={!isLoginMode}
              aria-controls="access-panel"
              onClick={() => setAccessMode("cadastro")}
            >
              Cadastrar
            </button>
          </div>

          <div className="access-choice-summary">
            <h3>
              {isLoginMode ? "Entrar com conta local do SGI" : "Cadastrar aluno no SGI"}
            </h3>
            <p>
              {isLoginMode
                ? "Use o e-mail e a senha própria da conta SGI. Este fluxo atende ALUNO, VALIDADOR e ADMINISTRADOR conforme o perfil já registrado."
                : "O cadastro público cria apenas conta de ALUNO e exige e-mail institucional do domínio id.uff.br."}
            </p>
          </div>

          <div
            id="access-panel"
            className="access-panel"
            role="tabpanel"
            aria-labelledby={isLoginMode ? "access-login-tab" : "access-cadastro-tab"}
          >
            {isLoginMode ? <LoginForm /> : <CadastroForm initialEmail="" />}
          </div>
        </section>
      </section>

      <section className="content-grid" aria-label="Contexto inicial do SGI">
        <article className="content-card">
          <p className="card-label">Como o SGI se apresenta</p>
          <h2>O sistema não é um login do IdUFF.</h2>
          <p>
            Esta tela pública existe para orientar o primeiro contato do aluno
            com o SGI. O sistema usa conta própria e não deve induzir o usuário
            a fornecer senha institucional ou acreditar que existe autenticação
            federada nesta etapa.
          </p>
        </article>

        <article className="content-card">
          <p className="card-label">O que o SGI apoia</p>
          <h2>Mais do que envio de certificado</h2>
          <ul className="scope-list">
            {systemScope.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </article>

        <article className="content-card accent-card">
          <p className="card-label">Diretriz desta etapa</p>
          <h2>Entrada pública com escolha explícita</h2>
          <p>
            Esta implementação separa login local e autocadastro público antes de
            qualquer coleta de e-mail. O cadastro permanece restrito a aluno com
            e-mail institucional, sem senha institucional e sem autenticação real via
            IdUFF.
          </p>
        </article>
      </section>
    </main>
  );
}
