import { useState, type FormEvent } from "react";
import { Dialog } from "./Dialog";
import { errorMessage, request } from "./api";
import { actionNames, belongs, kindNames, statusNames, type Candidate, type CandidateLedgerData, type Edit } from "./candidateTypes";

type Sequence = {label:string; sequence:string};
function SequenceRows({title, rows, update}: {title:string; rows:Sequence[]; update:(rows:Sequence[])=>void}) {
  function change(index:number, key:keyof Sequence, value:string) {
    update(rows.map((row,n) => index === n ? {...row, [key]:value} : row));
  }
  return <fieldset><legend>{title}</legend>
    {rows.map((row,index) => <div className="candidate-chain" key={index}>
      <label>Label<input value={row.label} required onChange={e=>change(index,"label",e.target.value)}/></label>
      <label>Amino acid sequence<textarea value={row.sequence} rows={2} required
        onChange={e=>change(index,"sequence",e.target.value)}/></label>
      <button type="button" className="quiet" onClick={()=>update(rows.filter((_,n)=>n!==index))}>Remove</button>
    </div>)}
    <button type="button" className="quiet" onClick={()=>update([...rows,{label:"",sequence:""}])}>Add {title === "Chains" ? "chain" : "variable region"}</button>
  </fieldset>;
}
function sequenceMap(rows:Sequence[]):Record<string,string> {
  const result:Record<string,string> = Object.create(null);
  for (const row of rows) {
    const key = row.label.trim();
    if (!key || Object.hasOwn(result,key)) throw new Error("Give each sequence a distinct label.");
    result[key] = row.sequence.trim();
  }
  return result;
}
function CandidateOptions({rows}: {rows:Candidate[]}) {
  return <>{rows.map(c=><option key={c.id} value={c.id}>{c.name} · {c.id}</option>)}</>;
}
function SourcePicker({data, materialOnly=false, optional=false, change}: {
  data:CandidateLedgerData; materialOnly?:boolean; optional?:boolean; change?:(value:string)=>void;
}) {
  const available = data.sources.materials.some(m=>m.content_available) || !materialOnly && data.sources.runs.length>0;
  return <><label>{materialOnly ? "Material version" : "Evidence source"}<select aria-label={materialOnly ? "Material version" : "Evidence source"} name="source_ref" required={!optional} defaultValue="" onChange={e=>change?.(e.target.value)}>
    <option value="">{optional ? "Unknown material version" : "Select a recorded source"}</option>
    <optgroup label="Material versions">{data.sources.materials.map(m=>
      <option key={m.id} value={"material:"+m.id} disabled={!m.content_available}>{m.name} · v{m.version} · {m.status} · {m.id}</option>)}</optgroup>
    {!materialOnly && <optgroup label="Runs">{data.sources.runs.map(r=>
      <option key={r.id} value={"run:"+r.id}>Run {r.id} · {r.values.map(v=>v.name).join(", ")}</option>)}</optgroup>}
  </select></label>{!available && !optional && <p>A source is required. <a href="?view=materials">Register a project material</a> before recording this entry.</p>}</>;
}
export function CandidateEditor({edit, data, close, saved, reload}: {
  edit:Edit; data:CandidateLedgerData; close:()=>void;
  saved:(next:CandidateLedgerData, id?:string)=>void; reload:()=>Promise<void>;
}) {
  const {op,candidate,measurement,proposal} = edit;
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [chains,setChains] = useState<Sequence[]>([{label:"H",sequence:""}]);
  const [regions,setRegions] = useState<Sequence[]>([]);
  const usable = data.candidates.filter(c=>c.id===c.resolved_id);
  const [selected,setSelected] = useState(candidate?.resolved_id ?? "");
  const [construct,setConstruct] = useState(measurement?.construct_id ?? "");
  const [batch,setBatch] = useState(measurement?.batch_id ?? "");
  const [parents,setParents] = useState<string[]>([]);
  const [source,setSource] = useState("");
  const [runValueName,setRunValueName] = useState("");
  const run = data.sources.runs.find(r => "run:"+r.id === source);
  const runValue = run?.values.find(v => v.name === runValueName);
  const target = usable.find(c=>c.id===selected);
  const constructs = data.constructs.filter(row=>target && belongs(row,target));
  const batches = data.batches.filter(row=>target && belongs(row,target) && (!construct || row.construct_id===construct));
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true); setError("");
    try {
      const form = new FormData(event.currentTarget);
      const command:Record<string,unknown> = Object.fromEntries(form);
      command.op = op;
      command.prior_revision = data.revision;
      if (candidate) command.candidate_id = candidate.id;
      if (op === "confirm_proposal") { delete command.candidate_id; command.proposal_id = proposal?.id; }
      if (op === "attribute_measurement") {
        command.candidate_id = selected; command.measurement_id = measurement?.id;
      }
      if (op === "register_construct") {
        if (!chains.length) throw new Error("Enter at least one chain.");
        command.chains = sequenceMap(chains); command.variable_regions = sequenceMap(regions);
        command.parent_ids = parents;
      }
      if (op === "register_candidate" && parents.length) command.parent_ids = parents;
      if (op === "record_measurement") {
        if (run && !runValue) throw new Error("Select a recorded run value.");
        command.value = runValue?.value ?? Number(form.get("value"));
        if (runValue) {command.unit=runValue.unit || "unknown"; command.locator=runValue.name;}
      }
      const sourceRef = form.get("source_ref");
      if (typeof sourceRef === "string") {
        delete command.source_ref;
        if (sourceRef) {
          const divider = sourceRef.indexOf(":");
          command[sourceRef.slice(0,divider) === "material" ? "material_version_id" : "run_id"] = sourceRef.slice(divider+1);
        }
      }
      for (const field of ["override_reason","variant_name","construct_id","batch_id","host","supplier","prepared_on","conditions"]) {
        if (command[field] === "") delete command[field];
      }
      const next = await request<CandidateLedgerData>("/api/candidates",command);
      const created = next.candidates.find(row => !data.candidates.some(c=>c.id===row.id));
      saved(next, created?.id ?? (op==="merge" ? String(command.target_id) : op==="split" ? candidate?.id : selected));
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  }
  const reason = op==="merge" || op==="split" || op==="change_status" || op==="attribute_measurement";
  const parentPicker = usable.filter(c => c.id !== candidate?.id);
  return <Dialog id="candidate-editor" title={actionNames[op]} close={() => {if(!busy) close();}} closeLabel="Close editor">
    <form className="project-form candidate-form" onSubmit={submit}>
      {candidate && <p>{candidate.name} · <code>{candidate.id}</code></p>}
      {(op==="register_candidate" || op==="add_alias") && <>
        <label>{op==="register_candidate" ? "Candidate name" : "Alias"}<input name="name" required/></label>
        <label>{op==="register_candidate" ? "Creation source" : "Alias source"}<input name="source" required/></label>
      </>}
      {op==="change_status" && <label>New status<select aria-label="New status" name="status" defaultValue="" required><option value="">Select status</option>
        {Object.entries(statusNames).filter(([s])=>s!==candidate?.status).map(([s,label])=><option key={s} value={s}>{label}</option>)}</select></label>}
      {op==="merge" && <label>Merge into<select aria-label="Merge into" name="target_id" defaultValue="" required><option value="">Select surviving candidate</option>
        <CandidateOptions rows={usable.filter(c=>c.id!==candidate?.id)}/></select></label>}
      {op==="split" && <p>This restores the selected historical candidate as a separate identity.</p>}
      {op==="register_construct" && <>
        <label>Molecular format<input name="format" required placeholder="e.g. IgG or Fab"/></label>
        <SequenceRows title="Chains" rows={chains} update={setChains}/>
        <SequenceRows title="Variable regions" rows={regions} update={setRegions}/>
        <SourcePicker data={data} materialOnly optional/>
        <label>Variant name (when the variable region changes)<input name="variant_name"/></label>
        <label>Reason to override the default identity (optional)<input name="override_reason"/></label>
      </>}
      {(op==="register_construct" || op==="register_candidate") && parentPicker.length > 0 && <details>
        <summary>Parent candidates</summary>{parentPicker.map(c=><label key={c.id} className="checkbox">
          <input type="checkbox" checked={parents.includes(c.id)} onChange={e=>setParents(e.target.checked ? [...parents,c.id] : parents.filter(p=>p!==c.id))}/>
          {c.name} · {c.id}</label>)}</details>}
      {op==="attribute_measurement" && <label>Candidate<select aria-label="Candidate" value={selected} onChange={e=>{
        setSelected(e.target.value); setConstruct(""); setBatch("");
      }}><CandidateOptions rows={usable}/></select></label>}
      {(op==="register_batch" || op==="record_measurement" || op==="attribute_measurement") && <label>Construct<select
        aria-label="Construct" name="construct_id" value={construct} onChange={e=>{setConstruct(e.target.value); setBatch("");}}>
        <option value="">Unknown construct</option>{constructs.map(c=><option key={c.id} value={c.id}>{c.format} · {c.id}</option>)}</select></label>}
      {op==="register_batch" && <>
        <label>Batch name<input name="name" required/></label><label>Expression host (if known)<input name="host"/></label>
        <label>Preparation date (if known)<input name="prepared_on" type="date"/></label>
        <label>Supplier (if known)<input name="supplier"/></label><SourcePicker data={data} materialOnly/>
      </>}
      {(op==="record_measurement" || op==="attribute_measurement") && <label>Batch<select aria-label="Batch" name="batch_id" value={batch}
        onChange={e=>{const row = data.batches.find(b=>b.id===e.target.value); setBatch(e.target.value); if(row?.construct_id) setConstruct(row.construct_id);}}>
        <option value="">Unknown batch</option>{batches.map(b=><option key={b.id} value={b.id}>{b.name} · {b.id}</option>)}</select></label>}
      {op==="record_measurement" && <>
        <label>Property<input name="property_name" required/></label>
        <label>Result type<select aria-label="Result type" name="kind" defaultValue="measured">{Object.entries(kindNames).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
        <SourcePicker data={data} change={s=>{setSource(s);setRunValueName("");}}/>
        {run ? <label>Recorded run value<select aria-label="Recorded run value" required value={runValueName} onChange={e=>setRunValueName(e.target.value)}>
          <option value="">Select a recorded value</option>{run.values.map(v=><option key={v.name} value={v.name}>{v.name} · {v.value} {v.unit || "unit unknown"}</option>)}</select></label>
          : <><label>Value<input name="value" type="number" step="any" required/></label>
            <label>Unit<input name="unit" required/></label>
            <label>Source location<input name="locator" required placeholder="e.g. Sheet 1!B4"/></label></>}
        <label>Method<input name="method" required/></label>
        <label>Measurement conditions (if known)<input name="conditions"/></label>
      </>}
      {op==="confirm_proposal" && proposal && <p>Record {proposal.property_name} · {proposal.value} {proposal.unit} with source location {proposal.locator}?</p>}
      {reason && <label>Reason<textarea name="reason" rows={2} required/></label>}
      {error && <div role="alert" className="warning">{error} <button type="button" className="quiet" onClick={()=>void reload().then(close).catch(e=>setError(errorMessage(e)))}>Discard draft and reload</button></div>}
      <div className="actions"><button type="button" className="quiet" onClick={close} disabled={busy}>Cancel</button>
        <button className="primary" disabled={busy}>{actionNames[op]}</button></div>
    </form></Dialog>;
}
