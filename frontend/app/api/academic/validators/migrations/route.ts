import { NextRequest } from "next/server";

import { forwardValidatorRequest } from "../../_validatorProxy";

export function GET(request: NextRequest) {
  return forwardValidatorRequest(request, "/academic/validators/migrations", {
    includeSearch: true,
  });
}

