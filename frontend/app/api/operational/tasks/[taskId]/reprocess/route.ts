import { NextRequest } from "next/server";
import { proxyOperationalTask } from "../../../_taskProxy";

type RouteContext = { params: Promise<{ taskId: string }> };

export async function POST(request: NextRequest, context: RouteContext) {
  const { taskId } = await context.params;
  return proxyOperationalTask(request, `/operational/tasks/${encodeURIComponent(taskId)}/reprocess`, "POST");
}
