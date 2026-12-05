import { NextRequest } from "next/server";
import { proxyAcademicReport } from "../../../_reportProxy";

type RouteContext = { params: Promise<{ certificateId: string }> };

export async function GET(request: NextRequest, context: RouteContext) {
  const { certificateId } = await context.params;
  return proxyAcademicReport(request, `/academic/validator-certificates/${encodeURIComponent(certificateId)}/student-context`);
}
