import { NextRequest } from "next/server";
import { proxyAcademicReport } from "../../../_reportProxy";

type RouteContext = { params: Promise<{ certificateId: string }> };

export async function POST(request: NextRequest, context: RouteContext) {
  const { certificateId } = await context.params;
  const payload = await request.text();
  return proxyAcademicReport(
    request,
    `/academic/validator-certificates/${encodeURIComponent(certificateId)}/duplicate-decision`,
    { method: "POST", body: payload, headers: { "content-type": request.headers.get("content-type") ?? "application/json" } },
  );
}
