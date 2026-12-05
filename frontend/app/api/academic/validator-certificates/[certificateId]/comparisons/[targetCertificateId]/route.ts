import { NextRequest } from "next/server";

import { proxyAcademicReport } from "../../../../_reportProxy";

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ certificateId: string; targetCertificateId: string }> },
) {
  const { certificateId, targetCertificateId } = await context.params;
  return proxyAcademicReport(
    request,
    `/academic/validator-certificates/${encodeURIComponent(certificateId)}/comparisons/${encodeURIComponent(targetCertificateId)}`,
  );
}
