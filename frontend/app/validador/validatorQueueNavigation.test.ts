import { describe, expect, it } from "vitest";

import {
  buildValidatorCertificateAnalysisUrl,
  buildValidatorQueuePageUrl,
  EMPTY_VALIDATOR_QUEUE_FILTERS,
  readValidatorAnalysisReturnTo,
} from "./validatorQueueNavigation";

describe("validatorQueueNavigation", () => {
  it("emite rotas HTML e URLs de retorno sob /sgi", () => {
    expect(buildValidatorQueuePageUrl(EMPTY_VALIDATOR_QUEUE_FILTERS)).toBe(
      "/sgi/validador",
    );
    expect(
      buildValidatorQueuePageUrl({
        ...EMPTY_VALIDATOR_QUEUE_FILTERS,
        student: "Aluna Validadora",
        institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
      }),
    ).toBe(
      "/sgi/validador?student=Aluna+Validadora&institutional_status=SEM_ENCAMINHAMENTO_INSTITUCIONAL",
    );
  });

  it("preserva parâmetros dinâmicos sem duplicar o prefixo", () => {
    expect(
      buildValidatorCertificateAnalysisUrl("cert/1", EMPTY_VALIDATOR_QUEUE_FILTERS),
    ).toBe("/sgi/validador/certificados/cert%2F1");
    expect(
      readValidatorAnalysisReturnTo(
        "/sgi/validador?student=Aluna+Validadora#academic-queue",
      ),
    ).toBe("/sgi/validador?student=Aluna+Validadora#academic-queue");
  });
});
