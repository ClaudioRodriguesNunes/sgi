import { NextRequest } from "next/server";
import { proxyAcademicReport } from "../../_reportProxy";

export async function POST(request: NextRequest) {
  return proxyAcademicReport(request, "/academic/reports/jobs", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: await request.text(),
  });
}
