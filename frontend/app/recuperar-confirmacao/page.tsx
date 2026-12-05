import { ConfirmationRecoveryForm } from "./ConfirmationRecoveryForm";

export default function ConfirmationRecoveryPage() {
  return <main className="auth-page">
    <section className="auth-card">
      <h1>Recuperar confirmação do e-mail</h1>
      <p>Solicite um novo link para confirmar seu endereço institucional.</p>
      <ConfirmationRecoveryForm />
    </section>
  </main>;
}
