import { useEffect, useState } from "react";
import { errorMessage, request, sessionPath } from "./api";
import { CandidateEditor } from "./CandidateEditor";
import { ConstructChecks } from "./ConstructChecks";
import { Dialog } from "./Dialog";
import {ImportHistory, MeasuredEvidence, Rejections} from "./MeasuredEvidence";
import {MeasurementEditor, type EvidenceEdit, type ImportResult} from "./MeasurementEditor";
import { Calculation, type Run } from "./Evidence";
import { useProjectRead } from "./useProjectRead";
import { actionNames, belongs, kindNames, statusNames, type Action, type Candidate, type CandidateLedgerData, type Edit, type Measurement } from "./candidateTypes";
export type { Candidate } from "./candidateTypes";

export function CandidateSummary({candidate}: {candidate:Candidate}) {
  return <header className="candidate-summary"><h2>{candidate.name}</h2>
    <p><strong>{statusNames[candidate.status]}</strong> · {candidate.sequence_status==="sequenced" ? "Sequence registered" : "Sequence not determined"}</p>
    <dl><dt>Candidate ID</dt><dd><code>{candidate.id}</code></dd>
      <dt>Creation source</dt><dd>{candidate.source}</dd>
      <dt>Domain checks</dt><dd>{candidate.sequence_status==="sequenced" ? "Open a construct to run checks" : "Not checked · no sequence"}</dd></dl>
  </header>;
}
function SourceRun({id,session,locator,close}: {id:string;session:string;locator:string;close:()=>void}) {
  const {value,error} = useProjectRead<Run & {synthetic?:boolean}>("/api/candidates/runs/"+encodeURIComponent(id));
  return <Dialog id="candidate-source-run" title="Recorded run" closeLabel="Close run" close={close}>
    <p><code>{id}</code> · <a href={"?session="+encodeURIComponent(session)}>Open run session</a></p>
    {value?.synthetic && <p className="warning">This run is marked synthetic.</p>}
    {value ? <Calculation data={value} name={locator} base={sessionPath(session)}/> : <p role="status">{error || "Loading run…"}</p>}
  </Dialog>;
}
function EvidenceSource({data,row}: {data:CandidateLedgerData;row:{material_version_id?:string;run_id?:string;locator?:string}}) {
  const [open,setOpen] = useState(false);
  const material = data.sources.materials.find(m=>m.id===row.material_version_id);
  const run = data.sources.runs.find(r=>r.id===row.run_id);
  const recorded = row.material_version_id ?? row.run_id;
  return <>{material ? <a href={"?view=materials&program="+encodeURIComponent(material.program_id)+"#material-"+encodeURIComponent(material.id)}>
    {material.name} · v{material.version}</a> : run ? <button className="link" onClick={()=>setOpen(true)}>Inspect run {run.id}</button> :
    <span>{recorded ?? "Source unknown"}</span>}
    {row.locator && <> · {row.locator}</>}
    {run && open && <SourceRun id={run.id} session={run.session_id} locator={row.locator ?? ""} close={()=>setOpen(false)}/>}
  </>;
}
function MeasuredValue({data,row,action,evidenceEdit}: {data:CandidateLedgerData;row:Measurement;action?:()=>void;evidenceEdit?:(edit:EvidenceEdit)=>void}) {
  const batch = data.batches.find(b=>b.id===row.batch_id);
  const construct = data.constructs.find(c=>c.id===row.construct_id);
  return <article id={"measurement-"+row.id} className="candidate-card"><h4>{row.property_name} <span>{row.value} {row.unit==="unknown" ? "(unit unknown)" : row.unit}</span></h4>
    <dl><dt>Result type</dt><dd>{kindNames[row.kind]}</dd>
      {row.unit_normalized ? row.normalized_unit!==row.unit && <><dt>Normalized value</dt><dd>{row.normalized_value} {row.normalized_unit}</dd></> :
        <><dt>Unit handling</dt><dd>Retained as entered</dd></>}
      <dt>Method</dt><dd>{row.method}</dd>
      {row.normalized_method && row.normalized_method !== row.method && <><dt>Normalized method</dt><dd>{row.normalized_method}</dd></>}
      <dt>Conditions</dt><dd>{row.conditions || "Unknown"}</dd>
      <dt>Construct</dt><dd>{construct ? construct.format + " · " + construct.id : "Unknown"}</dd>
      <dt>Batch</dt><dd>{batch ? batch.name+" · "+batch.id : "Unknown"}</dd>
      <dt>Source</dt><dd><EvidenceSource row={row} data={data}/></dd>
      <dt>Recorded</dt><dd>{row.actor} · <time dateTime={row.recorded_at}>{new Date(row.recorded_at).toLocaleString()}</time></dd></dl>
    <MeasuredEvidence row={row}/>
    {row.recalculations?.map(check=><details key={check.event_id}><summary>{check.reduction?"Recalculation":"Run comparison"} · {check.matched?"within tolerance":"outside tolerance"}</summary>
      <dl><dt>Raw data</dt><dd><EvidenceSource data={data} row={{material_version_id:check.raw_material_version_id}}/></dd>
        <dt>Run</dt><dd><EvidenceSource data={data} row={{run_id:check.run_id,locator:check.value_name}}/></dd>
        {check.reduction && <><dt>Verified from raw data</dt>
          <dd>{check.reduction.operation} of {check.reduction.column} · {check.reduction.rows} rows</dd></>}
        <dt>Run value</dt><dd>{check.value} {check.unit}</dd>
        <dt>Absolute tolerance</dt><dd>{check.tolerance} {check.tolerance_unit}</dd></dl>
    </details>)}
    {row.agreements?.map(check=>{
      const peer = data.measurements.find(r=>r.id===check.other_measurement_id);
      return <details key={check.event_id}><summary>Independent check · {check.matched?"within tolerance":"outside tolerance"}</summary>
        <dl><dt>Comparison</dt><dd>{peer?<a href={"?view=candidates&candidate="+encodeURIComponent(peer.resolved_id)+"#measurement-"+encodeURIComponent(peer.id)}>
          {peer.property_name} · {peer.value} {peer.unit} · {peer.id}</a>:check.other_measurement_id}</dd>
          <dt>Independence</dt><dd>{check.independence==="batch"?"Different batches":"Orthogonal methods"}{check.orthogonal_reason && " · "+check.orthogonal_reason}</dd>
          <dt>Absolute tolerance</dt><dd>{check.tolerance} {check.tolerance_unit}</dd></dl>
      </details>;
    })}
    <details><summary>Record provenance</summary><dl><dt>Record ID</dt><dd><code>{row.id}</code></dd>
      <dt>Event</dt><dd><code>{row.event_id}</code></dd><dt>Attributed candidate</dt><dd><code>{row.candidate_id}</code></dd>
      {row.source_hash && <><dt>Source file hash</dt><dd><code>{row.source_hash}</code></dd></>}
      {row.source_event_id && <><dt>Run event</dt><dd><code>{row.source_event_id}</code></dd></>}
      {row.attribution_reason && <><dt>Attribution reason</dt><dd>{row.attribution_reason}</dd></>}
      {row.proposal_id && <><dt>Proposal ID</dt><dd><code>{row.proposal_id}</code></dd></>}</dl></details>
    {evidenceEdit && row.can_check_evidence &&
      <div className="candidate-actions"><button className="quiet" onClick={()=>evidenceEdit({kind:"recompute",row})}>Link recalculation</button>
        <button className="quiet" onClick={()=>evidenceEdit({kind:"agreement",row})}>Check independent agreement</button></div>}
    {action && <button className="quiet" onClick={action}>Update attribution</button>}
  </article>;
}

function DecisionHistory({data,selected}: {data:CandidateLedgerData;selected:Candidate}) {
  const [open,setOpen]=useState(false);
  const path="/api/candidates/"+encodeURIComponent(selected.id)+"?revision="+encodeURIComponent(data.revision ?? "");
  const {value,error}=useProjectRead<Pick<CandidateLedgerData,"history">>(open?path:null);
  const records=value?.history;
  return <details className="candidate-history" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Record history{records && " ("+records.length+")"}</summary>
    {open && !records && <p role="status">{error || "Loading history…"}</p>}
    <ol>{records?.map(h=><li key={h.event_id}><strong>{h.type.replaceAll("_"," ")}</strong>
    <span>{h.actor} · <time dateTime={h.recorded_at}>{new Date(h.recorded_at).toLocaleString()}</time></span>
      {h.status && <p>{statusNames[h.status]}</p>}{(h.reason || h.override_reason) && <p>{h.reason || h.override_reason}</p>}
      {h.candidate_id && <small>Candidate · {h.candidate_id}</small>}
      {h.target_id && <small>Merge target · {h.target_id}</small>}
      {h.measurement_id && <small>Measurement · {h.measurement_id}</small>}
      {h.import_id && <small>Import · {h.import_id}</small>}
      {h.mapping_id && <small>Mapping version · {h.mapping_id}</small>}
      {h.assignments?.length ? <ul>{h.assignments.map(row=><li key={row.measurement_id}>
        {row.property_name} · candidate {row.candidate_id} · measurement {row.measurement_id}
      </li>)}</ul>:null}
      {h.decisions?.length ? <ul>{h.decisions.map(row=><li key={row.measurement_id}>
        {row.action} · {row.measurement_id}{row.candidate_id && " · candidate "+row.candidate_id}
        {row.property_name && " · "+row.property_name}{row.reason && " · "+row.reason}
      </li>)}</ul>:null}
      <code>{h.event_id}</code></li>)}</ol></details>;
}
function CandidateDetail({data,selected,edit,select,evidenceEdit}: {data:CandidateLedgerData; selected:Candidate;
  edit:(edit:Edit)=>void; select:(id:string)=>void; evidenceEdit:(edit:EvidenceEdit)=>void}) {
  const own = <T extends {candidate_id:string; resolved_id?:string}>(rows:T[]) => rows.filter(row=>belongs(row,selected));
  const aliases=own(data.aliases), constructs=own(data.constructs), batches=own(data.batches);
  const proposals=own(data.proposals).filter(p=>p.status==="pending"), measures=own(data.measurements).filter(r=>r.attribution_status!=="excluded");
  const excluded=own(data.measurements).filter(r=>r.attribution_status==="excluded");
  const button=(op:Action)=><button type="button" className="quiet" onClick={()=>edit({op,candidate:selected})}>{actionNames[op]}</button>;
  const old = selected.id!==selected.resolved_id;
  const candidateLink=(id:string)=><button type="button" className="link" key={id} onClick={()=>select(id)}>{data.candidates.find(c=>c.id===id)?.name ?? id} · {id}</button>;
  return <section className="candidate-details" aria-label="Candidate record">
    <CandidateSummary candidate={selected}/>
    {selected.parent_ids.length>0 && <p>Parents · {selected.parent_ids.map(candidateLink)}</p>}
    {old ? <div className="warning">Merged into {candidateLink(selected.resolved_id)} {button("split")}</div> :
      <div className="candidate-actions">{button("change_status")}{data.candidates.some(c=>c.id===c.resolved_id && c.id!==selected.id) && button("merge")}</div>}
    <section><div className="candidate-heading"><h3>Aliases</h3>{!old && button("add_alias")}</div>
      {aliases.length ? <ul>{aliases.map(a=><li key={a.id}><strong>{a.name}</strong> · {a.source} · <time dateTime={a.recorded_at}>{new Date(a.recorded_at).toLocaleDateString()}</time></li>)}</ul> : <p className="muted">No aliases recorded.</p>}
      {data.alias_conflicts.filter(conflict=>conflict.candidate_ids.includes(selected.resolved_id)).map(conflict=>
        <p className="warning" key={conflict.name}>Shared alias · {conflict.name} · {conflict.candidate_ids.map(candidateLink)}</p>)}
    </section>
    <section><div className="candidate-heading"><h3>Constructs</h3>{!old && button("register_construct")}</div>
      {constructs.length===0 && <p className="muted">No constructs recorded.</p>}
      {constructs.map(c=><details key={c.id} className="candidate-card"><summary><strong>{c.format}</strong> · {Object.keys(c.chains).join(", ")} · <code>{c.id}</code></summary>
        <dl><dt>Sequence hash</dt><dd><code>{c.sequence_hash}</code></dd>
          {Object.entries(c.chains).map(([chain,seq])=><div className="candidate-pair" key={chain}><dt>Chain {chain}</dt><dd><code>{seq}</code></dd></div>)}
          {Object.entries(c.variable_regions).map(([chain,seq])=><div className="candidate-pair" key={chain}><dt>Region {chain}</dt><dd><code>{seq}</code></dd></div>)}
          {c.parent_ids.length>0 && <><dt>Parents</dt><dd>{c.parent_ids.map(candidateLink)}</dd></>}
          {c.material_version_id && <><dt>Source</dt><dd><EvidenceSource data={data} row={c}/></dd></>}
          {c.override_reason && <><dt>Identity override</dt><dd>{c.override_reason}</dd></>}
        </dl>
        {c.differences.map(d=><div key={d.parent_id+"-"+d.construct_id}><p>Compared with {candidateLink(d.parent_id)} · <code>{d.construct_id}</code></p>
          {d.changes?.length ? <ul aria-label="Variable region differences">{d.changes.map((v,i)=><li key={i}>{v.region}, parent position {v.start} · {v.previous || "∅"} → {v.replacement || "∅"}</li>)}</ul> :
            <p>{d.changes ? "Declared variable regions match." : "Variable regions unavailable for comparison."}</p>}</div>)}
        {data.sequence_conflicts.filter(x=>x.construct_ids.includes(c.id)).map(x=><p key={x.sequence_hash} className="warning">Matching construct sequences · {x.candidate_ids.map(candidateLink)}</p>)}
        <ConstructChecks key={selected.id+"-"+data.revision} construct={c} revision={data.revision}/>
      </details>)}
    </section>
    <section><div className="candidate-heading"><h3>Batches</h3>{!old && button("register_batch")}</div>
      {batches.length===0 && <p className="muted">No batches recorded.</p>}
      {batches.map(b=><article className="candidate-card" key={b.id}><h4>{b.name}</h4><dl>
        <dt>Batch ID</dt><dd><code>{b.id}</code></dd><dt>Construct</dt><dd>{b.construct_id ?? "Unknown"}</dd>
        <dt>Prepared</dt><dd>{b.prepared_on || "Unknown"}</dd><dt>Expression host</dt><dd>{b.host || "Unknown"}</dd>
        <dt>Supplier</dt><dd>{b.supplier || "Unknown"}</dd>
        <dt>Material</dt><dd><EvidenceSource row={b} data={data}/></dd></dl></article>)}</section>
    <section><div className="candidate-heading"><h3>Measurements</h3>{!old && button("record_measurement")}</div>
      {measures.length===0 && <p className="muted">No measurements recorded.</p>}
      {measures.map(row=><MeasuredValue key={row.id} row={row} data={data} evidenceEdit={old?undefined:evidenceEdit} action={old || row.import_id ? undefined :
        ()=>edit({op:"attribute_measurement",candidate:selected,measurement:row})}/>)}</section>
    {excluded.length>0 && <details><summary>Excluded measurements ({excluded.length})</summary>
      {excluded.map(row=><MeasuredValue key={row.id} row={row} data={data}/>)}</details>}
    {proposals.length>0 && <section aria-label="Pending proposals"><h3>Proposed measurements</h3>
      {proposals.map(p=><div key={p.id}><MeasuredValue row={p} data={data}/>
        {!old && <button className="quiet" onClick={()=>edit({op:"confirm_proposal",candidate:selected,proposal:p})}>Confirm proposal</button>}</div>)}</section>}
    <DecisionHistory data={data} selected={selected}/>
  </section>;
}

export function CandidateLedger({projectName}: {projectName:string}) {
  const [data,setData] = useState<CandidateLedgerData>();
  const [loadError,setLoadError] = useState("");
  const [edit,setEdit] = useState<Edit>();
  const [evidenceEdit,setEvidenceEdit] = useState<EvidenceEdit>();
  const [receipt,setReceipt] = useState<ImportResult>();
  const [query,setQuery] = useState("");
  const [showHistorical,setHistorical] = useState(false);
  const [selected,setSelected] = useState(()=>new URL(location.href).searchParams.get("candidate") ?? "");
  const [version,setVersion] = useState(0);
  useEffect(()=>{
    const abort = new AbortController();
    request<CandidateLedgerData>("/api/candidates",undefined,abort.signal).then(result=>{
      if (!abort.signal.aborted) {
        setData(result); setLoadError("");
        const saved = new URL(location.href).searchParams.get("candidate");
        if (result.candidates.some(c=>c.id===saved && c.id!==c.resolved_id)) setHistorical(true);
      }
    }).catch(e=>{if(!abort.signal.aborted) setLoadError(errorMessage(e));});
    return ()=>abort.abort();
  },[version]);
  useEffect(()=>{
    if (!data || !location.hash.startsWith("#measurement-")) return;
    const element=document.getElementById(location.hash.slice(1));
    if (!element) return;
    const disclosure=element.closest("details");
    if(disclosure) disclosure.open=true;
    element.scrollIntoView({block:"center"});
  },[data,selected]);
  function select(id:string) {
    setSelected(id); setQuery("");
    if (data?.candidates.some(c=>c.id===id && c.resolved_id!==id)) setHistorical(true);
    const url = new URL(location.href); url.searchParams.set("candidate",id); url.hash="";
    history.replaceState(null,"",url);
  }
  const term=query.trim().toLowerCase();
  const rows=data?.candidates.filter(c=>(showHistorical || c.id===c.resolved_id) &&
    (!term || [c.name,c.id,...data.aliases.filter(a=>belongs(a,c)).map(a=>a.name)].some(v=>v.toLowerCase().includes(term)))) ?? [];
  const candidate=rows.find(c=>c.id===selected) ?? rows[0];
  function reload() {setData(undefined); setLoadError(""); setVersion(v=>v+1);}
  return <main id="workspace" className="candidate-ledger" tabIndex={-1}>
    <header className="candidate-heading"><div><h1>Candidate ledger</h1><p className="muted">{projectName}</p></div>
      {data && <div className="candidate-actions"><button className="quiet" onClick={reload}>Refresh ledger</button>
        <button className="quiet" onClick={()=>{setReceipt(undefined);setEvidenceEdit({kind:"import"});}}>Import measurements</button>
        <button className="primary" onClick={()=>setEdit({op:"register_candidate"})}>Register candidate</button></div>}</header>
    {loadError && <p className="warning" role="alert">{loadError} <button className="quiet" onClick={reload}>Reload ledger</button></p>}
    {!data && !loadError && <p role="status">Loading ledger…</p>}
    {receipt && <div className="import-receipt" role="status"><strong>{receipt.accepted} accepted · {receipt.rejected.length} rejected</strong>
      <Rejections rows={receipt.rejected}/></div>}
    {data && <ImportHistory data={data} review={batch=>setEvidenceEdit({kind:"review",batch})}/>}
    {data && (data.candidates.length===0 ? <p className="empty-note">No candidates registered in this project.</p> : <div className="candidate-layout">
      <aside aria-label="Candidates" className="candidate-index">
        <label>Find candidates<input type="search" value={query} onChange={e=>setQuery(e.target.value)} placeholder="Name, alias or ID"/></label>
        {data.candidates.some(c=>c.id!==c.resolved_id) && <label className="checkbox"><input type="checkbox" checked={showHistorical} onChange={e=>setHistorical(e.target.checked)}/>Show merged identities</label>}
        {!rows.length && <p className="muted">No matches.</p>}
        {rows.map(c=><button type="button" key={c.id} aria-current={candidate?.id===c.id?"true":undefined} onClick={()=>select(c.id)}>
          <strong>{c.name}</strong><small>{c.id===c.resolved_id ? statusNames[c.status] : "Merged"} · {c.id.slice(-8)}</small></button>)}
      </aside>
      {candidate && <CandidateDetail data={data} selected={candidate} edit={setEdit} select={select} evidenceEdit={setEvidenceEdit}/>}
    </div>)}
    {evidenceEdit && data && <MeasurementEditor data={data} edit={evidenceEdit} close={()=>setEvidenceEdit(undefined)}
      saved={(next,result)=>{setData(next);setReceipt(result);}}
      reload={async()=>setData(await request<CandidateLedgerData>("/api/candidates"))}/>}
    {edit && data && <CandidateEditor data={data} edit={edit} close={()=>setEdit(undefined)} saved={(next,id)=>{
      setData(next); setEdit(undefined); if(id) {setQuery(""); select(id);}
    }} reload={async()=>{setData(await request<CandidateLedgerData>("/api/candidates"));}}/>}
  </main>;
}
