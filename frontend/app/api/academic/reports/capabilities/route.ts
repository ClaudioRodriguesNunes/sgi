import { NextRequest } from "next/server";
import { proxyAcademicReport } from "../../_reportProxy";

export async function GET(request: NextRequest) {
  return proxyAcademicReport(request, "/academic/reports/capabilities");
}
