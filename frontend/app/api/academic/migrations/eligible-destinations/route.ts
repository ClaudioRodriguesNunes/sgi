import { NextRequest } from "next/server";

import { forwardStudentRequest } from "../../_studentProxy";

export async function GET(request: NextRequest) {
  return forwardStudentRequest(request, "/academic/migrations/eligible-destinations", { method: "GET" });
}
