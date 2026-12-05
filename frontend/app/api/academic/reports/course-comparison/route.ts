import { NextRequest } from "next/server";

import { proxyAcademicReport } from "../../_reportProxy";

export async function POST(request: NextRequest) {
  const body = await request.text();
  return proxyAcademicReport(request, "/academic/reports/course-comparison", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body,
  });
}
