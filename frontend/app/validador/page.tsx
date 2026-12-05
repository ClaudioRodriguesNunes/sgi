import { AuthenticatedLanding } from "../_components/AuthenticatedLanding";
import { ValidatorQueue } from "./ValidatorQueue";
import { AcademicRuleVersionPanel } from "../_components/AcademicRuleVersionPanel";
import {
  readValidatorQueueFilters,
  type ValidatorQueueSearchParams,
} from "./validatorQueueNavigation";
import { AcademicOperationalReports } from "../_components/AcademicOperationalReports";
import { AcademicDashboard } from "../_components/AcademicDashboard";
import { AcademicCourseComparison } from "../_components/AcademicCourseComparison";
import { ValidatorGradeSuccessionPanel } from "./ValidatorGradeSuccessionPanel";
import { withSgiBasePath } from "../_components/sgiPath";

type ValidadorLandingPageProps = {
  searchParams?: Promise<ValidatorQueueSearchParams>;
};

export default async function ValidadorLandingPage({
  searchParams,
}: ValidadorLandingPageProps) {
  const resolvedSearchParams = searchParams ? await searchParams : {};
  const landing = await AuthenticatedLanding({
    expectedProfile: "VALIDADOR",
    label: "SGI · Área do validador",
    title: "Fila operacional do validador.",
    description:
      "Esta área exibe certificados submetidos dentro dos cursos atribuídos ao validador, com filtros operacionais e sem ações de análise docente.",
  });

  return (
    <>
      {landing}
      <main className="first-access-shell">
        <AcademicDashboard
          mode="VALIDATOR"
          courseSource="/sgi/api/academic/validators/me/courses"
        />
        <ValidatorQueue
          initialFilters={readValidatorQueueFilters(resolvedSearchParams)}
        />
        <section className="notice-card" aria-labelledby="academic-decisions-link-title">
          <p className="card-label">Novos agregados V1</p>
          <h2 id="academic-decisions-link-title">Decisões acadêmicas delegadas</h2>
          <p>Abra a superfície same-origin para decidir vínculos, migrações individuais e Submissões V25 no escopo autorizado.</p>
          <a className="secondary-action" href={withSgiBasePath("/validador/decisoes-academicas")}>Abrir decisões acadêmicas</a>
        </section>
        <AcademicRuleVersionPanel />
        <ValidatorGradeSuccessionPanel />
        <AcademicOperationalReports
          mode="operational"
          courseSource="/sgi/api/academic/validators/me/courses"
        />
        <AcademicCourseComparison />
      </main>
    </>
  );
}
