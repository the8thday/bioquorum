import { useRef, useState, type FormEvent } from "react";
import { errorMessage, request, sessionPath } from "./api";
import { Dialog } from "./Dialog";
import { Calculation, type Run } from "./Evidence";
import type { Claim, EvidenceRef } from "./types";
import { useProjectRead } from "./useProjectRead";

type Target = {answer: string; claim: Claim};
type ValueRef = Extract<EvidenceRef, {type: "value"}>;
interface Variant {
  label: string; parameter: string; baseline: number; alternative: number; rationale: string;
  discriminator: string | null;
}
interface Spec {
  claim_id: string; run_id: string; metric: string; unit: string | null;
  unit_annotation?: string | null; unit_basis?: string | null;
  analysis_unit: string; baseline_method: string; direction: "above" | "below"; threshold: number;
  variants: Variant[]; author: string; origin: "prospective" | "backfilled"; untested: string[];
}
interface Comparison {
  comparison_id: string; session_id: string; created_at: string; claim_text: string;
  source_value: number; prior_comparison_results: string[];
  summary: {planned_variants: number; extra_runs: number; failed: number};
  spec: Spec; rows: {label: string; run_id: string | null; session_id?: string; status: string;
    value: number | null; unit: string | null; elapsed_s: number | null; reason: string | null}[];
}
const readings: Record<string, string> = {
  baseline: "Baseline", stable: "Decision retained", changed: "Decision changed",
  uninformative: "Cannot distinguish", unavailable: "Inconclusive", pending: "Pending", running: "Running", failed: "Failed",
};

function VariantFields({id, remove, otherValues}: {id: number; remove?: () => void; otherValues: string[]}) {
  return <fieldset><legend>Alternative setting</legend><div className="comparison-fields">
    <label>Label<input name={"label"+id} required maxLength={500}/></label>
    <label>Parameter in code<input name={"parameter"+id} required placeholder="cutoff or function.parameter"/></label>
    <label>Recorded setting<input name={"baseline"+id} type="number" required step="any"/></label>
    <label>Alternative setting<input name={"alternative"+id} type="number" required step="any"/></label>
    <label className="full">Reason for this alternative<input name={"rationale"+id} required maxLength={500}/></label>
    <label className="full">Check whether the setting affected<select name={"discriminator"+id} defaultValue="">
      <option value="">No additional named value</option>
      {otherValues.map(name => <option key={name}>{name}</option>)}
    </select></label>
  </div>{remove && <button type="button" className="quiet" onClick={remove}>Remove alternative</button>}</fieldset>;
}

function UnitAnnotation() {
  const [unit, setUnit] = useState("");
  const [basis, setBasis] = useState("");
  return <fieldset><legend>No unit recorded by the run</legend>
    <label>Researcher annotation (optional unit)<input name="unit_annotation" maxLength={40} value={unit}
      required={!!basis.trim()} onChange={e => setUnit(e.target.value)}/></label>
    <label>Source for the unit annotation<input name="unit_basis" maxLength={500} value={basis}
      required={!!unit.trim()} onChange={e => setBasis(e.target.value)}/></label>
  </fieldset>;
}

function PlanForm({target, base, save, busy}: {target: Target; base: string; save: (spec: Spec) => void; busy: boolean}) {
  const refs: ValueRef[] = [];
  for (const {ref} of target.claim.segments) {
    if (ref?.type === "value" && !refs.some(r => r.run_id === ref.run_id && r.name === ref.name)) refs.push(ref);
  }
  const [selected, select] = useState(0);
  const [variants, setVariants] = useState([0]);
  const ref = refs[selected];
  const {value: run, error} = useProjectRead<Run>(ref && base+"/answers/"+target.answer+"/value/"+ref.run_id);
  const metric = run?.values.find(v => v.name === ref.name);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!metric || typeof metric.value !== "number") return;
    const data = new FormData(event.currentTarget);
    const get = (key: string) => String(data.get(key) ?? "").trim();
    save({
      claim_id: target.claim.id, run_id: ref.run_id, metric: ref.name, unit: metric.unit ?? null,
      unit_annotation: metric.unit ? null : get("unit_annotation") || null,
      unit_basis: metric.unit ? null : get("unit_basis") || null,
      analysis_unit: get("analysis_unit"), baseline_method: get("method"), author: get("author"),
      origin: get("origin") as Spec["origin"], direction: get("direction") as Spec["direction"],
      threshold: Number(get("threshold")), untested: get("untested").split("\n").map(s => s.trim()).filter(Boolean),
      variants: variants.map(id => ({label: get("label"+id), parameter: get("parameter"+id),
        baseline: Number(get("baseline"+id)), alternative: Number(get("alternative"+id)),
        rationale: get("rationale"+id), discriminator: get("discriminator"+id) || null})),
    });
  }
  return <form onSubmit={submit}><fieldset disabled={busy}><legend>New comparison plan</legend>
    <label>Bound result<select value={selected} onChange={e => select(Number(e.target.value))}>
      {refs.map((r,i) => <option key={i} value={i}>{r.name} · {r.run_id}</option>)}</select></label>
    {error && <p role="alert">{error}</p>}
    {run && <details><summary>Recorded code and input versions</summary>
      <pre>{run.code}</pre>{run.inputs.map((r,i) => <p key={i}>{r.path || r.uri}<br/><code>{r.content_hash}</code></p>)}
    </details>}
    {metric && <p>Original result · {String(metric.value)} {metric.unit}</p>}
    {metric && !metric.unit && typeof metric.value === "number" && <UnitAnnotation key={ref.run_id+":"+ref.name}/>}
    {metric && typeof metric.value !== "number" && <p className="warning">Select a numerical result to compare.</p>}
    <div className="comparison-fields">
      <label>Analysis unit<input name="analysis_unit" required maxLength={500} placeholder="e.g. paired donor"/></label>
      <label>Baseline method<input name="method" required maxLength={500}/></label>
      <label>Decision holds when the result is<select name="direction"><option value="above">Above</option><option value="below">Below</option></select></label>
      <label>Decision threshold {metric?.unit && "("+metric.unit+")"}<input name="threshold" required type="number" step="any"/></label>
    </div>
    {variants.map(id => <VariantFields key={id} id={id} otherValues={run?.values.filter(v => v.name !== ref.name).map(v => v.name) ?? []}
      remove={variants.length > 1 ? () => setVariants(old => old.filter(n => n !== id)) : undefined}/>)}
    {variants.length < 16 && <button type="button" className="quiet" onClick={() => setVariants(old => [...old, Math.max(...old)+1])}>Add alternative</button>}
    <label>Untested settings (one per line)<textarea name="untested" rows={2}/></label>
    <div className="comparison-fields">
      <label>Recorded by<input name="author" required maxLength={500}/></label>
      <label>Plan timing<select name="origin"><option value="prospective">Before testing alternatives</option>
        <option value="backfilled">Backfilled from an earlier analysis</option></select></label>
    </div>
    <button className="primary" disabled={typeof metric?.value !== "number"}>Freeze comparison plan</button>
  </fieldset></form>;
}

function RunDetail({path, runId, session, name, reason, back}: {path: string; runId: string; session: string; name: string; reason?: string | null; back: () => void}) {
  const {value, error} = useProjectRead<Run>(path);
  return <section><button className="quiet" onClick={back}>Back to comparison</button>
    <h3>Recorded run · {name}</h3><p><code>{runId}</code> · <a href={"?session="+encodeURIComponent(session)}>Open run session</a></p>
    {reason && <p>{reason}</p>}
    {value && value.values.length > 1 && <details><summary>Named results</summary><ul>{value.values.map(v =>
      <li key={v.name}>{v.name} · {v.value} {v.unit}</li>)}</ul></details>}
    {value ? <Calculation name={name} data={value} base={sessionPath(session)}/> : <p role="status">{error || "Loading run…"}</p>}
  </section>;
}

export function ComparisonResult({entry, base, archived, execute, busy}: {entry: Comparison; base: string; archived: boolean; execute: () => void; busy: boolean}) {
  const [run, showRun] = useState<{id: string; session: string; reason?: string | null}>();
  const path = base + "/" + encodeURIComponent(entry.comparison_id);
  const {spec} = entry;
  if (run) return <RunDetail path={path+"/runs/"+encodeURIComponent(run.id)} runId={run.id} session={run.session} name={spec.metric} reason={run.reason} back={() => showRun(undefined)}/>;
  return <article className="comparison-result"><h3>{spec.baseline_method}</h3><p>{entry.claim_text}</p>
    <p className="muted">{spec.origin === "backfilled" ? "Backfilled" : "Prospective"} · {spec.author} · <time>{entry.created_at}</time></p>
    {!!entry.prior_comparison_results.length && <details className="warning">
      <summary>Earlier comparison results were available when this plan was recorded</summary>
      <ul>{entry.prior_comparison_results.map(id => <li key={id}>{id}</li>)}</ul>
    </details>}
    <p>Original result · <button className="evidence-link" title="Open original run"
      onClick={() => showRun({id:spec.run_id,session:entry.session_id})}>{entry.source_value} {spec.unit}</button></p>
    {spec.unit == null && <p>No unit recorded by the run.{spec.unit_annotation && <><br/>
      Researcher annotation · {spec.unit_annotation} · {spec.author}, {entry.created_at}<br/>Source · {spec.unit_basis}</>}</p>}
    <p>{spec.metric} {spec.direction === "above" ? ">" : "<"} {spec.threshold} {spec.unit} · Analysis unit: {spec.analysis_unit}</p>
    <details><summary>Frozen settings and rationale</summary><ul>{spec.variants.map(v =>
      <li key={v.label}><strong>{v.label}</strong> · {v.parameter} {v.baseline} → {v.alternative}. {v.rationale}
        {v.discriminator && <span> · Check {v.discriminator}</span>}</li>)}</ul></details>
    <p>Planned alternatives · {entry.summary.planned_variants} · Additional runs · {entry.summary.extra_runs}</p>
    {entry.summary.failed > 0 && <p className="warning">Failed alternatives · {entry.summary.failed} of {entry.summary.planned_variants}</p>}
    <div className="comparison-table"><table><thead><tr><th>Setting</th><th>{spec.metric}{spec.unit && " ("+spec.unit+")"}</th><th>Decision</th><th>Seconds</th></tr></thead>
    <tbody>{entry.rows.map((r,i) => <tr key={i}><th scope="row">{r.label}</th><td>
      {r.run_id ? <button className="evidence-link" title={"Open run "+r.run_id} onClick={() => showRun({id:r.run_id!,session:r.session_id || entry.session_id,reason:r.reason})}>
        {r.value ?? "View run"} {r.unit}</button> : "—"}</td><td>{readings[r.status] ?? r.status}{r.reason && <p>{r.reason}</p>}</td>
      <td>{r.elapsed_s == null ? "—" : Number(r.elapsed_s.toFixed(2))}</td></tr>)}</tbody></table></div>
    <p><strong>Untested settings</strong> · {spec.untested.join(", ") || "None listed"}</p>
    <div className="actions">
      {entry.rows.some(r => r.status === "pending" || r.status === "running") && !archived &&
        <button className="primary" disabled={busy} onClick={execute}>{busy ? "Running comparison…" : "Run comparison"}</button>}
      <a href={path+"/export?format=html"} download>Download offline report</a>
      <a href={path+"/export"} download>Download comparison JSON</a>
    </div>
  </article>;
}

export function ComparisonsDialog({base, target, archived, close}: {base: string; target?: Target; archived: boolean; close: () => void}) {
  const path = base + "/comparisons";
  const [revision, refresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [failure, setFailure] = useState("");
  const [selected, select] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const {value, error} = useProjectRead<{comparisons: Comparison[]}>(path, revision);
  const entries = value?.comparisons.filter(e => !target || e.spec.claim_id === target.claim.id).slice().reverse() ?? [];
  const entry = entries.find(e => e.comparison_id === selected) ?? entries[0];
  async function mutate(url: string, payload: unknown) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true); setFailure("");
    try {
      const result = await request<Comparison>(url, payload);
      select(result.comparison_id); setCreating(false); refresh(r => r+1);
    } catch (e) {setFailure(errorMessage(e));}
    finally {inFlight.current = false; setBusy(false);}
  }
  return <Dialog id="comparisons-dialog" title="Method comparisons" close={close} closeLabel="Close comparisons">
    {error || failure ? <p className="error" role="alert">{error || failure}</p> : null}
    {!value && !error && <p role="status">Reading comparison records…</p>}
    {entries.length > 1 && !creating && <label>Saved comparison<select value={entry.comparison_id} onChange={e => select(e.target.value)}>
      {entries.map(e => <option key={e.comparison_id} value={e.comparison_id}>{e.spec.baseline_method} · {e.created_at}</option>)}</select></label>}
    {entry && !creating && <ComparisonResult key={entry.comparison_id} entry={entry} base={path} archived={archived} busy={busy}
      execute={() => void mutate(path+"/"+entry.comparison_id+"/execute", {})}/>}
    {value && !entry && (!target || archived) && <p>No method comparisons recorded for {target ? "this claim" : "this session"}.</p>}
    {target && !archived && value && (creating || !entry) && <PlanForm target={target} base={base} busy={busy} save={spec => void mutate(path, spec)}/>}
    {target && !archived && entry && <button className="quiet" disabled={busy} onClick={() => {setFailure("");setCreating(!creating);}}>
      {creating ? "Return to saved comparison" : "New comparison plan"}</button>}
  </Dialog>;
}
