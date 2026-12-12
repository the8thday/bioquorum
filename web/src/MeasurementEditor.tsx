import {useState, type FormEvent} from "react";
import {Dialog} from "./Dialog";
import {errorMessage, request} from "./api";
import type {CandidateLedgerData, MeasuredImport, Measurement, RejectedRow} from "./candidateTypes";
import {MappingForm, PdfForm, TableImportForm, readMapping, readReport, textField} from "./MeasuredSourceForms";
import {AttributionReviewForm, ComparisonForm, readComparison, readReview} from "./MeasurementReviewForms";

export type EvidenceEdit = {kind:"import"} | {kind:"review";batch:MeasuredImport} | {kind:"recompute"|"agreement";row:Measurement};
type ImportMode = "table"|"mapping"|"pdf"|"scan";
export type ImportResult={import_id:string;accepted:number;rejected:RejectedRow[];measurement_ids:string[]};
type Reply = {snapshot:CandidateLedgerData;result:ImportResult | {mapping_id?:string} | null};
export function MeasurementEditor({edit,data,close,saved,reload}:{
  edit:EvidenceEdit;data:CandidateLedgerData;close:()=>void;
  saved:(snapshot:CandidateLedgerData,receipt?:ImportResult)=>void;reload:()=>Promise<void>;
}) {
  const [mode,setMode] = useState<ImportMode>(data.mappings?.length?"table":"mapping");
  const [mappingSaved,setMappingSaved] = useState(false);
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const dialogTitle=edit.kind==="import"?"Import measurements":edit.kind==="review"?"Review batch":
    edit.kind==="recompute"?"Link recalculation":"Check independent agreement";
  const importActions={table:"Import table",mapping:"Confirm mapping",pdf:"Verify PDF rows",scan:"Record scan rows"};
  const action=edit.kind==="import"?importActions[mode]:edit.kind==="review"?"Apply attribution decisions":dialogTitle;
  function command(form:FormData) {
    if (edit.kind==="review") return readReview(form,edit.batch.id,data.measurements);
    if (edit.kind==="recompute" || edit.kind==="agreement") return readComparison(form,edit.row.id,edit.kind==="recompute");
    if (mode==="mapping") return readMapping(form);
    if (mode==="table") return {op:"import_table",material_version_id:textField(form,"material_version_id"),
      mapping_version_id:textField(form,"mapping_version_id")};
    return readReport(form,mode==="scan");
  }
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);setError("");setMappingSaved(false);
    try {
      const editCommand={...command(new FormData(event.currentTarget)),prior_revision:data.revision};
      const next=await request<Reply>("/api/candidates/measured",editCommand);
      if (edit.kind==="import" && mode==="mapping") {
        saved(next.snapshot);setMappingSaved(true);setMode("table");
      } else {
        const receipt=next.result && "accepted" in next.result ? next.result : undefined;
        saved(next.snapshot,receipt);close();
      }
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  }
  return <Dialog id="measured-editor" title={dialogTitle} close={()=>{if(!busy)close();}} closeLabel="Close measured editor">
    <form className="project-form candidate-form" onSubmit={submit}>
      {edit.kind==="import" && <>
        <label>Import operation<select value={mode} onChange={e=>{setMode(e.target.value as ImportMode);setMappingSaved(false);setError("");}}>
          <option value="table">Import mapped table (CSV / XLSX)</option><option value="mapping">Confirm a column mapping</option>
          <option value="pdf">Verify quotations in a PDF</option><option value="scan">Record an image-only scan</option>
        </select></label>
        {mappingSaved && <p role="status">Mapping saved. Select the report and its mapping version.</p>}
        {mode==="mapping"?<MappingForm data={data}/>:mode==="table"?<TableImportForm data={data}/>:<PdfForm key={mode} data={data} scan={mode==="scan"}/>}
      </>}
      {edit.kind==="review" && <AttributionReviewForm batch={edit.batch} data={data}/>}
      {(edit.kind==="recompute" || edit.kind==="agreement") && <ComparisonForm row={edit.row} data={data} recompute={edit.kind==="recompute"}/>}
      {error && <div role="alert" className="warning">{error} <button type="button" className="quiet"
        onClick={()=>void reload().then(close).catch(e=>setError(errorMessage(e)))}>Discard draft and reload</button></div>}
      <div className="actions"><button type="button" className="quiet" disabled={busy} onClick={close}>Cancel</button>
        <button className="primary" disabled={busy}>{action}</button></div>
    </form>
  </Dialog>;
}
