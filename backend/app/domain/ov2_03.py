from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
import hashlib
import re
import unicodedata


class ComparisonStatus(StrEnum):
    HASH_IDENTICO_PRESENTE = "HASH_IDENTICO_PRESENTE"
    HASH_IDENTICO_AUSENTE = "HASH_IDENTICO_AUSENTE"
    COMPARACAO_INCONCLUSIVA = "COMPARACAO_INCONCLUSIVA"


class HashSignal(StrEnum):
    HASH_EQUIVALENTE = "HASH_EQUIVALENTE"
    HASH_DIFERENTE = "HASH_DIFERENTE"
    INCONCLUSIVO = "INCONCLUSIVO"


class SignalStatus(StrEnum):
    IGUAL = "IGUAL"
    DIFERENTE = "DIFERENTE"
    AUSENTE = "AUSENTE"
    INVALIDO = "INVALIDO"
    CONFLITANTE = "CONFLITANTE"


class RecommendationStatus(StrEnum):
    TOTAL = "TOTAL"
    PARCIAL = "PARCIAL"
    INEXISTENTE = "INEXISTENTE"
    INCONCLUSIVO = "INCONCLUSIVO"


COMPARABLE_FIELDS = (
    "title",
    "responsible_institution",
    "realization_month_year",
    "declared_hours",
    "reference_semester",
    "category",
    "subtype",
    "proof_type",
    "project_name",
    "project_condition",
    "scholarship_condition",
)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SEMESTER = re.compile(r"^[0-9]{4}\.[12]$")
_KNOWN_HISTORY_STATUSES = {
    "APROVEITADO_PARCIAL",
    "APROVEITADO_TOTAL",
    "PENDENTE",
    "RECUSADO",
    "REDUNDANTE",
    "DUPLICADO",
    "ARQUIVADO",
    "SUBMETIDO",
}
_CREDITING_HISTORY_STATUSES = frozenset({
    "APROVEITADO_PARCIAL",
    "APROVEITADO_TOTAL",
})


def _empty_signal_counts() -> dict[str, int]:
    return {status.value: 0 for status in SignalStatus}


def _empty_metadata_counts() -> dict[str, dict[str, int]]:
    return {field: _empty_signal_counts() for field in COMPARABLE_FIELDS}


@dataclass(frozen=True, slots=True)
class ComparisonFile:
    file_id: str
    position: int
    name: str
    mime_type: str
    extension: str
    size_bytes: int
    content: bytes | None
    metadata: dict[str, object]
    text: str | None = None
    persisted_hash_algorithm: str | None = None
    persisted_hash_value: str | None = None
    persisted_hash_size_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class ComparisonResult:
    status: ComparisonStatus
    reason_code: str | None
    pairs: list[dict[str, object]]
    counts: dict[str, object]
    limitations: list[dict[str, str]]

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status.value,
            "reason_code": self.reason_code,
            "mechanism": {
                "id": "OV2-03-CMP-1",
                "version": "1",
                "hash_algorithm": "SHA-256",
            },
            "pairs": self.pairs,
            "counts": self.counts,
        }


def normalize_comparison_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(normalized.strip().split())


def normalize_comparison_value(field: str, value: object) -> tuple[SignalStatus, object | None]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return SignalStatus.AUSENTE, None
    if field == "mime_type":
        if not isinstance(value, str):
            return SignalStatus.INVALIDO, None
        return SignalStatus.IGUAL, value.split(";", 1)[0].strip().lower()
    if field == "extension":
        if not isinstance(value, str):
            return SignalStatus.INVALIDO, None
        normalized = value.strip().lower().lstrip(".")
        return (SignalStatus.IGUAL, normalized) if normalized else (SignalStatus.INVALIDO, None)
    if field in {"declared_hours", "realization_month", "realization_year"}:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return SignalStatus.INVALIDO, None
        return SignalStatus.IGUAL, value
    if field == "reference_semester":
        if not isinstance(value, str) or _SEMESTER.fullmatch(value.strip()) is None:
            return SignalStatus.INVALIDO, None
        return SignalStatus.IGUAL, value.strip()
    if not isinstance(value, str):
        return SignalStatus.INVALIDO, None
    return SignalStatus.IGUAL, normalize_comparison_text(value)


def _signal_for_values(field: str, left: object, right: object) -> SignalStatus:
    left_status, left_value = normalize_comparison_value(field, left)
    right_status, right_value = normalize_comparison_value(field, right)
    if left_status is SignalStatus.INVALIDO or right_status is SignalStatus.INVALIDO:
        return SignalStatus.INVALIDO
    if left_status is SignalStatus.AUSENTE or right_status is SignalStatus.AUSENTE:
        return SignalStatus.AUSENTE
    return SignalStatus.IGUAL if left_value == right_value else SignalStatus.DIFERENTE


def _safe_filename(name: str) -> str:
    clean = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return clean[:255] or "arquivo"


def _hash_payload(file: ComparisonFile) -> tuple[dict[str, object], bool, str | None]:
    observed_valid = (
        file.persisted_hash_algorithm == "sha256-v1"
        and isinstance(file.persisted_hash_value, str)
        and _SHA256.fullmatch(file.persisted_hash_value) is not None
        and file.persisted_hash_size_bytes == file.size_bytes
    )
    if file.persisted_hash_algorithm != "sha256-v1":
        return (
            {
                "algorithm": file.persisted_hash_algorithm,
                "version": None,
                "value": None,
                "size_bytes": file.persisted_hash_size_bytes,
                "origin": None,
                "reusable": False,
                "recalculate_when": "ALGORITHM_UNSUPPORTED",
            },
            False,
            "HASH_INSUFICIENTE",
        )
    if file.content is None:
        return (
            {
                "algorithm": file.persisted_hash_algorithm,
                "version": "1" if file.persisted_hash_algorithm == "sha256-v1" else None,
                "value": None,
                "size_bytes": file.persisted_hash_size_bytes,
                "origin": "PERSISTED" if observed_valid else None,
                "reusable": False,
                "recalculate_when": "CONTENT_AVAILABLE",
            },
            False,
            "ARQUIVO_INDISPONIVEL",
        )
    if len(file.content) != file.size_bytes:
        return (
            {
                "algorithm": "sha256-v1",
                "version": "1",
                "value": None,
                "size_bytes": len(file.content),
                "origin": "RECALCULATED",
                "reusable": False,
                "recalculate_when": "SIZE_MISMATCH",
            },
            False,
            "HASH_INSUFICIENTE",
        )
    if not isinstance(file.persisted_hash_value, str) or _SHA256.fullmatch(file.persisted_hash_value) is None:
        return (
            {
                "algorithm": "sha256-v1",
                "version": "1",
                "value": None,
                "size_bytes": file.persisted_hash_size_bytes,
                "origin": None,
                "reusable": False,
                "recalculate_when": "OBSERVED_HASH_INVALID",
            },
            False,
            "HASH_INSUFICIENTE",
        )
    digest = hashlib.sha256(file.content).hexdigest()
    if observed_valid and file.persisted_hash_value != digest:
        return (
            {
                "algorithm": "sha256-v1",
                "version": "1",
                "value": digest,
                "size_bytes": len(file.content),
                "origin": "RECALCULATED",
                "reusable": False,
                "recalculate_when": "OBSERVED_HASH_MISMATCH",
            },
            False,
            "HASH_INSUFICIENTE",
        )
    return (
        {
            "algorithm": "sha256-v1",
            "version": "1",
            "value": digest,
            "size_bytes": len(file.content),
            "origin": "PERSISTED_VERIFIED" if observed_valid else "RECALCULATED",
            "reusable": True,
            "recalculate_when": "NEVER",
        },
        True,
        None,
    )


def _valid_collection(files: list[ComparisonFile]) -> bool:
    positions = [item.position for item in files]
    ids = [item.file_id for item in files]
    return bool(
        1 <= len(files) <= 5
        and all(
            isinstance(item.file_id, str)
            and bool(item.file_id.strip())
            and isinstance(item.size_bytes, int)
            and not isinstance(item.size_bytes, bool)
            and item.size_bytes >= 0
            and position > 0
            for item, position in zip(files, positions)
        )
        and set(positions) == set(range(1, len(files) + 1))
        and len(set(positions)) == len(positions)
        and len(set(ids)) == len(ids)
    )


def compare_file_collections(
    base_files: list[ComparisonFile],
    target_files: list[ComparisonFile],
) -> ComparisonResult:
    if not _valid_collection(base_files) or not _valid_collection(target_files):
        return ComparisonResult(
            status=ComparisonStatus.COMPARACAO_INCONCLUSIVA,
            reason_code="COLECAO_INVALIDA",
            pairs=[],
            counts={
                "pair_count": 0,
                "hash_equivalent_count": 0,
                "hash_different_count": 0,
                "hash_inconclusive_count": 0,
                "metadata_by_status": _empty_metadata_counts(),
                "text_by_status": _empty_signal_counts(),
            },
            limitations=[{"code": "COLECAO_INVALIDA", "message": "Colecao de arquivos invalida."}],
        )

    base_sorted = sorted(base_files, key=lambda item: (item.position, item.file_id))
    target_sorted = sorted(target_files, key=lambda item: (item.position, item.file_id))
    pairs: list[dict[str, object]] = []
    hash_signals: list[HashSignal] = []
    metadata_counts = _empty_metadata_counts()
    text_counts = _empty_signal_counts()
    limitations: list[dict[str, str]] = []

    for base_file in base_sorted:
        base_hash, base_available, base_reason = _hash_payload(base_file)
        for target_file in target_sorted:
            target_hash, target_available, target_reason = _hash_payload(target_file)
            if base_available and target_available:
                hash_signal = (
                    HashSignal.HASH_EQUIVALENTE
                    if base_hash["value"] == target_hash["value"]
                    else HashSignal.HASH_DIFERENTE
                )
            else:
                hash_signal = HashSignal.INCONCLUSIVO
            hash_signals.append(hash_signal)
            if base_reason:
                limitations.append({"code": base_reason, "message": "Hash ou conteudo base insuficiente."})
            if target_reason:
                limitations.append({"code": target_reason, "message": "Hash ou conteudo alvo insuficiente."})

            metadata_signals: dict[str, str] = {}
            for field in COMPARABLE_FIELDS:
                signal = _signal_for_values(field, base_file.metadata.get(field), target_file.metadata.get(field))
                metadata_signals[field] = signal.value
                metadata_counts[field][signal.value] += 1
            text_signal = (
                SignalStatus.AUSENTE
                if base_file.text is None or target_file.text is None
                else _signal_for_values("text", base_file.text, target_file.text)
            )
            text_counts[text_signal.value] += 1
            pairs.append(
                {
                    "base_file": _file_payload(base_file, base_hash, base_available),
                    "target_file": _file_payload(target_file, target_hash, target_available),
                    "hash_signal": hash_signal.value,
                    "metadata_signals": metadata_signals,
                    "text_signal": text_signal.value,
                    "limitations": _pair_limitations(base_reason, target_reason),
                }
            )

    hash_equivalent = hash_signals.count(HashSignal.HASH_EQUIVALENTE)
    hash_different = hash_signals.count(HashSignal.HASH_DIFERENTE)
    hash_inconclusive = hash_signals.count(HashSignal.INCONCLUSIVO)
    if hash_inconclusive:
        status = ComparisonStatus.COMPARACAO_INCONCLUSIVA
        reason = (
            "ARQUIVO_INDISPONIVEL"
            if any(item["code"] == "ARQUIVO_INDISPONIVEL" for item in limitations)
            else "HASH_INSUFICIENTE"
        )
    elif hash_equivalent:
        status = ComparisonStatus.HASH_IDENTICO_PRESENTE
        reason = None
    else:
        status = ComparisonStatus.HASH_IDENTICO_AUSENTE
        reason = None
    return ComparisonResult(
        status=status,
        reason_code=reason,
        pairs=pairs,
        counts={
            "pair_count": len(pairs),
            "hash_equivalent_count": hash_equivalent,
            "hash_different_count": hash_different,
            "hash_inconclusive_count": hash_inconclusive,
            "metadata_by_status": metadata_counts,
            "text_by_status": text_counts,
        },
        limitations=_unique_limitations(limitations),
    )


def _file_payload(file: ComparisonFile, hash_payload: dict[str, object], available: bool) -> dict[str, object]:
    return {
        "file_id": file.file_id,
        "name": _safe_filename(file.name),
        "mime_type": file.mime_type.split(";", 1)[0].strip().lower(),
        "extension": file.extension.lower().lstrip("."),
        "size_bytes": file.size_bytes,
        "content_available": available,
        "hash": hash_payload,
    }


def _pair_limitations(base_reason: str | None, target_reason: str | None) -> list[dict[str, str]]:
    messages = {
        "ARQUIVO_INDISPONIVEL": "Conteudo do arquivo indisponivel para verificacao.",
        "HASH_INSUFICIENTE": "Hash insuficiente para verificacao segura.",
        "COLECAO_INVALIDA": "Colecao de arquivos invalida.",
        "DADOS_INSUFICIENTES": "Dados insuficientes para verificacao segura.",
    }
    return [
        {"code": reason, "message": messages.get(reason, "Verificacao inconclusiva.")}
        for reason in (base_reason, target_reason)
        if reason
    ]


def _unique_limitations(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, str]] = []
    for item in items:
        key = (item["code"], item["message"])
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


@dataclass(frozen=True, slots=True)
class HistoryItem:
    occurrence_id: str
    student_id: str
    course_id: str
    curriculum_id: str
    curricular_entity_id: str
    category: str
    subtype: str | None
    semester_or_period: str
    academic_status: str
    hours: int
    source: str
    rule_id: str | None
    rule_version: str | None


@dataclass(frozen=True, slots=True)
class CurricularEvaluationInput:
    student_id: str
    course_id: str
    curriculum_id: str
    curricular_entity_id: str
    category: str
    subtype: str | None
    semester_or_period: str
    declared_hours: int
    history_items: tuple[HistoryItem, ...]
    previously_credited_hours: int
    rule: dict[str, object] | None
    rule_version: str | None
    reduction_claims: tuple[dict[str, object], ...] = ()
    history_snapshot_id: str | None = None


def evaluate_curricular_recommendation(input_data: CurricularEvaluationInput) -> dict[str, object]:
    invalid_reason = _validate_evaluation_input(input_data)
    if invalid_reason:
        return _inconclusive_recommendation(invalid_reason, input_data.history_items)
    assert input_data.rule is not None
    limits = input_data.rule.get("limits")
    if not isinstance(limits, list):
        return _inconclusive_recommendation("SEM_REGRA", input_data.history_items)
    selected = _select_limits(input_data, limits)
    if not selected:
        return _inconclusive_recommendation("DADOS_INSUFICIENTES", input_data.history_items)
    previous = input_data.previously_credited_hours
    # Historical credits consume the selected limit; the current declaration
    # remains the partitioned quantity in the recommendation output.
    still_applicable = input_data.declared_hours
    balances = [
        max(int(item["max_hours"]) - _history_hours_in_scope(input_data.history_items, item), 0)
        for item in selected
    ]
    applicable_balance = min(balances) if balances else 0
    reduction_causes, not_applied, claims_error = _allocate_reduction_claims(
        input_data.reduction_claims,
        input_data.rule.get("allowed_reduction_causes"),
        min(still_applicable, applicable_balance),
    )
    if claims_error:
        return _inconclusive_recommendation(
            "DADOS_INSUFICIENTES",
            input_data.history_items,
            explanation=claims_error,
        )
    remaining_after_claims = still_applicable - not_applied
    credited = min(remaining_after_claims, applicable_balance)
    redundant = max(remaining_after_claims - credited, 0)
    status = (
        RecommendationStatus.TOTAL
        if credited == input_data.declared_hours
        else RecommendationStatus.PARCIAL
        if credited > 0
        else RecommendationStatus.INEXISTENTE
    )
    return {
        "status": status.value,
        "reason_code": None,
        "hours": {
            "declared_hours": input_data.declared_hours,
            "previously_credited_hours": previous,
            "still_applicable_hours": still_applicable,
            "credited_this_evaluation": credited,
            "redundant_hours": redundant,
            "not_applied_hours": not_applied,
            "remaining_limit": applicable_balance,
        },
        "rule": {
            "rule_id": input_data.rule.get("rule_id"),
            "version": input_data.rule.get("version", input_data.rule_version),
            "checksum": input_data.rule.get("checksum"),
            "origin": input_data.rule.get("origin", "INSTITUTIONAL"),
            "snapshot_id": input_data.history_snapshot_id,
        },
        "history_items_considered": [item.occurrence_id for item in input_data.history_items],
        "reduction_causes": reduction_causes,
        "explanation": _build_explanation(input_data, selected, balances, redundant),
        "institutional_conclusion": False,
        "human_decision_pending": True,
    }


def _validate_evaluation_input(input_data: CurricularEvaluationInput) -> str | None:
    if (
        not isinstance(input_data.declared_hours, int)
        or isinstance(input_data.declared_hours, bool)
        or not isinstance(input_data.previously_credited_hours, int)
        or isinstance(input_data.previously_credited_hours, bool)
        or input_data.declared_hours < 0
        or input_data.previously_credited_hours < 0
    ):
        return "DADOS_INSUFICIENTES"
    if input_data.rule is None:
        return "SEM_REGRA"
    if not isinstance(input_data.rule, dict) or not isinstance(input_data.reduction_claims, tuple):
        return "DADOS_INSUFICIENTES"
    if not isinstance(input_data.rule_version, str) or not input_data.rule_version.strip():
        return "DADOS_INSUFICIENTES"
    if not all(
        isinstance(input_data.rule.get(field), str) and bool(input_data.rule.get(field).strip())
        for field in ("rule_id", "version", "checksum", "origin")
    ):
        return "DADOS_INSUFICIENTES"
    if input_data.rule.get("version") != input_data.rule_version:
        return "DADOS_INSUFICIENTES"
    if input_data.rule.get("origin") not in {"INSTITUTIONAL", "SYNTHETIC"}:
        return "DADOS_INSUFICIENTES"
    if not isinstance(input_data.rule.get("validity"), str) or not input_data.rule["validity"].strip():
        return "DADOS_INSUFICIENTES"
    if not isinstance(input_data.rule.get("limits"), list):
        return "DADOS_INSUFICIENTES"
    for limit in input_data.rule["limits"]:
        if (
            not isinstance(limit, dict)
            or limit.get("scope_kind") not in {"ENTITY", "SUBTYPE", "CATEGORY"}
            or not isinstance(limit.get("scope_value"), str)
            or not limit["scope_value"].strip()
            or not isinstance(limit.get("max_hours"), int)
            or isinstance(limit.get("max_hours"), bool)
            or limit["max_hours"] < 0
            or not isinstance(limit.get("cumulative"), bool)
        ):
            return "DADOS_INSUFICIENTES"
    allowed_causes = input_data.rule.get("allowed_reduction_causes")
    if not isinstance(allowed_causes, list):
        return "DADOS_INSUFICIENTES"
    for cause in allowed_causes:
        if (
            not isinstance(cause, dict)
            or cause.get("code") not in {"OUTSIDE_RULE_SCOPE", "DOCUMENTARY_INELIGIBLE", "OTHER_RULE_EXCLUSION"}
            or not isinstance(cause.get("priority"), int)
            or isinstance(cause.get("priority"), bool)
            or cause["priority"] < 0
        ):
            return "DADOS_INSUFICIENTES"
    if not input_data.history_snapshot_id:
        return "HISTORICO_INCOMPLETO"
    seen: set[str] = set()
    total = 0
    for item in input_data.history_items:
        required_context = (
            item.occurrence_id,
            item.student_id,
            item.course_id,
            item.curriculum_id,
            item.curricular_entity_id,
            item.category,
            item.semester_or_period,
            item.academic_status,
            item.source,
            item.rule_id,
            item.rule_version,
        )
        if not all(isinstance(value, str) and value.strip() for value in required_context):
            return "HISTORICO_INCOMPLETO"
        if item.subtype is not None and not isinstance(item.subtype, str):
            return "HISTORICO_INCOMPLETO"
        if item.occurrence_id in seen:
            return "HISTORICO_INCOMPLETO"
        seen.add(item.occurrence_id)
        if (
            item.academic_status not in _KNOWN_HISTORY_STATUSES
            or not isinstance(item.hours, int)
            or isinstance(item.hours, bool)
            or item.hours < 0
        ):
            return "HISTORICO_INCOMPLETO"
        if item.academic_status not in _CREDITING_HISTORY_STATUSES and item.hours != 0:
            return "HISTORICO_INCOMPLETO"
        if item.student_id != input_data.student_id or item.course_id != input_data.course_id or item.curriculum_id != input_data.curriculum_id:
            return "CONTEXTO_INCOMPATIVEL"
        if item.academic_status in _CREDITING_HISTORY_STATUSES:
            total += item.hours
    if total != input_data.previously_credited_hours:
        return "HISTORICO_INCOMPLETO"
    return None


def _select_limits(input_data: CurricularEvaluationInput, limits: list[object]) -> list[dict[str, object]]:
    normalized = [item for item in limits if isinstance(item, dict)]
    matches = {
        "ENTITY": [item for item in normalized if item.get("scope_kind") == "ENTITY" and item.get("scope_value") == input_data.curricular_entity_id],
        "SUBTYPE": [item for item in normalized if item.get("scope_kind") == "SUBTYPE" and item.get("scope_value") == input_data.subtype],
        "CATEGORY": [item for item in normalized if item.get("scope_kind") == "CATEGORY" and item.get("scope_value") == input_data.category],
    }
    selected: list[dict[str, object]] = []
    for scope in ("ENTITY", "SUBTYPE", "CATEGORY"):
        candidates = [item for item in matches[scope] if _valid_limit(item)]
        if candidates and not selected:
            selected.append(candidates[0])
        selected.extend(item for item in candidates if bool(item.get("cumulative")) and item not in selected)
    return selected


def _valid_limit(item: dict[str, object]) -> bool:
    return (
        isinstance(item.get("max_hours"), int)
        and not isinstance(item.get("max_hours"), bool)
        and item["max_hours"] >= 0
        and isinstance(item.get("scope_kind"), str)
        and item.get("scope_kind") in {"ENTITY", "SUBTYPE", "CATEGORY"}
    )


def _history_hours_in_scope(items: tuple[HistoryItem, ...], limit: dict[str, object]) -> int:
    scope_kind = str(limit["scope_kind"])
    value = limit.get("scope_value")
    total = 0
    for item in items:
        if item.academic_status not in _CREDITING_HISTORY_STATUSES:
            continue
        candidate = {
            "ENTITY": item.curricular_entity_id,
            "SUBTYPE": item.subtype,
            "CATEGORY": item.category,
        }[scope_kind]
        if candidate == value:
            total += item.hours
    return total


def _allocate_reduction_claims(
    claims: tuple[dict[str, object], ...],
    allowed: object,
    available: int,
) -> tuple[list[dict[str, object]], int, str | None]:
    if claims and not isinstance(allowed, list):
        return [], 0, "Claim reduction_claims incompatível: causas permitidas ausentes ou malformadas."
    allowed_codes = {
        item.get("code"): item
        for item in (allowed if isinstance(allowed, list) else [])
        if isinstance(item, dict) and isinstance(item.get("code"), str)
    }
    allocation: list[dict[str, object]] = []
    total = 0
    sortable: list[tuple[int, str, dict[str, object]]] = []
    for index, claim in enumerate(claims):
        if not isinstance(claim, dict) or set(claim) != {"code", "hours"}:
            return [], 0, f"Claim reduction_claims[{index}] malformado: esperado code e hours."
        code = claim.get("code")
        hours = claim.get("hours")
        if not isinstance(code, str) or not code.strip():
            return [], 0, f"Claim reduction_claims[{index}] possui causa ausente ou inválida."
        if code not in allowed_codes:
            return [], 0, f"Claim reduction_claims[{index}] possui causa desconhecida: {code}."
        if not isinstance(hours, int) or isinstance(hours, bool):
            return [], 0, f"Claim reduction_claims[{index}] possui tipo inválido em hours."
        if hours < 0:
            return [], 0, f"Claim reduction_claims[{index}] possui horas negativas: {hours}."
        if hours > available:
            return [], 0, (
                f"Claim reduction_claims[{index}] ({code}) excede o saldo aplicável "
                f"({available}) com {hours} horas."
            )
        total += hours
        if total > available:
            return [], 0, (
                f"A soma de reduction_claims excede o saldo aplicável ({available}) "
                f"no claim reduction_claims[{index}] ({code})."
            )
        priority = allowed_codes[code].get("priority", 0)
        if not isinstance(priority, int) or isinstance(priority, bool) or priority < 0:
            return [], 0, f"Causa permitida {code} possui prioridade inválida."
        sortable.append((priority, code, claim))
    for _priority, code, claim in sorted(sortable, key=lambda item: (item[0], item[1])):
        applied = int(claim["hours"])
        allocation.append({"code": code, "hours": applied, "primary": applied > 0})
    return allocation, total, None


def _build_explanation(input_data: CurricularEvaluationInput, selected: list[dict[str, object]], balances: list[int], redundant: int) -> str:
    scopes = ", ".join(str(item.get("scope_kind")) for item in selected) or "nenhum"
    return (
        f"Regra {input_data.rule.get('rule_id')} versao {input_data.rule.get('version', input_data.rule_version)}; "
        f"limites selecionados por precedencia entidade, subtipo, categoria: {scopes}; "
        f"saldos={balances}; parcela_redundante={redundant}."
    )[:2000]


def _inconclusive_recommendation(
    reason: str,
    history_items: tuple[HistoryItem, ...],
    *,
    explanation: str | None = None,
) -> dict[str, object]:
    return {
        "status": RecommendationStatus.INCONCLUSIVO.value,
        "reason_code": reason,
        "hours": None,
        "rule": None,
        "history_items_considered": [item.occurrence_id for item in history_items],
        "reduction_causes": [],
        "explanation": explanation or f"Calculo inconclusivo: {reason}.",
        "institutional_conclusion": False,
        "human_decision_pending": True,
    }
