import { AuthenticatedLanding } from "../_components/AuthenticatedLanding";
import { StudentBindingPanel } from "./StudentBindingPanel";
import { StudentSubmissionWorkspace } from "./StudentSubmissionWorkspace";
import { StudentNotifications } from "./StudentNotifications";
import { StudentDashboard } from "./StudentDashboard";
import { AcademicOperationalReports } from "../_components/AcademicOperationalReports";

export default async function AlunoLandingPage() {
  const landing = await AuthenticatedLanding({
    expectedProfile: "ALUNO",
    label: "SGI · Área do aluno",
    title: "Perfil acadêmico do aluno.",
    description:
      "Esta área permite informar o vínculo acadêmico, submeter certificados e consultar o histórico centralizado do aluno no escopo do V0.",
  });

  return (
    <>
      {landing}
      <main className="first-access-shell">
        <StudentBindingPanel />
        <StudentNotifications />
        <StudentDashboard />
        <AcademicOperationalReports mode="student" />
        <StudentSubmissionWorkspace />
      </main>
    </>
  );
}
