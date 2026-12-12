import {useEffect, useRef, useState} from "react";
import {errorMessage, request} from "./api";
import type {Construct} from "./candidateTypes";

const schemes = ["IMGT", "Kabat", "Chothia"] as const;
type Scheme = typeof schemes[number];
const checkNames = {
  numbering:"Numbering consistency", cdr:"CDR boundaries",
  sites:"Sequence flags", consistency:"Across records",
};
const statuses = {checked:"Checked", flagged:"Flagged", partial:"Partial", not_checked:"Not checked"};
const siteNames = {
  deamidation:"Deamidation", isomerization:"Isomerization", oxidation:"Oxidation",
  n_glycosylation:"N-glycosylation", unpaired_cysteine:"Potentially unpaired cysteine",
};
const comparisons = {match:"Match", mismatch:"Mismatch", not_checked:"Not checked"};

export type CheckReport = {
  construct_id:string; sequence_hash:string; revision:string; scheme:Scheme; ruleset:string;
  material_version_id:string|null; source_note:string|null;
  checks:Record<keyof typeof checkNames, {status:keyof typeof statuses; detail:string}>;
  site_checks:Record<keyof typeof siteNames, {status:keyof typeof statuses; count:number|null}>;
  domains:{
    chain:string; kind:"H"|"L"; start:number; end:number; method:string;
    cdrs:{name:string; start:number; end:number; sequence:string; first:string; last:string}[];
  }[];
  sites:{
    chain:string; position:number; kind:keyof typeof siteNames; motif:string; region:string; label:string|null;
  }[];
  comparisons:{source:string; scheme?:string|null; status:keyof typeof comparisons; detail:string}[];
};

export function SequenceReport({report}:{report:CheckReport}) {
  const [shown,setShown] = useState(40);
  return <>
    <p role="status"><strong>{report.scheme}</strong> · Rule set <code>{report.ruleset}</code></p>
    <dl>{(Object.keys(checkNames) as (keyof typeof checkNames)[]).map(key=>{
      const check = report.checks[key];
      return <div className="candidate-pair" key={key}>
        <dt>{checkNames[key]}</dt>
        <dd><strong className={check.status==="flagged"?"warning":undefined}>{statuses[check.status]}</strong>
          {" · "}{check.detail}
          {key==="consistency" && report.source_note && <p className="muted">{report.source_note}</p>}
        </dd>
      </div>;
    })}</dl>
    {report.comparisons.length>0 && <ul aria-label="Sequence comparisons">{report.comparisons.map((row,i)=>
      <li key={i}><code>{row.source}</code>{row.scheme && " · "+row.scheme} · <strong className={row.status==="mismatch"?"warning":undefined}>
        {comparisons[row.status]}</strong> · {row.detail}</li>)}</ul>}
    {(report.domains.length>0 || report.sites.length>0) &&
      <p className="muted">Chain positions start at 1 and include both endpoints. {report.scheme} labels are shown separately.</p>}
    {report.domains.map(domain=><div key={domain.chain+"-"+domain.start}>
      <h5>Chain {domain.chain} · V{domain.kind} · {domain.start}–{domain.end} · {domain.method}</h5>
      <div className="table-scroll"><table aria-label={"CDR boundaries for chain "+domain.chain}>
        <thead><tr><th>Region</th><th>Chain positions</th><th>{report.scheme}</th><th>Sequence</th></tr></thead>
        <tbody>{domain.cdrs.map(cdr=><tr key={cdr.name}>
          <th scope="row">{cdr.name}</th><td>{cdr.start}–{cdr.end}</td>
          <td>{cdr.first}–{cdr.last}</td><td><code>{cdr.sequence}</code></td>
        </tr>)}</tbody>
      </table></div>
    </div>)}
    <h5>Site coverage</h5>
    <dl>{(Object.keys(siteNames) as (keyof typeof siteNames)[]).map(kind=>{
      const {status,count} = report.site_checks[kind];
      return <div className="candidate-pair" key={kind}>
        <dt>{siteNames[kind]}</dt>
        <dd>{statuses[status]}{count!==null && " · "+count+" flagged"}</dd>
      </div>;
    })}</dl>
    {report.sites.length>0 && <>
      <h5>Sequence flags ({report.sites.length})</h5>
      <div className="table-scroll"><table aria-label="Flagged sites">
        <thead><tr><th>Chain · position</th><th>{report.scheme}</th><th>Region</th><th>Motif</th><th>Flag</th></tr></thead>
        <tbody>{report.sites.slice(0,shown).map((site,i)=><tr key={i}>
          <th scope="row">{site.chain} · {site.position}</th><td>{site.label ?? "Unassigned"}</td>
          <td>{site.region}</td><td><code>{site.motif}</code></td><td>{siteNames[site.kind]}</td>
        </tr>)}</tbody>
      </table></div>
      {report.sites.length>shown &&
        <button className="quiet" type="button" onClick={()=>setShown(n=>n+40)}>Show more sites</button>}
    </>}
  </>;
}

export function ConstructChecks({construct,revision}:{
  construct:Pick<Construct,"id"|"sequence_hash"|"material_version_id">; revision:string|null;
}) {
  const [scheme,setScheme] = useState<Scheme>("IMGT");
  const [report,setReport] = useState<CheckReport>();
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const active = useRef<AbortController|null>(null);
  useEffect(()=>()=>active.current?.abort(),[]);

  async function run() {
    const controller = new AbortController();
    active.current = controller;
    setBusy(true); setReport(undefined); setError("");
    try {
      const result = await request<CheckReport>("/api/candidates/checks", {
        construct_id:construct.id, prior_revision:revision, scheme,
      }, controller.signal);
      if (controller.signal.aborted) return;
      if (result.construct_id!==construct.id || result.sequence_hash!==construct.sequence_hash ||
        result.revision!==revision || result.scheme!==scheme ||
        result.material_version_id!==(construct.material_version_id ?? null)) {
        throw new Error("This report does not match the selected construct and scheme. Refresh the ledger and try again.");
      }
      setReport(result);
    } catch (e) {
      if (!controller.signal.aborted) setError(errorMessage(e));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return <section className="construct-checks" aria-label="Domain checks">
    <div className="candidate-heading">
      <h4>Deterministic sequence checks</h4>
      <div className="candidate-actions">
        <label>Numbering scheme <select value={scheme} disabled={busy} onChange={e=>{
          setScheme(e.target.value as Scheme); setReport(undefined); setError("");
        }}>{schemes.map(name=><option key={name}>{name}</option>)}</select></label>
        <button type="button" className="quiet" disabled={busy} onClick={run}>Run checks</button>
      </div>
    </div>
    {error && <p role="alert" className="warning">{error}</p>}
    {report ? <SequenceReport report={report}/> :
      <p role="status" className="muted">{busy ? "Checking this construct…" : "Not checked in this view."}</p>}
    <dl><dt>Model judgment</dt><dd>Not requested</dd></dl>
    <p className="muted">Checks run locally and leave evidence grades unchanged.</p>
  </section>;
}
