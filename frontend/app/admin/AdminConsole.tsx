"use client";

import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";

type PrivilegedProfile = "VALIDADOR" | "ADMINISTRADOR";

type PrivilegedAccount = {
  user_id: string;
  name: string;
  email: string;
  profile: PrivilegedProfile;
  status: string;
  active: boolean;
};

type Course = {
  course_id: string;
  name: string;
  code: string;
  active: boolean;
};

type AdministrativePrivilegeState = {
  user_id: string;
  name: string;
  profile: PrivilegedProfile;
  status: string;
  active: boolean;
  capabilities: string[];
  course_ids: string[];
  course_delegations: CourseDelegation[];
  version: number;
};

type CourseDelegation = {
  course_id: string;
  active: boolean;
  can_parameterize_rules: boolean;
};

const CAPABILITY_CATALOG = [
  {
    key: "SUBMIT_OWN_CERTIFICATES",
    label: "Enviar certificados próprios",
    description: "Permite criar, editar e submeter certificados do próprio aluno.",
  },
  {
    key: "VALIDATE_CERTIFICATES",
    label: "Validar certificados",
    description: "Permite analisar e registrar decisões sobre certificados dos cursos vinculados.",
  },
  {
    key: "MANAGE_INSTITUTIONAL_FOLLOWUP",
    label: "Acompanhar encaminhamento institucional",
    description: "Permite registrar e acompanhar o encaminhamento institucional autorizado.",
  },
  {
    key: "PARAMETERIZE_COURSE_RULES",
    label: "Configurar regras do curso",
    description: "Permite editar rascunhos de regras no escopo do curso concedido.",
  },
  {
    key: "PUBLISH_COURSE_RULES",
    label: "Publicar regras do curso",
    description: "Permite participar do fluxo autorizado de publicação de regras.",
  },
  {
    key: "MANAGE_COURSES_AND_GRADES",
    label: "Gerenciar cursos e grades",
    description: "Permite administrar cursos, grades e configurações acadêmicas autorizadas.",
  },
  {
    key: "VIEW_OPERATIONAL_REPORTS",
    label: "Visualizar relatórios operacionais",
    description: "Permite consultar relatórios operacionais no escopo autorizado.",
  },
  {
    key: "EXPORT_DATA",
    label: "Exportar dados",
    description: "Permite gerar e baixar exportações autorizadas.",
  },
  {
    key: "VIEW_DASHBOARDS",
    label: "Visualizar painéis",
    description: "Permite consultar painéis próprios ou do escopo autorizado.",
  },
  {
    key: "MANAGE_USERS_AND_DELEGATIONS",
    label: "Gerenciar usuários e delegações",
    description: "Permite conceder ou revogar perfis, capabilities e delegações autorizadas.",
  },
  {
    key: "VIEW_AUDIT",
    label: "Consultar auditoria",
    description: "Permite consultar eventos de auditoria dentro do escopo permitido.",
  },
  {
    key: "REPROCESS_TASKS",
    label: "Reprocessar tarefas",
    description: "Permite reprocessar tarefas técnicas autorizadas.",
  },
  {
    key: "MANAGE_RETENTION",
    label: "Gerenciar retenção",
    description: "Permite administrar descarte autorizado conforme a política.",
  },
  {
    key: "AUTHORIZE_RETROACTIVE_RECALCULATION",
    label: "Autorizar recálculo retroativo",
    description: "Permite autorizar recálculos excepcionais conforme a competência acadêmica.",
  },
] as const;

const PROFILE_CAPABILITY_ALLOWLIST: Record<PrivilegedProfile, readonly string[]> = {
  VALIDADOR: [
    "VALIDATE_CERTIFICATES",
    "MANAGE_INSTITUTIONAL_FOLLOWUP",
    "PARAMETERIZE_COURSE_RULES",
    "PUBLISH_COURSE_RULES",
    "MANAGE_COURSES_AND_GRADES",
    "VIEW_DASHBOARDS",
    "VIEW_OPERATIONAL_REPORTS",
    "EXPORT_DATA",
    "VIEW_AUDIT",
    "REPROCESS_TASKS",
  ],
  ADMINISTRADOR: [
    "MANAGE_USERS_AND_DELEGATIONS",
    "MANAGE_COURSES_AND_GRADES",
    "PARAMETERIZE_COURSE_RULES",
    "PUBLISH_COURSE_RULES",
    "VIEW_DASHBOARDS",
    "VIEW_OPERATIONAL_REPORTS",
    "EXPORT_DATA",
    "VIEW_AUDIT",
    "REPROCESS_TASKS",
    "MANAGE_RETENTION",
  ],
};

type Feedback = {
  kind: "success" | "warning" | "error";
  message: string;
} | null;

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isPrivilegedAccount(value: unknown): value is PrivilegedAccount {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const account = value as Partial<PrivilegedAccount>;
  return (
    isNonEmptyString(account.user_id) &&
    isNonEmptyString(account.name) &&
    isNonEmptyString(account.email) &&
    (account.profile === "VALIDADOR" || account.profile === "ADMINISTRADOR") &&
    isNonEmptyString(account.status) &&
    typeof account.active === "boolean"
  );
}

function isCourse(value: unknown): value is Course {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const course = value as Partial<Course>;
  return (
    isNonEmptyString(course.course_id) &&
    isNonEmptyString(course.name) &&
    isNonEmptyString(course.code) &&
    typeof course.active === "boolean"
  );
}

function isPrivilegeState(value: unknown): value is AdministrativePrivilegeState {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const state = value as Partial<AdministrativePrivilegeState>;
  return (
    isNonEmptyString(state.user_id) &&
    isNonEmptyString(state.name) &&
    (state.profile === "VALIDADOR" || state.profile === "ADMINISTRADOR") &&
    isNonEmptyString(state.status) &&
    typeof state.active === "boolean" &&
    Array.isArray(state.capabilities) &&
    state.capabilities.every(isNonEmptyString) &&
    Array.isArray(state.course_ids) &&
    state.course_ids.every(isNonEmptyString) &&
    Array.isArray(state.course_delegations) &&
    state.course_delegations.every((delegation) =>
      typeof delegation === "object" &&
      delegation !== null &&
      isNonEmptyString((delegation as CourseDelegation).course_id) &&
      typeof (delegation as CourseDelegation).active === "boolean" &&
      typeof (delegation as CourseDelegation).can_parameterize_rules === "boolean",
    ) &&
    typeof state.version === "number" &&
    Number.isInteger(state.version) &&
    state.version >= 1
  );
}

function readErrorMessage(payload: unknown, fallback: string): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "object" &&
    payload.detail !== null &&
    "message" in payload.detail &&
    typeof payload.detail.message === "string"
  ) {
    return payload.detail.message;
  }
  return fallback;
}

class AdministrativeRequestError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function requestJson(url: string, init?: RequestInit): Promise<unknown> {
  const response = await fetch(url, { ...init, cache: "no-store" });
  const payload: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    throw new AdministrativeRequestError(
      readErrorMessage(payload, "Não foi possível concluir a operação administrativa."),
      response.status,
    );
  }
  return payload;
}

async function fetchPrivilegedAccounts(): Promise<PrivilegedAccount[]> {
  const payload = await requestJson("/sgi/api/accounts/admin/privileged-identities");
  if (!Array.isArray(payload) || !payload.every(isPrivilegedAccount)) {
    throw new Error("Resposta inesperada ao listar as contas privilegiadas.");
  }
  return payload;
}

async function fetchActiveCourses(): Promise<Course[]> {
  const payload = await requestJson("/sgi/api/academic/admin/courses");
  if (!Array.isArray(payload) || !payload.every(isCourse)) {
    throw new Error("Resposta inesperada ao listar os cursos ativos.");
  }
  return payload.filter((course) => course.active);
}

async function fetchPrivilegeState(
  targetUserId: string,
): Promise<AdministrativePrivilegeState> {
  const payload = await requestJson(
    `/sgi/api/accounts/admin/users/${encodeURIComponent(targetUserId)}/privileges`,
  );
  if (!isPrivilegeState(payload)) {
    throw new Error("Resposta inesperada ao consultar os privilégios do usuário.");
  }
  return payload;
}

async function changePrivilege(
  state: AdministrativePrivilegeState,
  command: Record<string, unknown>,
): Promise<AdministrativePrivilegeState> {
  const payload = await requestJson(
    `/sgi/api/accounts/admin/users/${encodeURIComponent(state.user_id)}/privileges`,
    {
      method: "PATCH",
      headers: {
        "content-type": "application/json",
        "if-match": `"${state.version}"`,
      },
      body: JSON.stringify(command),
    },
  );
  if (!isPrivilegeState(payload)) {
    throw new Error("Resposta inesperada após alterar o privilégio.");
  }
  return payload;
}

function toggleIdentifier(values: string[], identifier: string): string[] {
  return values.includes(identifier)
    ? values.filter((value) => value !== identifier)
    : [...values, identifier];
}

function buildCoursePrivilegeCommand(
  courseId: string,
  operation: "GRANT" | "REVOKE",
  canParameterizeRules = false,
): Record<string, unknown> {
  return {
    operation,
    kind: "COURSE",
    value: courseId,
    ...(operation === "GRANT"
      ? { can_parameterize_rules: canParameterizeRules }
      : {}),
  };
}

function feedbackRole(feedback: Feedback): "alert" | "status" | undefined {
  if (!feedback) {
    return undefined;
  }
  return feedback.kind === "success" ? "status" : "alert";
}

export function AdminConsole() {
  const [accounts, setAccounts] = useState<PrivilegedAccount[]>([]);
  const [courses, setCourses] = useState<Course[]>([]);
  const [isDirectoryLoading, setIsDirectoryLoading] = useState(true);
  const [directoryFeedback, setDirectoryFeedback] = useState<Feedback>(null);

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [profile, setProfile] = useState<PrivilegedProfile>("VALIDADOR");
  const [provisionCourseIds, setProvisionCourseIds] = useState<string[]>([]);
  const [isProvisioning, setIsProvisioning] = useState(false);
  const [provisionFeedback, setProvisionFeedback] = useState<Feedback>(null);

  const [selectedValidatorId, setSelectedValidatorId] = useState("");
  const [assignedCourseIds, setAssignedCourseIds] = useState<string[]>([]);
  const [draftCourseIds, setDraftCourseIds] = useState<string[]>([]);
  const [assignedParameterizedCourseIds, setAssignedParameterizedCourseIds] =
    useState<string[]>([]);
  const [draftParameterizedCourseIds, setDraftParameterizedCourseIds] =
    useState<string[]>([]);
  const [scopeState, setScopeState] = useState<AdministrativePrivilegeState | null>(null);
  const [hasScopeConflict, setHasScopeConflict] = useState(false);
  const [isScopeLoading, setIsScopeLoading] = useState(false);
  const [isScopeSaving, setIsScopeSaving] = useState(false);
  const [scopeFeedback, setScopeFeedback] = useState<Feedback>(null);
  const validatorSelectRef = useRef<HTMLSelectElement>(null);

  const [selectedPrivilegeUserId, setSelectedPrivilegeUserId] = useState("");
  const [privilegeState, setPrivilegeState] = useState<AdministrativePrivilegeState | null>(null);
  const [draftCapabilities, setDraftCapabilities] = useState<string[]>([]);
  const [draftProfile, setDraftProfile] = useState<PrivilegedProfile>("VALIDADOR");
  const [isPrivilegeLoading, setIsPrivilegeLoading] = useState(false);
  const [isPrivilegeSaving, setIsPrivilegeSaving] = useState(false);
  const [hasPrivilegeConflict, setHasPrivilegeConflict] = useState(false);
  const [privilegeFeedback, setPrivilegeFeedback] = useState<Feedback>(null);

  const validators = useMemo(
    () => accounts.filter((account) => account.profile === "VALIDADOR"),
    [accounts],
  );

  const compatibleCapabilityKeys = useMemo(
    () => new Set(PROFILE_CAPABILITY_ALLOWLIST[draftProfile]),
    [draftProfile],
  );

  useEffect(() => {
    let isMounted = true;
    async function loadDirectory() {
      setIsDirectoryLoading(true);
      setDirectoryFeedback(null);
      try {
        const [loadedAccounts, loadedCourses] = await Promise.all([
          fetchPrivilegedAccounts(),
          fetchActiveCourses(),
        ]);
        if (isMounted) {
          setAccounts(loadedAccounts);
          setCourses(loadedCourses);
        }
      } catch (error) {
        if (isMounted) {
          setDirectoryFeedback({
            kind: "error",
            message:
              error instanceof Error
                ? error.message
                : "Não foi possível carregar a área administrativa.",
          });
        }
      } finally {
        if (isMounted) {
          setIsDirectoryLoading(false);
        }
      }
    }
    loadDirectory();
    return () => {
      isMounted = false;
    };
  }, []);

  useEffect(() => {
    let isMounted = true;
    const refreshActiveCourses = async () => {
      try {
        const loadedCourses = await fetchActiveCourses();
        if (isMounted) setCourses(loadedCourses);
      } catch (error) {
        if (isMounted) {
          setDirectoryFeedback({
            kind: "error",
            message: error instanceof Error ? error.message : "Não foi possível recarregar os cursos ativos.",
          });
        }
      }
    };
    window.addEventListener("sgi:academic-catalog-changed", refreshActiveCourses);
    return () => {
      isMounted = false;
      window.removeEventListener("sgi:academic-catalog-changed", refreshActiveCourses);
    };
  }, []);

  useEffect(() => {
    let isMounted = true;
    if (!selectedValidatorId) {
      setAssignedCourseIds([]);
      setDraftCourseIds([]);
      setAssignedParameterizedCourseIds([]);
      setDraftParameterizedCourseIds([]);
      setScopeFeedback(null);
      setScopeState(null);
      setHasScopeConflict(false);
      return () => {
        isMounted = false;
      };
    }

    async function loadScope() {
      setIsScopeLoading(true);
      setScopeFeedback(null);
      try {
        const state = await fetchPrivilegeState(selectedValidatorId);
        const identifiers = state.course_delegations
          .filter((delegation) => delegation.active)
          .map((delegation) => delegation.course_id);
        const parameterizedIdentifiers = state.course_delegations
          .filter(
            (delegation) =>
              delegation.active && delegation.can_parameterize_rules,
          )
          .map((delegation) => delegation.course_id);
        if (isMounted) {
          setScopeState(state);
          setAssignedCourseIds(identifiers);
          setDraftCourseIds(identifiers);
          setAssignedParameterizedCourseIds(parameterizedIdentifiers);
          setDraftParameterizedCourseIds(parameterizedIdentifiers);
          setHasScopeConflict(false);
        }
      } catch (error) {
        if (isMounted) {
          setAssignedCourseIds([]);
          setDraftCourseIds([]);
          setScopeFeedback({
            kind: "error",
            message:
              error instanceof Error
                ? error.message
                : "Não foi possível consultar o escopo do validador.",
          });
        }
      } finally {
        if (isMounted) {
          setIsScopeLoading(false);
        }
      }
    }
    loadScope();
    return () => {
      isMounted = false;
    };
  }, [selectedValidatorId]);

  useEffect(() => {
    let isMounted = true;
    if (!selectedPrivilegeUserId) {
      setPrivilegeState(null);
      setDraftCapabilities([]);
      setPrivilegeFeedback(null);
      setHasPrivilegeConflict(false);
      return () => {
        isMounted = false;
      };
    }
    async function loadPrivileges() {
      setIsPrivilegeLoading(true);
      setPrivilegeFeedback(null);
      try {
        const state = await fetchPrivilegeState(selectedPrivilegeUserId);
        if (isMounted) {
          setPrivilegeState(state);
          setDraftCapabilities(state.capabilities);
          setDraftProfile(state.profile);
          setHasPrivilegeConflict(false);
        }
      } catch (error) {
        if (isMounted) {
          setPrivilegeFeedback({
            kind: "error",
            message:
              error instanceof Error
                ? error.message
                : "Não foi possível consultar os privilégios.",
          });
        }
      } finally {
        if (isMounted) {
          setIsPrivilegeLoading(false);
        }
      }
    }
    loadPrivileges();
    return () => {
      isMounted = false;
    };
  }, [selectedPrivilegeUserId]);

  async function assignCourses(
    validatorUserId: string,
    courseIds: string[],
  ): Promise<string[]> {
    const failures: string[] = [];
    let state: AdministrativePrivilegeState;
    try {
      state = await fetchPrivilegeState(validatorUserId);
    } catch (error) {
      return [error instanceof Error ? error.message : "Falha ao consultar a nova conta."];
    }
    for (const courseId of courseIds) {
      try {
        state = await changePrivilege(
          state,
          buildCoursePrivilegeCommand(courseId, "GRANT"),
        );
      } catch (error) {
        failures.push(
          error instanceof Error ? error.message : `Falha ao atribuir ${courseId}.`,
        );
      }
    }
    return failures;
  }

  async function provisionAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setIsProvisioning(true);
    setProvisionFeedback(null);
    try {
      const payload = await requestJson("/sgi/api/accounts/admin/local-identity", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          name,
          email,
          plain_password: password,
          profile,
        }),
      });
      if (!isPrivilegedAccount(payload)) {
        throw new Error("Resposta inesperada após provisionar a conta.");
      }

      const createdAccount = payload;
      setAccounts((currentAccounts) => [
        ...currentAccounts.filter(
          (account) => account.user_id !== createdAccount.user_id,
        ),
        createdAccount,
      ]);
      setName("");
      setEmail("");
      setPassword("");

      if (createdAccount.profile === "VALIDADOR") {
        const failures = await assignCourses(
          createdAccount.user_id,
          provisionCourseIds,
        );
        setSelectedValidatorId(createdAccount.user_id);
        setProvisionCourseIds([]);
        if (failures.length > 0) {
          setProvisionFeedback({
            kind: "warning",
            message:
              `A conta ${createdAccount.email} foi criada e já pode autenticar, ` +
              "mas pelo menos um vínculo de curso falhou. Retome a associação no bloco de gestão abaixo.",
          });
        } else if (provisionCourseIds.length > 0) {
          setProvisionFeedback({
            kind: "success",
            message: `Conta de validador criada e ${provisionCourseIds.length} curso(s) atribuído(s).`,
          });
        } else {
          setProvisionFeedback({
            kind: "success",
            message:
              "Conta de validador criada. Atribua pelo menos um curso no bloco de gestão para liberar seu escopo.",
          });
        }
        window.setTimeout(() => validatorSelectRef.current?.focus(), 0);
      } else {
        setProvisionFeedback({
          kind: "success",
          message: "Conta de administrador criada e apta ao login normal.",
        });
      }
    } catch (error) {
      setProvisionFeedback({
        kind: "error",
        message:
          error instanceof Error
            ? error.message
            : "Não foi possível provisionar a conta.",
      });
    } finally {
      setIsProvisioning(false);
    }
  }

  async function saveValidatorScope() {
    if (!selectedValidatorId || !scopeState) {
      return;
    }
    const additions = draftCourseIds.filter(
      (courseId) => !assignedCourseIds.includes(courseId),
    );
    const removals = assignedCourseIds.filter(
      (courseId) => !draftCourseIds.includes(courseId),
    );
    const parameterizationChanges = draftCourseIds.filter(
      (courseId) =>
        assignedCourseIds.includes(courseId) &&
        assignedParameterizedCourseIds.includes(courseId) !==
          draftParameterizedCourseIds.includes(courseId),
    );
    if (
      additions.length === 0 &&
      removals.length === 0 &&
      parameterizationChanges.length === 0
    ) {
      setScopeFeedback({
        kind: "success",
        message: "Nenhuma alteração de curso está pendente.",
      });
      return;
    }
    if (
      removals.length > 0 &&
      !window.confirm(
        "Confirma a desativação dos vínculos de curso desmarcados? A conta e o histórico serão preservados.",
      )
    ) {
      return;
    }

    setIsScopeSaving(true);
    setScopeFeedback(null);
    const operations = [
      ...additions.map((courseId) => ({
        courseId,
        method: "PUT" as const,
        canParameterizeRules: draftParameterizedCourseIds.includes(courseId),
      })),
      ...parameterizationChanges.map((courseId) => ({
        courseId,
        method: "PUT" as const,
        canParameterizeRules: draftParameterizedCourseIds.includes(courseId),
      })),
      ...removals.map((courseId) => ({ courseId, method: "DELETE" as const })),
    ];
    let currentState = scopeState;
    let failureCount = 0;
    let conflict = false;
    for (const operation of operations) {
      try {
        currentState = await changePrivilege(
          currentState,
          buildCoursePrivilegeCommand(
            operation.courseId,
            operation.method === "PUT" ? "GRANT" : "REVOKE",
            operation.method === "PUT" ? operation.canParameterizeRules : false,
          ),
        );
      } catch (error) {
        failureCount += 1;
        if (error instanceof AdministrativeRequestError && error.status === 412) {
          conflict = true;
          break;
        }
      }
    }

    try {
      if (conflict) {
        setHasScopeConflict(true);
        setScopeFeedback({
          kind: "warning",
          message:
            "O estado mudou em outra operação. Suas seleções foram preservadas; recarregue para comparar antes de reenviar.",
        });
        return;
      }
      const persistedState = await fetchPrivilegeState(selectedValidatorId);
      const persistedDelegations = persistedState.course_delegations;
      const persistedIds = persistedDelegations
        .filter((delegation) => delegation.active)
        .map((delegation) => delegation.course_id);
      const persistedParameterizedIds = persistedDelegations
        .filter(
          (delegation) =>
            delegation.active && delegation.can_parameterize_rules,
        )
        .map((delegation) => delegation.course_id);
      setScopeState(persistedState);
      setAssignedCourseIds(persistedIds);
      setDraftCourseIds(persistedIds);
      setAssignedParameterizedCourseIds(persistedParameterizedIds);
      setDraftParameterizedCourseIds(persistedParameterizedIds);
      setHasScopeConflict(false);
      setScopeFeedback(
        failureCount > 0
          ? {
              kind: "warning",
              message:
                "Algumas alterações foram aplicadas e outras falharam. O estado persistido foi recarregado; revise e tente novamente.",
            }
          : {
              kind: "success",
              message: "Escopo de cursos atualizado e persistido.",
            },
      );
    } catch (error) {
      setScopeFeedback({
        kind: "error",
        message:
          "As alterações foram enviadas, mas não foi possível reler o estado persistido. Recarregue a página antes de continuar.",
      });
    } finally {
      setIsScopeSaving(false);
    }
  }

  async function reloadValidatorScope() {
    if (!selectedValidatorId) return;
    setIsScopeLoading(true);
    try {
      const state = await fetchPrivilegeState(selectedValidatorId);
      setScopeState(state);
      const activeIds = state.course_delegations
        .filter((delegation) => delegation.active)
        .map((delegation) => delegation.course_id);
      const parameterizedIds = state.course_delegations
        .filter(
          (delegation) =>
            delegation.active && delegation.can_parameterize_rules,
        )
        .map((delegation) => delegation.course_id);
      setAssignedCourseIds(activeIds);
      setDraftCourseIds(activeIds);
      setAssignedParameterizedCourseIds(parameterizedIds);
      setDraftParameterizedCourseIds(parameterizedIds);
      setHasScopeConflict(false);
      setScopeFeedback({ kind: "success", message: "Estado autoritativo recarregado." });
    } catch (error) {
      setScopeFeedback({
        kind: "error",
        message: error instanceof Error ? error.message : "Falha ao recarregar o estado.",
      });
    } finally {
      setIsScopeLoading(false);
    }
  }

  async function savePrivileges() {
    if (!privilegeState) return;
    if (
      draftProfile !== privilegeState.profile &&
      !window.confirm(
        "Confirma a alteração do perfil primário? Grants e delegações atuais serão revogados para evitar permissão residual.",
      )
    ) {
      return;
    }
    setIsPrivilegeSaving(true);
    setPrivilegeFeedback(null);
    let currentState = privilegeState;
    try {
      const profileChanged = draftProfile !== currentState.profile;
      if (profileChanged) {
        currentState = await changePrivilege(currentState, {
          operation: "GRANT",
          kind: "PROFILE",
          value: draftProfile,
        });
        setPrivilegeState(currentState);
        setDraftProfile(currentState.profile);
        setDraftCapabilities(currentState.capabilities);
        setHasPrivilegeConflict(false);
        setPrivilegeFeedback({
          kind: "success",
          message:
            "Perfil alterado. Capacidades e cursos dependentes foram revogados; revise o novo estado antes de conceder outro privilégio.",
        });
        const accountsReloaded = await fetchPrivilegedAccounts();
        setAccounts(accountsReloaded);
        return;
      }
      const additions = draftCapabilities.filter(
        (capability) => !currentState.capabilities.includes(capability),
      );
      const removals = currentState.capabilities.filter(
        (capability) => !draftCapabilities.includes(capability),
      );
      const failedCapabilities: string[] = [];
      for (const capability of [...additions, ...removals]) {
        try {
          currentState = await changePrivilege(currentState, {
            operation: additions.includes(capability) ? "GRANT" : "REVOKE",
            kind: "CAPABILITY",
            value: capability,
          });
        } catch (error) {
          if (error instanceof AdministrativeRequestError && error.status === 412) {
            throw error;
          }
          failedCapabilities.push(capability);
        }
      }
      const persistedState = await fetchPrivilegeState(currentState.user_id);
      setPrivilegeState(persistedState);
      setDraftProfile(persistedState.profile);
      setDraftCapabilities(persistedState.capabilities);
      setHasPrivilegeConflict(false);
      setPrivilegeFeedback({
        kind: failedCapabilities.length > 0 ? "warning" : "success",
        message:
          failedCapabilities.length > 0
            ? `O estado autoritativo foi recarregado. Falharam: ${failedCapabilities.join(", ")}.`
            : "Privilégios atualizados e estado autoritativo recarregado.",
      });
      const accountsReloaded = await fetchPrivilegedAccounts();
      setAccounts(accountsReloaded);
    } catch (error) {
      const isConflict =
        error instanceof AdministrativeRequestError && error.status === 412;
      setHasPrivilegeConflict(isConflict);
      setPrivilegeFeedback({
        kind: isConflict ? "warning" : "error",
        message: isConflict
          ? "O estado mudou em outra operação. Suas seleções foram preservadas; recarregue para comparar."
          : error instanceof Error
            ? error.message
            : "Não foi possível alterar os privilégios.",
      });
    } finally {
      setIsPrivilegeSaving(false);
    }
  }

  async function reloadPrivileges() {
    if (!selectedPrivilegeUserId) return;
    setIsPrivilegeLoading(true);
    try {
      const state = await fetchPrivilegeState(selectedPrivilegeUserId);
      setPrivilegeState(state);
      setDraftProfile(state.profile);
      setDraftCapabilities(state.capabilities);
      setHasPrivilegeConflict(false);
      setPrivilegeFeedback({ kind: "success", message: "Estado autoritativo recarregado." });
    } catch (error) {
      setPrivilegeFeedback({
        kind: "error",
        message: error instanceof Error ? error.message : "Falha ao recarregar privilégios.",
      });
    } finally {
      setIsPrivilegeLoading(false);
    }
  }

  return (
    <main className="first-access-shell admin-console" aria-labelledby="admin-console-title">
      <header className="admin-console-heading">
        <p className="eyebrow">Gestão mínima do V0</p>
        <h2 id="admin-console-title">Perfis privilegiados e escopo de cursos</h2>
        <p className="field-hint">
          Provisione contas locais e delimite os cursos dos validadores. Senhas não
          são exibidas nem armazenadas nesta tela.
        </p>
      </header>

      {isDirectoryLoading ? (
        <p className="form-feedback success" role="status">
          Carregando contas e cursos ativos...
        </p>
      ) : null}
      {directoryFeedback ? (
        <p className={`form-feedback ${directoryFeedback.kind}`} role="alert">
          {directoryFeedback.message}
        </p>
      ) : null}

      <div className="admin-console-grid">
        <section className="registration-form" aria-labelledby="provision-title">
          <div>
            <p className="card-label">Provisionamento</p>
            <h3 id="provision-title">Criar conta privilegiada</h3>
            <p className="field-hint">
              A conta será criada ativa, com autenticação local por e-mail e senha.
            </p>
          </div>

          <form className="admin-form-stack" onSubmit={provisionAccount}>
            <label className="form-field">
              <span className="field-label">Nome completo</span>
              <input
                name="name"
                value={name}
                onChange={(event) => setName(event.target.value)}
                autoComplete="name"
                required
              />
            </label>
            <label className="form-field">
              <span className="field-label">E-mail</span>
              <input
                name="email"
                type="email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                autoComplete="email"
                required
              />
            </label>
            <div className="form-field">
              <label className="field-label" htmlFor="admin-plain-password">
                Senha inicial
              </label>
              <input
                id="admin-plain-password"
                name="plain_password"
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                autoComplete="new-password"
                minLength={8}
                maxLength={128}
                aria-describedby="admin-password-hint"
                required
              />
              <span id="admin-password-hint" className="field-hint">
                Use de 8 a 128 caracteres. A senha será protegida pelo hash vigente.
              </span>
            </div>
            <label className="form-field">
              <span className="field-label">Perfil</span>
              <select
                name="profile"
                value={profile}
                onChange={(event) => {
                  setProfile(event.target.value as PrivilegedProfile);
                  setProvisionCourseIds([]);
                }}
              >
                <option value="VALIDADOR">Validador</option>
                <option value="ADMINISTRADOR">Administrador</option>
              </select>
            </label>

            {profile === "VALIDADOR" ? (
              <fieldset className="admin-course-fieldset">
                <legend>Cursos iniciais do validador</legend>
                <p className="field-hint">
                  É possível continuar sem curso e retomar a associação depois.
                </p>
                {courses.length === 0 ? (
                  <p className="field-hint">Nenhum curso ativo disponível.</p>
                ) : (
                  <div className="admin-course-options">
                    {courses.map((course) => (
                      <label key={course.course_id} className="admin-course-option">
                        <input
                          type="checkbox"
                          checked={provisionCourseIds.includes(course.course_id)}
                          onChange={() =>
                            setProvisionCourseIds((current) =>
                              toggleIdentifier(current, course.course_id),
                            )
                          }
                        />
                        <span>
                          <strong>{course.code}</strong> · {course.name}
                        </span>
                      </label>
                    ))}
                  </div>
                )}
              </fieldset>
            ) : null}

            <button type="submit" disabled={isProvisioning || isDirectoryLoading}>
              {isProvisioning ? "Provisionando..." : "Criar conta"}
            </button>
          </form>

          {provisionFeedback ? (
            <p
              className={`form-feedback ${provisionFeedback.kind}`}
              role={feedbackRole(provisionFeedback)}
            >
              {provisionFeedback.message}
            </p>
          ) : null}
        </section>

        <section className="registration-form" aria-labelledby="scope-title">
          <div>
            <p className="card-label">Escopo do validador</p>
            <h3 id="scope-title">Gerenciar cursos atribuídos</h3>
            <p className="field-hint">
              Validador sem curso ativo permanece sem escopo por padrão.
            </p>
          </div>

          <label className="form-field">
            <span className="field-label">Validador existente</span>
            <select
              ref={validatorSelectRef}
              value={selectedValidatorId}
              onChange={(event) => setSelectedValidatorId(event.target.value)}
              disabled={isDirectoryLoading || validators.length === 0}
            >
              <option value="">Selecione um validador</option>
              {validators.map((validator) => (
                <option
                  key={validator.user_id}
                  value={validator.user_id}
                  disabled={!validator.active}
                >
                  {validator.name} · {validator.email}
                  {validator.active ? "" : " · inativo"}
                </option>
              ))}
            </select>
          </label>

          {validators.length === 0 && !isDirectoryLoading ? (
            <p className="form-feedback success" role="status">
              Nenhum validador disponível. Crie uma conta de validador no bloco de
              provisionamento.
            </p>
          ) : null}

          {selectedValidatorId ? (
            <fieldset className="admin-course-fieldset" disabled={isScopeLoading || isScopeSaving}>
              <legend>Cursos ativos disponíveis</legend>
              {isScopeLoading ? (
                <p className="field-hint" role="status">
                  Consultando vínculos persistidos...
                </p>
          ) : (
            <div className="admin-course-options">
              {courses.map((course) => (
                    <div key={course.course_id} className="admin-course-option">
                      <label>
                      <input
                        type="checkbox"
                        aria-label={`${course.code} · ${draftCourseIds.includes(course.course_id) ? "vinculado" : "disponível"}`}
                        checked={draftCourseIds.includes(course.course_id)}
                        onChange={() => {
                          setDraftCourseIds((current) =>
                            toggleIdentifier(current, course.course_id),
                          );
                          setDraftParameterizedCourseIds((current) =>
                            current.filter((id) => id !== course.course_id),
                          );
                        }}
                      />
                      <span>
                        <strong>{course.code}</strong> · {course.name}
                        {assignedCourseIds.includes(course.course_id)
                          ? " · vinculado"
                          : " · disponível"}
                      </span>
                      </label>
                      <label>
                        <input
                          type="checkbox"
                          aria-label={`${course.code} · parametrizar regras pedagógicas`}
                          checked={draftParameterizedCourseIds.includes(course.course_id)}
                          disabled={!draftCourseIds.includes(course.course_id)}
                          onChange={() =>
                            setDraftParameterizedCourseIds((current) =>
                              toggleIdentifier(current, course.course_id),
                            )
                          }
                        />
                        <span>Parametrizar regras pedagógicas</span>
                      </label>
                    </div>
                  ))}
                </div>
              )}
            </fieldset>
          ) : null}

          <button
            type="button"
            onClick={saveValidatorScope}
            disabled={!selectedValidatorId || isScopeLoading || isScopeSaving}
          >
            {isScopeSaving ? "Salvando vínculos..." : "Salvar cursos selecionados"}
          </button>
          {hasScopeConflict ? (
            <button type="button" onClick={reloadValidatorScope} disabled={isScopeLoading}>
              Recarregar estado para comparar
            </button>
          ) : null}

          {scopeFeedback ? (
            <p
              className={`form-feedback ${scopeFeedback.kind}`}
              role={feedbackRole(scopeFeedback)}
            >
              {scopeFeedback.message}
            </p>
          ) : null}
        </section>
      </div>

      <section className="registration-form" aria-labelledby="privileges-title">
        <div>
          <p className="card-label">Privilégios explícitos</p>
          <h3 id="privileges-title">Gerenciar perfil e capacidades</h3>
          <p className="field-hint">
            Cada alteração é um comando atômico e versionado. O backend permanece a
            autoridade mesmo quando um controle não estiver visível.
          </p>
        </div>

        <label className="form-field">
          <span className="field-label">Usuário-alvo</span>
          <select
            value={selectedPrivilegeUserId}
            onChange={(event) => setSelectedPrivilegeUserId(event.target.value)}
            disabled={isDirectoryLoading || accounts.length === 0}
          >
            <option value="">Selecione um usuário</option>
            {accounts.map((account) => (
              <option key={account.user_id} value={account.user_id} disabled={!account.active}>
                {account.name} · {account.profile === "VALIDADOR" ? "Validador" : "Administrador"}
              </option>
            ))}
          </select>
        </label>

        {isPrivilegeLoading ? (
          <p className="field-hint" role="status">Carregando estado administrativo...</p>
        ) : null}

        {privilegeState ? (
          <div className="admin-form-stack">
            <label className="form-field">
              <span className="field-label">Perfil primário</span>
              <select
                value={draftProfile}
                onChange={(event) => setDraftProfile(event.target.value as PrivilegedProfile)}
                disabled={isPrivilegeSaving}
              >
                <option value="VALIDADOR">Validador</option>
                <option value="ADMINISTRADOR">Administrador</option>
              </select>
            </label>

            <fieldset className="admin-course-fieldset" disabled={isPrivilegeSaving}>
              <legend>Capacidades ativas</legend>
              <p className="field-hint">
                Versão atual: {privilegeState.version}. O perfil aplica os defaults
                canônicos; as demais capacidades dependem de concessão administrativa explícita.
              </p>
              <div className="admin-course-options">
                {CAPABILITY_CATALOG.map(({ key, label, description }) => (
                  <label key={key} className="admin-course-option">
                    <input
                      type="checkbox"
                      checked={draftCapabilities.includes(key)}
                      disabled={!compatibleCapabilityKeys.has(key)}
                      onChange={() =>
                        setDraftCapabilities((current) =>
                          toggleIdentifier(current, key),
                        )
                      }
                    />
                    <span>
                      <strong>{label}</strong>
                      <small>{description}</small>
                      <code>{key}</code>
                      {!compatibleCapabilityKeys.has(key) ? (
                        <small>Incompatível com o perfil selecionado.</small>
                      ) : null}
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>

            <button type="button" onClick={savePrivileges} disabled={isPrivilegeSaving}>
              {isPrivilegeSaving ? "Salvando privilégios..." : "Salvar perfil e capacidades"}
            </button>
            {hasPrivilegeConflict ? (
              <button type="button" onClick={reloadPrivileges} disabled={isPrivilegeLoading}>
                Recarregar estado para comparar
              </button>
            ) : null}
          </div>
        ) : null}

        {privilegeFeedback ? (
          <p
            className={`form-feedback ${privilegeFeedback.kind}`}
            role={feedbackRole(privilegeFeedback)}
          >
            {privilegeFeedback.message}
          </p>
        ) : null}
      </section>

      <section className="registration-form" aria-labelledby="accounts-title">
        <div>
          <p className="card-label">Contas existentes</p>
          <h3 id="accounts-title">Validadores e administradores</h3>
        </div>
        {!isDirectoryLoading && accounts.length === 0 ? (
          <p className="form-feedback success" role="status">
            Nenhuma conta privilegiada encontrada.
          </p>
        ) : null}
        {accounts.length > 0 ? (
          <ul className="admin-account-list">
            {accounts.map((account) => (
              <li key={account.user_id}>
                <div>
                  <strong>{account.name}</strong>
                  <span>{account.email}</span>
                </div>
                <dl>
                  <div>
                    <dt>Perfil</dt>
                    <dd>{account.profile === "VALIDADOR" ? "Validador" : "Administrador"}</dd>
                  </div>
                  <div>
                    <dt>Status</dt>
                    <dd>{account.active ? "Ativa" : account.status}</dd>
                  </div>
                </dl>
              </li>
            ))}
          </ul>
        ) : null}
      </section>
    </main>
  );
}
