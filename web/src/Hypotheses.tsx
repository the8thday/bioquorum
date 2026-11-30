import { useState } from "react";
import { errorMessage, request } from "./api";
import { Dialog } from "./Dialog";
import { useProjectRead } from "./useProjectRead";

type Evidence = {id:string; label:string; type:string; details:Record<string,unknown>};
type Candidate = {key:string; title:string; rank:number|null; status:"active"|"withdrawn";
  prediction:string; support:string[]; counterevidence:string[]; strongest_counterargument:string;
  missing_observation:string; demote_if:string};
type Draft = {question:string; cutoff:string; decision_revision:string|null; hypotheses:Candidate[];
  reason:string; next_observation:string; revealed:string[]; stop_reason:string|null; max_rounds:number;
  suggestion_call_id?:string|null};
export type Revision = Draft & {id:string; round:number; evidence:Evidence[]};
type Ranking = {id:string; history:Revision[]};
type Index = {cutoff:string; evidence:Evidence[]; records:Ranking[]; model_assistance_enabled:boolean};

const fields = [
  ["title","Explanation"], ["prediction","Testable prediction"],
  ["strongest_counterargument","Strongest counterargument"], ["missing_observation","Missing observation"],
  ["demote_if","Result that would lower its rank"],
] as const;
const stops:Record<string,string> = {round_limit:"Round limit reached", budget:"Budget exhausted",
  no_discriminating_observation:"No discriminating observation", needs_samples:"New samples required", researcher:"Researcher stopped"};
function blank(n:number):Candidate {
  return {key:"explanation"+n,title:"",rank:n,status:"active",prediction:"",support:[],counterevidence:[],
    strongest_counterargument:"",missing_observation:"",demote_if:""};
}

function Sources({items, ids}:{items:Evidence[]; ids:string[]}) {
  return <>{ids.map(id=>{
    const source=items.find(s=>s.id===id);
    return source && <details key={id}><summary>{source.label}</summary>
      <small>{source.type} · {id}</small><pre>{JSON.stringify(source.details,null,2)}</pre></details>;
  })}</>;
}

export function RankingView({revision:r}:{revision:Revision}) {
  return <div className="hypothesis-version">
    <p>{r.reason}</p><small>Evidence cutoff · {r.cutoff}</small>
    {r.decision_revision && <Sources items={r.evidence} ids={[r.decision_revision]}/>}
    {r.revealed.length>0 && <section><h5>Newly revealed</h5><Sources items={r.evidence} ids={r.revealed}/></section>}
    {r.hypotheses.map(h=><section key={h.key}><h5>{h.status==="withdrawn"?"Withdrawn":`Rank ${h.rank}`} · {h.title}</h5>
      <dl>{fields.slice(1).map(([field,label])=><div key={field}><dt>{label}</dt><dd>{h[field]}</dd></div>)}</dl>
      {!!h.support.length && <><strong>Supporting evidence</strong><Sources items={r.evidence} ids={h.support}/></>}
      {!!h.counterevidence.length && <><strong>Counterevidence</strong><Sources items={r.evidence} ids={h.counterevidence}/></>}
    </section>)}
    <p><strong>Next observation</strong> · {r.next_observation}</p>
    {r.stop_reason && <p>Stopped · {stops[r.stop_reason]}</p>}
  </div>;
}

function SelectEvidence({label,items,ids,change}:{label:string;items:Evidence[];ids:string[];change:(ids:string[])=>void}) {
  return <details><summary>{label} ({ids.length})</summary><fieldset className="decision-basis"><legend>{label}</legend>
    {items.map(s=><label key={s.id}><input type="checkbox" checked={ids.includes(s.id)}
      onChange={e=>change(e.target.checked?[...ids,s.id]:ids.filter(id=>id!==s.id))}/>
      <span>{s.label} <small>· {s.id.slice(-7)}</small></span></label>)}
    {!items.length && <p>No eligible evidence in this window.</p>}
  </fieldset></details>;
}

function Editor({base,index,record,close,saved}:{base:string;index:Index;record?:Ranking;close:()=>void;saved:()=>void}) {
  const prior=record?.history.at(-1);
  const older=useProjectRead<Index>(prior ? base+"?cutoff="+encodeURIComponent(prior.id) : "");
  const newSources=index.evidence.filter(s=>older.value && !older.value.evidence.some(v=>v.id===s.id)
    && !/^(decision_|claim_)/.test(s.type));
  const [draft,setDraft]=useState<Draft>(()=>({
    cutoff:index.cutoff,question:prior?.question ?? "",reason:"",next_observation:prior?.next_observation ?? "",
    decision_revision:prior?.decision_revision ?? null, revealed:[],max_rounds:prior?.max_rounds ?? 3,
    stop_reason:null,hypotheses:prior?.hypotheses ?? [blank(1),blank(2)],
  }));
  const [busy,setBusy]=useState(false), [error,setError]=useState("");
  const [suggested,setSuggested]=useState("");
  const change=(patch:Partial<Draft>)=>setDraft(prev=>({...prev,...patch}));
  const edit=(i:number,patch:Partial<Candidate>)=>change({hypotheses:draft.hypotheses.map((h,j)=>i===j?{...h,...patch}:h)});
  async function save() {
    setBusy(true);setError("");
    try {
      const hypotheses=[...draft.hypotheses].sort((a,b)=>(a.rank ?? 99)-(b.rank ?? 99));
      await request(record?base+"/"+record.id+"/revise":base,{...draft,hypotheses,prior_revision:prior?.id ?? null});
      saved();
    } catch(e){setError(errorMessage(e));} finally {setBusy(false);}
  }
  async function suggest() {
    setBusy(true);setError("");
    try {
      const ids=prior ? draft.revealed : [...new Set(draft.hypotheses.flatMap(h=>[...h.support,...h.counterevidence]))];
      const res=await request<{suggestion:Pick<Draft,"hypotheses"|"reason"|"next_observation"|"stop_reason">;model:string;suggestion_call_id:string}>(
        base+"/suggest",{question:draft.question,cutoff:draft.cutoff,evidence_ids:ids,
          hypothesis_id:record?.id,prior_revision:prior?.id});
      change({...res.suggestion,suggestion_call_id:res.suggestion_call_id});
      setSuggested(res.model);
    } catch(e){setError(errorMessage(e));} finally {setBusy(false);}
  }
  return <Dialog id="hypothesis-editor" title={prior?"Revise predictions":"Record predictions"} closeLabel="Close editor" close={close}>
    <form onSubmit={e=>{e.preventDefault();void save();}}><fieldset disabled={busy}>
      <label>Research decision or question<textarea required maxLength={2000} readOnly={!!prior}
        value={draft.question} onChange={e=>change({question:e.target.value})}/></label>
      <label>Linked decision<select disabled={!!prior} value={draft.decision_revision ?? ""} onChange={e=>change({decision_revision:e.target.value||null})}>
        <option value="">Independent question</option>{index.evidence.filter(s=>s.type.startsWith("decision_")).map(s=>
          <option key={s.id} value={s.id}>{s.label} · {s.id.slice(-7)}</option>)}</select></label>
      <label>Maximum rounds<input required type="number" min={1} max={12} disabled={!!prior} value={draft.max_rounds}
        onChange={e=>change({max_rounds:Number(e.target.value)})}/></label>
      {prior && <SelectEvidence label="Newly revealed observations" items={newSources} ids={draft.revealed} change={revealed=>change({revealed})}/>}
      {older.error && <p role="alert">{older.error}</p>}
      {draft.hypotheses.map((h,i)=><fieldset key={h.key} className="hypothesis-candidate"><legend>Candidate {i+1}</legend>
        {fields.map(([field,label])=><label key={field}>{label}<textarea required maxLength={2000} rows={1} value={h[field]}
          onChange={e=>edit(i,{[field]:e.target.value})}/></label>)}
        <label>Rank<input type="number" required={h.status==="active"} disabled={h.status==="withdrawn"} min={1} max={8} value={h.rank ?? ""}
          onChange={e=>edit(i,{rank:Number(e.target.value) || null})}/></label>
        {prior && <label>Status<select value={h.status} onChange={e=>edit(i,{status:e.target.value as Candidate["status"]})}>
          <option value="active">Active</option><option value="withdrawn">Withdrawn</option></select></label>}
        <SelectEvidence label="Supporting evidence" items={index.evidence} ids={h.support} change={support=>edit(i,{support})}/>
        <SelectEvidence label="Counterevidence" items={index.evidence} ids={h.counterevidence} change={counterevidence=>edit(i,{counterevidence})}/>
      </fieldset>)}
      {draft.hypotheses.length<8 && <button type="button" className="quiet" onClick={()=>{
        let n=draft.hypotheses.length+1;while(draft.hypotheses.some(h=>h.key==="explanation"+n))n++;
        change({hypotheses:[...draft.hypotheses,{...blank(n),rank:draft.hypotheses.filter(h=>h.status==="active").length+1}]});
      }}>Add explanation</button>}
      <label>Reason for ranking<textarea required value={draft.reason} maxLength={2000} onChange={e=>change({reason:e.target.value})}/></label>
      <label>Next observation<textarea required value={draft.next_observation} maxLength={2000} onChange={e=>change({next_observation:e.target.value})}/></label>
      <label>Stop condition<select value={draft.stop_reason ?? ""} onChange={e=>change({stop_reason:e.target.value||null})}>
        <option value="">Continue</option>{Object.entries(stops).map(([key,label])=><option value={key} key={key}>{label}</option>)}</select></label>
      {index.model_assistance_enabled && <button type="button" className="quiet" disabled={!draft.question.trim()}
        onClick={()=>void suggest()}>Draft ranking with model</button>}
      {suggested && <p role="status">Model draft from {suggested}. Review before saving.</p>}
      {error && <p role="alert">{error}</p>}
      <div className="actions"><button className="quiet" type="button" onClick={close}>Cancel</button>
        <button className="primary" type="submit">Save ranking</button></div>
    </fieldset></form>
  </Dialog>;
}

export function Hypotheses({program,editable}:{program:string;editable:boolean}) {
  const base=program+"/hypotheses";
  const [revision,setRevision]=useState(0);
  const {value,error}=useProjectRead<Index>(base,revision);
  const [edit,setEdit]=useState<"new"|Ranking>();
  return <section aria-label="Competing hypotheses"><div className="material-heading"><h3>Competing hypotheses</h3>
    {editable && value && <button className="quiet" onClick={()=>setEdit("new")}>Record predictions</button>}</div>
    {error && <p role="alert">{error}</p>}
    <button className="quiet" onClick={()=>setRevision(v=>v+1)}>Refresh evidence</button>
    {value?.records.map(row=>{const current=row.history.at(-1)!;return <article key={row.id} className="program-decision">
      <h4>{current.question}</h4>{row.history.map(r=><details key={r.id}><summary>Round {r.round} · {r.reason}</summary>
        <RankingView revision={r}/></details>)}
      {editable && !current.stop_reason && <button className="quiet" onClick={()=>setEdit(row)}>Revise predictions</button>}
    </article>;})}
    {edit && value && <Editor key={edit==="new"?"new":edit.id} base={base} index={value} record={edit==="new"?undefined:edit}
      close={()=>setEdit(undefined)} saved={()=>{setEdit(undefined);setRevision(v=>v+1);}}/>}
  </section>;
}
