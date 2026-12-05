import { NextRequest } from "next/server";
import { proxyAcademicReport } from "../../../../_reportProxy";

type RouteContext = { params: Promise<{ studentId: string }> };

export async function GET(request: NextRequest, context: RouteContext) {
  const { studentId } = await context.params;
  return proxyAcademicReport(request, `/academic/reports/students/${encodeURIComponent(studentId)}/hours`);
}
