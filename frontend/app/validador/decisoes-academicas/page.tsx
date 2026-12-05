import { AuthenticatedLanding } from "../../_components/AuthenticatedLanding";
import { ValidatorAcademicDecisionWorkspace } from "../ValidatorAcademicDecisionWorkspace";

export default async function ValidatorAcademicDecisionsPage() {
  const landing = await AuthenticatedLanding({
    expectedProfile: "VALIDADOR",
    label: "SGI · Decisões acadêmicas",
    title: "Análise acadêmica delegada.",
    description: "Superfície same-origin para vínculo, migração individual e avaliação V25 de Submissões.",
  });

  return (
    <>
      {landing}
      <main className="first-access-shell">
        <ValidatorAcademicDecisionWorkspace />
      </main>
    </>
  );
}

