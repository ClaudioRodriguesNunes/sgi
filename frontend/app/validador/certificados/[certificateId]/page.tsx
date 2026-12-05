import { AuthenticatedLanding } from "../../../_components/AuthenticatedLanding";
import { ValidatorCertificateAnalysis } from "../../ValidatorCertificateAnalysis";
import { readValidatorAnalysisReturnTo } from "../../validatorQueueNavigation";

type ValidatorCertificateAnalysisPageProps = {
  params: Promise<{
    certificateId: string;
  }>;
  searchParams?: Promise<{
    returnTo?: string | string[];
  }>;
};

export default async function ValidatorCertificateAnalysisPage({
  params,
  searchParams,
}: ValidatorCertificateAnalysisPageProps) {
  const { certificateId } = await params;
  const resolvedSearchParams = searchParams ? await searchParams : {};
  const landing = await AuthenticatedLanding({
    expectedProfile: "VALIDADOR",
    label: "SGI · Área do validador",
    title: "Abertura de certificado para análise.",
    description:
      "Consulta protegida de metadados e comprovante, sem registro de decisão docente nesta etapa.",
  });

  return (
    <>
      {landing}
      <main className="first-access-shell">
        <ValidatorCertificateAnalysis
          certificateId={certificateId}
          returnTo={readValidatorAnalysisReturnTo(resolvedSearchParams.returnTo)}
        />
      </main>
    </>
  );
}
