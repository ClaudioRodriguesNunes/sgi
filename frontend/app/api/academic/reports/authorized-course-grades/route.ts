import { NextRequest } from "next/server";

import { proxyAcademicReport } from "../../_reportProxy";

export function GET(request: NextRequest) {
  return proxyAcademicReport(request, "/academic/reports/authorized-course-grades");
}
