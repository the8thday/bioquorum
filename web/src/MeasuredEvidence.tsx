import type {CandidateLedgerData, EvidenceGrade, MeasuredImport, Measurement, RejectedRow} from "./candidateTypes";

const grades:Record<EvidenceGrade,string> = {
  unsourced:"No verified source location",
  sourced:"Source located",
  recomputable:"Recomputed within tolerance",
  independently_concordant:"Independent measurements agree",
};

export function MeasuredEvidence({row}:{row:Measurement}) {
  const grade=row.kind==="measured" ? row.evidence_grade : null;
  if (!grade && !row.needs_review) return null;
  const attribution = {pending:"Attribution pending", confirmed:"Attribution confirmed", excluded:"Excluded"};
  return <section className="measurement-evidence">
    {grade && <dl><dt>Measured evidence</dt><dd>{grades[grade]}</dd>
      <dt>Attribution</dt><dd>{attribution[row.attribution_status]}</dd></dl>}
    {grade==="sourced" && row.recalculations?.some(r=>r.matched && !r.reduction) &&
      <p className="warning">Raw calculation unverified. A matching run value alone cannot confirm a recalculation.</p>}
    {row.quote && <blockquote>Page {row.page} · {row.quote}</blockquote>}
    {row.needs_review && <div className="warning"><strong>Needs review</strong>
      <ul>{row.review_reasons.map((reason,i)=><li key={i}>{reason}</li>)}</ul></div>}
  </section>;
}

export function Rejections({rows}:{rows:(RejectedRow | string)[]}) {
  if (!rows.length) return null;
  return <details className="import-rejections"><summary>{rows.length} rejected {rows.length===1?"row":"rows"}</summary>
    <ul>{rows.map((row,i)=><li key={i}>{typeof row==="string"?row:<><strong>{row.row}</strong> · {row.reason}</>}</li>)}</ul></details>;
}

export function ImportHistory({data,review}:{data:CandidateLedgerData;review:(batch:MeasuredImport)=>void}) {
  if (!data.imports?.length) return null;
  return <details className="import-history"><summary>Measurement imports ({data.imports.length})</summary>
    {[...data.imports].reverse().map(batch=>{
      const source = data.sources.materials.find(m=>m.id===batch.material_version_id);
      const mapping = data.mappings.find(m=>m.id===batch.mapping_id);
      const rows = data.measurements.filter(row=>batch.measurement_ids.includes(row.id));
      const pending = rows.filter(row=>row.attribution_status==="pending").length;
      return <article className="candidate-card" key={batch.id}>
        <h3>{source?.name ?? batch.material_version_id}{source && " · v"+source.version}</h3>
        <p>{rows.length} recorded · {pending} awaiting attribution{mapping && " · "+mapping.template+" v"+mapping.version}</p>
        <Rejections rows={batch.rejected}/>
        {rows.some(row=>row.attribution_status!=="excluded") &&
          <button className="quiet" onClick={()=>review(batch)}>Review batch</button>}
      </article>;
    })}
  </details>;
}
