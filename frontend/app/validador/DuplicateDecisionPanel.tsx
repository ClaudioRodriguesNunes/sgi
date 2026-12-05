"use client";

import { FormEvent, useState } from "react";

import { createIdempotencyKey } from "../_components/idempotencyKey";

export function DuplicateDecisionPanel({ certificateId, revisionId }: { certificateId: string; revisionId: string | null }) {
  const [candidateCertificateId, setCandidateCertificateId] = useState("");
  const [candidateRevisionId, setCandidateRevisionId] = useState("");
  const [snapshotId, setSnapshotId] = useState("");
  const [digest, setDigest] = useState("");
  const [justification, setJustification] = useState("");
  const [outcome, setOutcome] = useState<"CONFIRMADA" | "AFASTADA">("CONFIRMADA");
  const [feedback, setFeedback] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFeedback(null);
    setSubmitting(true);
    try {
      const response = await fetch(`/sgi/api/academic/validator-certificates/${encodeURIComponent(certificateId)}/duplicate-decision`, {
        method: "POST",
        headers: { "content-type": "application/json", "If-Match": `\"revision:${revisionId ?? ""}\"`, "Idempotency-Key": createIdempotencyKey() },
        body: JSON.stringify({ outcome, candidate_certificate_id: candidateCertificateId.trim(), candidate_revision_id: candidateRevisionId.trim(), justification: justification.trim(), evidence_snapshot_id: snapshotId.trim(), evidence_snapshot_digest_sha256: digest.trim() }),
      });
      const payload = await response.json().catch(() => null);
      if (!response.ok) throw new Error(payload?.detail?.message ?? "Não foi possível registrar a decisão de duplicidade.");
      setFeedback("Decisão de duplicidade registrada com evidência.");
    } catch (error) {
      setFeedback(error instanceof Error ? error.message : "Não foi possível registrar a decisão de duplicidade.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <article className="certificate-decision-history" aria-labelledby="duplicate-decision-title">
      <p className="card-label">Duplicado</p>
      <h3 id="duplicate-decision-title">Decisão de duplicidade com evidência</h3>
      <p className="field-hint">Use o snapshot retornado pela comparação antes de confirmar ou afastar a duplicidade. Esta ação não usa a decisão docente genérica.</p>
      <form className="certificate-forwarding-form" onSubmit={submit} noValidate>
        <label className="field-label" htmlFor="duplicate-outcome">Resultado</label>
        <select id="duplicate-outcome" value={outcome} onChange={(event) => setOutcome(event.target.value as "CONFIRMADA" | "AFASTADA")} disabled={submitting}>
          <option value="CONFIRMADA">Duplicidade confirmada</option>
          <option value="AFASTADA">Duplicidade afastada</option>
        </select>
        <label className="field-label" htmlFor="candidate-certificate-id">Certificado candidato</label>
        <input id="candidate-certificate-id" value={candidateCertificateId} onChange={(event) => setCandidateCertificateId(event.target.value)} required disabled={submitting} />
        <label className="field-label" htmlFor="candidate-revision-id">Revisão candidata</label>
        <input id="candidate-revision-id" value={candidateRevisionId} onChange={(event) => setCandidateRevisionId(event.target.value)} required disabled={submitting} />
        <label className="field-label" htmlFor="duplicate-snapshot-id">Snapshot de evidência</label>
        <input id="duplicate-snapshot-id" value={snapshotId} onChange={(event) => setSnapshotId(event.target.value)} required disabled={submitting} />
        <label className="field-label" htmlFor="duplicate-digest">Digest SHA-256 do snapshot</label>
        <input id="duplicate-digest" pattern="[0-9a-f]{64}" value={digest} onChange={(event) => setDigest(event.target.value)} required disabled={submitting} />
        <label className="field-label" htmlFor="duplicate-justification">Justificativa</label>
        <textarea id="duplicate-justification" maxLength={2000} value={justification} onChange={(event) => setJustification(event.target.value)} required disabled={submitting} />
        <button type="submit" disabled={submitting}>{submitting ? "Registrando..." : "Registrar decisão de duplicidade"}</button>
        {feedback ? <p className="form-feedback success" role="status">{feedback}</p> : null}
      </form>
    </article>
  );
}
