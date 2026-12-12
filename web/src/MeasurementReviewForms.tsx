import {useState} from "react";
import type {CandidateLedgerData, MeasuredImport, Measurement} from "./candidateTypes";
import {AttributionFields, MaterialSelect, readAttribution, textField} from "./MeasuredSourceForms";
import {MeasuredEvidence} from "./MeasuredEvidence";

function AttributionDecision({row,data}:{row:Measurement;data:CandidateLedgerData}) {
  const [action,setAction] = useState(row.attribution_status==="pending"?"confirm":"");
  const prefix=row.id+"_";
  const candidate = data.candidates.find(c=>c.id===row.candidate_id);
  return <fieldset><legend>{row.property_name} · {row.value} {row.unit}</legend>
    <p>{candidate?.name ?? row.candidate_id} · {row.locator}</p>
    <MeasuredEvidence row={row}/>
    <input type="hidden" name="review_row" value={row.id}/>
    <label>Decision<select name={prefix+"action"} value={action} onChange={e=>setAction(e.target.value)}>
      <option value="">Leave unchanged</option>
      {row.attribution_status==="pending" && <option value="confirm">Confirm attribution</option>}
      <option value="correct">Correct attribution</option><option value="exclude">Exclude row</option>
    </select></label>
    {action==="correct" && <AttributionFields data={data} prefix={prefix} candidateId={row.candidate_id}
      constructId={row.construct_id} batchId={row.batch_id} propertyName={row.property_name}/>}
    {(action==="correct" || action==="exclude") && <label>Reason<textarea name={prefix+"reason"} required rows={2}/></label>}
  </fieldset>;
}

export function AttributionReviewForm({batch,data}:{batch:MeasuredImport;data:CandidateLedgerData}) {
  const rows = data.measurements.filter(r=>batch.measurement_ids.includes(r.id) && r.attribution_status!=="excluded");
  const material = data.sources.materials.find(m=>m.id===batch.material_version_id);
  return <><p>{material?.name ?? batch.material_version_id} · {rows.length} reviewable {rows.length===1?"row":"rows"}</p>
    {rows.map(row=><AttributionDecision key={row.id} row={row} data={data}/>)}</>;
}

export function readReview(form:FormData,importId:string,rows:Measurement[]) {
  const originals = new Map(rows.map(row=>[row.id,row]));
  const decisions = form.getAll("review_row").flatMap(id=>{
    const prefix=id+"_";
    const action=textField(form,prefix+"action");
    if (!action) return [];
    let correction = {};
    if (action==="correct") {
      const row = originals.get(String(id));
      if (!row) throw new Error("This measurement changed. Reload before reviewing.");
      const fields = readAttribution(form,prefix);
      const sameOwner = fields.candidate_id===row.candidate_id;
      const sameLocation = sameOwner && fields.construct_id===(row.construct_id ?? undefined)
        && fields.batch_id===(row.batch_id ?? undefined);
      correction = sameLocation ? {property_name:fields.property_name} :
        {...fields,candidate_id:sameOwner ? row.resolved_id : fields.candidate_id};
    }
    return [{measurement_id:id,action,...correction,
      ...(action==="exclude" || action==="correct" ? {reason:textField(form,prefix+"reason")} : {})}];
  });
  if (!decisions.length) throw new Error("Select a decision for at least one row.");
  return {op:"review_attribution",import_id:importId,decisions};
}

export function ComparisonForm({row,data,recompute}:{
  row:Measurement;data:CandidateLedgerData;recompute:boolean;
}) {
  const [runId,setRunId] = useState("");
  const run = data.sources.runs.find(r=>r.id===runId);
  const comparisons = data.measurements.filter(other=>other.can_check_evidence && other.id!==row.id
    && other.resolved_id===row.resolved_id);
  return <>
    <p>{row.property_name} · {row.value} {row.unit} · {row.method}</p>
    {recompute ? <>
      <MaterialSelect label="Registered raw data" data={data} name="raw_material_version_id"
        filter={m=>m.kind==="experimental_data" && m.id!==row.material_version_id}/>
      <label>Recalculation run<select name="run_id" required value={runId} onChange={e=>setRunId(e.target.value)}>
        <option value="">Select recorded run</option>{data.sources.runs.map(r=>
          <option value={r.id} key={r.id}>{r.id} · {r.values.map(v=>v.name).join(", ")}</option>)}
      </select></label>
      <label>Recorded run value<select name="value_name" required key={runId} defaultValue="">
        <option value="">Select named value</option>
        {run?.values.map(v=><option key={v.name} value={v.name}>{v.name} · {v.value} {v.unit ?? ""}</option>)}</select></label>
    </> : <>
      <label>Independent measurement<select name="other_measurement_id" required defaultValue="">
        <option value="">Select measurement</option>
        {comparisons.map(m=><option key={m.id} value={m.id}>{m.property_name} · {m.value} {m.unit} · {m.method} · {m.id}</option>)}
      </select></label>
      <label>Basis for orthogonal methods (if applicable)<input name="orthogonal_reason"/></label>
    </>}
    <div className="measurement-pair"><label>Absolute tolerance<input name="tolerance" type="number" step="any" min="0" required/></label>
      <label>Tolerance unit<input name="tolerance_unit" defaultValue={row.unit} required/></label></div>
  </>;
}

export function readComparison(form:FormData,measurementId:string,recompute:boolean) {
  const tolerance={tolerance:Number(form.get("tolerance")),tolerance_unit:textField(form,"tolerance_unit")};
  if(recompute) return {op:"link_recalculation",measurement_id:measurementId,...tolerance,
    raw_material_version_id:textField(form,"raw_material_version_id"),
    run_id:textField(form,"run_id"),value_name:textField(form,"value_name")};
  return {op:"check_agreement",measurement_id:measurementId,...tolerance,
    other_measurement_id:textField(form,"other_measurement_id"),
    orthogonal_reason:textField(form,"orthogonal_reason") || undefined};
}
