import {useState} from "react";
import type {CandidateLedgerData} from "./candidateTypes";

export const textField = (form:FormData,key:string) => String(form.get(key) ?? "").trim();
const mappingFields = ["candidate","property","value","unit","method","conditions","construct","batch"] as const;
const constantFields = ["property","unit","method","conditions"];
const requiredFields = ["candidate","property","value","unit","method"];
const title = (s:string)=>s[0].toUpperCase()+s.slice(1);

export function readMapping(form:FormData) {
  const columns:Record<string,string> = {};
  const defaults:Record<string,string> = {};
  for (const field of mappingFields) {
    const value = textField(form,field);
    if (value) (form.get(field+"_mode")==="constant" ? defaults : columns)[field] = value;
  }
  return {op:"confirm_mapping",template:textField(form,"template"),version:Number(form.get("version")),
    sheet:textField(form,"sheet"),columns,defaults};
}

function MappedField({field}:{field:string}) {
  const [mode,setMode] = useState("column");
  return <div className="mapping-field"><label>{title(field)} {mode==="column"?"column":"constant"}
    <input name={field} required={requiredFields.includes(field)}/></label>
    {constantFields.includes(field) && <label>Read {field} from
      <select name={field+"_mode"} value={mode} onChange={e=>setMode(e.target.value)}>
        <option value="column">Column header</option><option value="constant">Fixed value</option>
      </select></label>}
  </div>;
}

export function MappingForm({data}:{data:CandidateLedgerData}) {
  const [name,setName]=useState("");
  const versions=data.mappings.filter(m=>m.template===name).map(m=>m.version);
  return <>
    <label>Template name<input list="known-templates" name="template" value={name} onChange={e=>setName(e.target.value)} required/></label>
    <datalist id="known-templates">{[...new Set(data.mappings.map(m=>m.template))].map(t=><option key={t} value={t}/>)}</datalist>
    <label>Mapping version<input type="number" name="version" key={name} defaultValue={Math.max(0,...versions)+1} min={1} step={1} required/></label>
    <label>Worksheet (XLSX)<input name="sheet" placeholder="Leave blank for CSV"/></label>
    <fieldset><legend>Report columns</legend>
      <p>Use the exact headers from the report. Conditions, construct and batch are optional.</p>
      {mappingFields.map(field=><MappedField field={field} key={field}/>)}
    </fieldset>
  </>;
}

export function MaterialSelect({data,label,name="material_version_id",accept,filter}:{data:CandidateLedgerData;label:string;
  name?:string;accept?:(filename:string)=>boolean;filter?:(m:CandidateLedgerData["sources"]["materials"][number])=>boolean}) {
  const choices = data.sources.materials.filter(m=>m.content_available && m.status==="active" && (!accept || accept(m.name)) && (!filter || filter(m)));
  return <label>{label}<select name={name} required defaultValue="">
    <option value="">Select material version</option>{choices.map(m=><option value={m.id} key={m.id}>{m.name} · v{m.version} · {m.id}</option>)}
  </select>{!choices.length && <small>No matching material versions. <a href="?view=materials">Open project materials</a></small>}</label>;
}

export function TableImportForm({data}:{data:CandidateLedgerData}) {
  const [mappingId,setMappingId] = useState("");
  const mapping = data.mappings.find(m=>m.id===mappingId);
  return <>
    <MaterialSelect label="Table material" data={data} accept={n=>/\.(csv|xlsx)$/i.test(n)}/>
    <label>Confirmed column mapping<select required name="mapping_version_id" value={mappingId} onChange={e=>setMappingId(e.target.value)}>
      <option value="">Select mapping version</option>
      {data.mappings.map(m=><option value={m.id} key={m.id}>{m.template} · v{m.version}{m.sheet && " · "+m.sheet}</option>)}
    </select></label>
    {mapping && <dl className="measured-fields">{Object.entries(mapping.columns).map(([field,column])=>
      <div key={field}><dt>{title(field)}</dt><dd>Column · {column}</dd></div>)}
      {Object.entries(mapping.defaults).map(([field,value])=><div key={field}><dt>{title(field)}</dt><dd>Fixed · {value}</dd></div>)}</dl>}
  </>;
}

export function AttributionFields({data,prefix,candidateId,constructId,batchId,propertyName}:{
  data:CandidateLedgerData; prefix:string; candidateId?:string; constructId?:string; batchId?:string; propertyName?:string;
}) {
  const [candidate,setCandidate] = useState(candidateId || "");
  const [construct,setConstruct] = useState(constructId || "");
  const [batch,setBatch] = useState(batchId || "");
  const resolved = data.candidates.find(c=>c.id===candidate)?.resolved_id;
  const original = data.candidates.find(c=>c.id===candidateId && c.id!==c.resolved_id);
  const eligibleBatches = data.batches.filter(b=>b.resolved_id===resolved && (!construct || construct===b.construct_id));
  return <>
    <label>Candidate<select aria-label="Candidate" required name={prefix+"candidate_id"} value={candidate}
      onChange={e=>{setCandidate(e.target.value);setConstruct("");setBatch("");}}>
      <option value="">Select candidate</option>
      {original && <option value={original.id}>Keep original · {original.name} · {original.id}</option>}
      {data.candidates.filter(c=>c.id===c.resolved_id).map(c=><option key={c.id} value={c.id}>{c.name} · {c.id}</option>)}
    </select></label>
    <label>Construct<select aria-label="Construct" name={prefix+"construct_id"} value={construct} onChange={e=>{setConstruct(e.target.value);setBatch("");}}>
      <option value="">Unknown construct</option>{data.constructs.filter(c=>c.resolved_id===resolved)
        .map(c=><option key={c.id} value={c.id}>{c.format} · {c.id}</option>)}</select></label>
    <label>Batch<select aria-label="Batch" name={prefix+"batch_id"} value={batch} onChange={e=>{
      setBatch(e.target.value);
      const match=data.batches.find(b=>b.id===e.target.value);
      if(match?.construct_id) setConstruct(match.construct_id);
    }}>
      <option value="">Unknown batch</option>{eligibleBatches.map(b=><option key={b.id} value={b.id}>{b.name} · {b.id}</option>)}
    </select></label>
    <label>Property<input required name={prefix+"property_name"} defaultValue={propertyName}/></label>
  </>;
}

export function PdfForm({data,scan}:{data:CandidateLedgerData;scan:boolean}) {
  const [rowIds,setRowIds] = useState([1]);
  const [next,setNext] = useState(2);
  return <>
    <MaterialSelect label="PDF material" data={data} accept={n=>/\.pdf$/i.test(n)}/>
    {scan && <p>For image-only PDFs. Values will be recorded without a verified source location.</p>}
    {rowIds.map((id,i)=>{
      const key=id+"_";
      return <fieldset key={id}><legend>Report row {i+1}</legend>
        <input type="hidden" name="report_row" value={id}/>
        <AttributionFields data={data} prefix={key}/>
        <div className="measurement-pair">
          <label>Value<input type="number" step="any" name={key+"value"} required/></label>
          <label>Reported unit<input name={key+"unit"} required/></label></div>
        <label>Method<input name={key+"method"} required/></label>
        <label>Measurement conditions<input name={key+"conditions"}/></label>
        {!scan && <><label>PDF page<input type="number" name={key+"page"} min="1" step="1" required/></label>
          <label>Verbatim quotation<textarea name={key+"quote"} required rows={3}/></label></>}
        {rowIds.length>1 && <button type="button" className="quiet" onClick={()=>setRowIds(rowIds.filter(n=>n!==id))}>Remove row</button>}
      </fieldset>;
    })}
    <button type="button" className="quiet" onClick={()=>{setRowIds([...rowIds,next]);setNext(next+1);}}>Add report row</button>
  </>;
}

export function readAttribution(form:FormData,prefix:string) {
  return {
    candidate_id:textField(form,prefix+"candidate_id"), property_name:textField(form,prefix+"property_name"),
    construct_id:textField(form,prefix+"construct_id") || undefined, batch_id:textField(form,prefix+"batch_id") || undefined,
  };
}

export function readReport(form:FormData,scan:boolean) {
  const rows=form.getAll("report_row").map(id=>{
    const key=id+"_";
    return {...readAttribution(form,key),value:Number(form.get(key+"value")),unit:textField(form,key+"unit"),
      method:textField(form,key+"method"),conditions:textField(form,key+"conditions"),
      ...(scan?{}:{page:Number(form.get(key+"page")),quote:String(form.get(key+"quote") ?? "")})};
  });
  return {op:scan?"record_scan":"verify_pdf",material_version_id:textField(form,"material_version_id"),rows};
}
