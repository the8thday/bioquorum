import { useRef, useState, type FormEvent } from "react";
import { errorMessage, request } from "./api";
import { Dialog } from "./Dialog";
import { useProjectRead } from "./useProjectRead";

type SourceKind = "database" | "lims" | "eln";
const kindNames = {database:"Database", lims:"LIMS", eln:"ELN"};
type Source = {source_id:string; source_instance:string; source_kind:SourceKind; classification:string; mode:string};

export interface SourceRecord {
  source_id: string; source_instance:string; source_kind: SourceKind; source_project_id: string; sample_id: string;
  sample_name: string; record_id: string; revision: string; revision_seq: number;
  collected_at: string; unit: string | null; classification: string; status: "active" | "withdrawn";
  retention: "snapshot" | "reference"; export_allowed: boolean; verification: string;
}
interface SearchReport {
  status: "complete" | "partial" | "denied" | "unavailable";
  pages: number; reason: string; records: SourceRecord[];
}

export function SourceDetails({record}: {record: SourceRecord}) {
  return <dl className="institution-details">
    <dt>Source instance</dt><dd>{record.source_instance}</dd>
    <dt>Source record</dt><dd>{record.source_id} · {record.record_id} · {record.revision}</dd>
    <dt>Project / sample</dt><dd>{record.source_project_id} / {record.sample_id} · {record.sample_name}</dd>
    <dt>Collected</dt><dd><time dateTime={record.collected_at}>{record.collected_at}</time></dd>
    {record.unit && <><dt>Unit</dt><dd>{record.unit}</dd></>}
    <dt>Permissions</dt><dd>{record.classification} · {record.retention === "reference" ? "Reference only" : "Snapshot allowed"}
      {" · "}{record.export_allowed ? "Export allowed" : "Export restricted"}</dd>
    {record.verification && <><dt>How to verify</dt><dd>{record.verification}</dd></>}
  </dl>;
}

export function SearchCoverage({report}: {report: SearchReport}) {
  if (report.status === "complete") {
    return <p role="status">{report.records.length
      ? report.records.length+" source revisions found"
      : "No matching records in the requested scope"} · {report.pages} {report.pages === 1 ? "page" : "pages"} read.</p>;
  }
  const label = {partial:"Partial results", denied:"Read denied", unavailable:"Source unavailable"}[report.status];
  return <p role="status" className="warning"><strong>{label}</strong> · {report.reason || "Source coverage is incomplete."}
    {" · "}{report.pages} {report.pages === 1 ? "page" : "pages"} read.</p>;
}

export function InstitutionalSourceDialog({programBase, name, initial, close, saved}: {
  programBase:string; name:string; initial?:SourceRecord; close:()=>void; saved:()=>void;
}) {
  const {value, error: discoveryError} = useProjectRead<{sources: Source[]}>("/api/institutional-sources");
  const [choice, setChoice] = useState(initial?.source_id ?? "");
  const [scope, setScope] = useState(initial?.source_project_id ?? "");
  const [sample, setSample] = useState(initial?.sample_id ?? "");
  const [recordId, setRecordId] = useState(initial?.record_id ?? "");
  const [report, setReport] = useState<SearchReport>();
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const flight = useRef(false);
  const source = choice ? value?.sources.find(s => s.source_id === choice) : value?.sources[0];

  const remapped = Boolean(initial && source?.source_id === initial.source_id && source.source_instance !== initial.source_instance);
  async function action(work: () => Promise<void>) {
    if (flight.current) return;
    flight.current = true; setBusy(true); setFailure("");
    try {await work();}
    catch (e) {setFailure(errorMessage(e));}
    finally {flight.current=false; setBusy(false);}
  }
  function resetSearch() { setReport(undefined); setFailure(""); }
  function search(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!source || remapped || !scope.trim()) return;
    resetSearch();
    void action(async () => {
      setReport(await request<SearchReport>("/api/institutional-sources/"+encodeURIComponent(source.source_id)+"/search",
        {source_instance:source.source_instance, source_project_id:scope.trim(), sample_id:sample.trim() || null}));
    });
  }
  function importRecord(r: SourceRecord) {
    void action(async () => {
      await request(programBase+"/institutional-sources/"+encodeURIComponent(r.source_id)+"/import", {
        source_instance:r.source_instance, source_project_id:r.source_project_id, sample_id:r.sample_id, record_id:r.record_id, revision:r.revision,
      });
      saved();
    });
  }
  const records = report?.records.filter(r => !recordId || r.record_id === recordId) ?? [];
  return <Dialog id="institutional-sources" title="Institutional sources" kicker={name} close={close} closeLabel="Close institutional sources">
    {discoveryError && <p className="error" role="alert">{discoveryError}</p>}
    {!value && !discoveryError && <p role="status">Reading configured sources…</p>}
    {value && value.sources.length === 0 && <p>No institutional sources are available to this project. Check its classification and the source settings in <code>bioquorum.toml</code>.</p>}
    {value && choice && !source && <p className="warning">The original source {choice} is unavailable in this project configuration.</p>}
    {remapped && <p className="warning">This alias now points to a different source instance. Restore the original mapping to check revisions of this record.</p>}
    {source && !remapped && <form onSubmit={search} className="project-form"><fieldset disabled={busy}>
      <label><span id="institution-source-label">Institutional source</span><select aria-labelledby="institution-source-label" value={source.source_id} onChange={e=>{
        setChoice(e.target.value); setRecordId(""); resetSearch();
      }}>{value?.sources.map(s=><option key={s.source_id} value={s.source_id}>{kindNames[s.source_kind]} · {s.source_id}</option>)}</select></label>
      <p className="muted">{source.classification} · {source.mode === "fixture" ? "Offline fixture" : "Configured endpoint"}</p>
      <label>Source project ID<input required maxLength={96} value={scope} onChange={e=>{setScope(e.target.value);setRecordId("");resetSearch();}}/></label>
      <label>Sample ID (optional)<input maxLength={96} value={sample} onChange={e=>{setSample(e.target.value);setRecordId("");resetSearch();}}/></label>
      <button className="quiet">Search source</button>
    </fieldset></form>}
    {failure && <p role="alert" className="error">{failure}</p>}
    {busy && <p role="status">Reading source…</p>}
    {report && <section>
      <SearchCoverage report={report}/>
      {recordId && <p>Showing {recordId}. <button className="quiet" onClick={() => setRecordId("")}>Show all returned records</button></p>}
      {!records.length && !!report.records.length && <p>No revision of the selected record appeared in this response.</p>}
      {records.map(r=><article className="source-row" key={JSON.stringify([r.source_id,r.source_project_id,r.sample_id,r.record_id,r.revision])}
        aria-label={r.record_id+" "+r.revision}>
        <h3>{r.sample_name} · {r.record_id} · {r.revision}</h3>
        <SourceDetails record={r}/>
        {r.status === "withdrawn" && <p className="warning">Source withdrew this record.</p>}
        <button className="quiet" disabled={busy || report.status === "denied" || report.status === "unavailable"} onClick={()=>importRecord(r)}>
          {r.status === "withdrawn" ? "Apply source withdrawal" : r.retention === "reference" ? "Register reference" : "Import selected revision"}
        </button>
      </article>)}
    </section>}
  </Dialog>;
}
