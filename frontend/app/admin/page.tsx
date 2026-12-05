import { AuthenticatedLanding } from "../_components/AuthenticatedLanding";
import { AdminConsole } from "./AdminConsole";
import { AcademicCatalogAdmin } from "./AcademicCatalogAdmin";
import { AcademicOperationalReports } from "../_components/AcademicOperationalReports";
import { AcademicDashboard } from "../_components/AcademicDashboard";
import { AcademicCourseComparison } from "../_components/AcademicCourseComparison";

export default async function AdminLandingPage() {
  const landing = await AuthenticatedLanding({
    expectedProfile: "ADMINISTRADOR",
    label: "SGI · Área administrativa",
    title: "Gestão de perfis privilegiados.",
    description:
      "Provisione validadores e administradores e mantenha o escopo de cursos dos validadores no fluxo mínimo do V0.",
    sessionNote: "Acesso administrativo global confirmado pelo backend.",
  });

  return (
    <>
      {landing}
      <AcademicDashboard mode="ADMIN" courseSource="/sgi/api/academic/courses" />
      <AdminConsole />
      <AcademicCatalogAdmin />
      <AcademicOperationalReports
        mode="operational"
        courseSource="/sgi/api/academic/courses"
      />
      <AcademicCourseComparison />
    </>
  );
}
