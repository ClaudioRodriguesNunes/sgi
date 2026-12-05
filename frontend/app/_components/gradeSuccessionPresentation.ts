export type GradeSuccessionEventPresentation = {
  event_id: string;
  event_type: string;
  state_version: number;
  occurred_at: string;
  previous_state: string | null;
  new_state: string;
  actor_user_id: string | null;
  snapshot: Record<string, unknown>;
};

type SuccessionStateInput = {
  state: string;
  active: boolean;
  approved_by?: string | null;
  approved_at?: string | null;
};

function nonEmpty(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

export function hasPersistedApproval(item: SuccessionStateInput): boolean {
  return Boolean(nonEmpty(item.approved_by) || nonEmpty(item.approved_at));
}

export function successionStateLabel(item: SuccessionStateInput): string {
  if (item.state === "PREPARATION") return "Em preparação";
  if (item.state === "SUBMITTED") {
    return hasPersistedApproval(item)
      ? "Aprovada, aguardando ativação"
      : "Aguardando aprovação";
  }
  if (item.state === "APPROVED" && item.active) return "Ativada";
  if (item.state === "INACTIVE") return "Inativa";
  if (item.state === "REMOVED") return "Removida";
  return item.state;
}

export function successionEventLabel(
  event: GradeSuccessionEventPresentation,
): string {
  if (event.event_type !== "APPROVED") return event.event_type;

  const transition = nonEmpty(event.snapshot.transition);
  const active = event.snapshot.active;
  if (
    transition === "APPROVE" &&
    active === false &&
    event.previous_state === "SUBMITTED" &&
    event.new_state === "SUBMITTED"
  ) {
    return "Aprovação";
  }
  if (
    transition === "ACTIVATE" &&
    active === true &&
    event.previous_state === "SUBMITTED" &&
    event.new_state === "APPROVED"
  ) {
    return "Ativação";
  }
  return "APPROVED · natureza não determinada";
}

export function successionEventNote(
  event: GradeSuccessionEventPresentation,
): string | null {
  if (
    event.event_type === "APPROVED" &&
    successionEventLabel(event) === "APPROVED · natureza não determinada"
  ) {
    return "Natureza não determinada pelos dados históricos disponíveis.";
  }
  return null;
}
