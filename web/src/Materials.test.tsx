import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { MaterialHistory, type MaterialVersion } from "./Materials";

const first: MaterialVersion = {
  id:"v1", material_id:"m1", version:1, name:"samples.csv", kind:"vendor_delivery",
  status:"superseded", hash:"a".repeat(64), source:"Delivery 1", reason:"", withdrawal_reason:"",
  registered_at:"2026-11-20T10:00:00Z", registered_by:"user", file_id:"f1",
};
const second: MaterialVersion = {...first, id:"v2", version:2, file_id:"f2", hash:"b".repeat(64),
  source:"Delivery 2", reason:"Corrected two labels", status:"active"};

describe("Material history", () => {
  it("identifies both same-name versions, links to their own file and offers changes for the active version", () => {
    const html = renderToStaticMarkup(<MaterialHistory versions={[first, second]}
      base="/projects/p/api/programs/q/materials" editable onEdit={() => {}} />);
    expect(html).toContain("/projects/p/api/programs/q/materials/v1/file");
    expect(html).toContain("/projects/p/api/programs/q/materials/v2/file");
    for (const text of ["Delivery 1","Delivery 2","Corrected two labels",first.hash!,second.hash!]) expect(html).toContain(text);
    expect(html.match(/>Replace version</g)).toHaveLength(1);
    expect(html.match(/>Withdraw version</g)).toHaveLength(1);
  });
  it("retains a withdrawn version's reason and download, including on a closed program", () => {
    const html = renderToStaticMarkup(<MaterialHistory versions={[{...second,status:"withdrawn",withdrawal_reason:"Invalid batch"}]}
      base="/api/programs/q/materials" editable={false} onEdit={() => {}} />);
    expect(html).toContain("Invalid batch");
    expect(html).toContain("/api/programs/q/materials/v2/file");
    expect(html).not.toContain("Replace version");
    expect(html).not.toContain("Withdraw version");
  });
});

it("keeps reference-only institutional records discoverable without file or manual replacement controls", () => {
  const institution = {source_id:"eln",source_instance:"fixture:v1:eln", source_kind:"eln" as const, source_project_id:"STUDY-01",
    sample_id:"S-001", sample_name:"Tube A", record_id:"NOTE-001", revision:"r1", revision_seq:1,
    collected_at:"2026-01-02T10:00:00Z", unit:null, classification:"internal", status:"active" as const,
    retention:"reference" as const, export_allowed:false, verification:"Verify at the issuing lab"};
  const row = {...first, status:"active" as const, institution, content_available:false};
  const html = renderToStaticMarkup(<MaterialHistory versions={[row]} base="/materials" editable
    onEdit={()=>{}} reviewSource={()=>{}}/>);
  for (const term of ["NOTE-001","r1","STUDY-01","S-001","Verify at the issuing lab","Review source revisions"]) expect(html).toContain(term);
  for (const term of ["Download file","Replace version","Withdraw version","File hash"]) expect(html).not.toContain(term);
});

it("distinguishes incomplete searches from completed searches with no matching records", async () => {
  const {SearchCoverage} = await import("./InstitutionalSources");
  function render(status:"complete"|"denied"|"partial"|"unavailable") {
    return renderToStaticMarkup(<SearchCoverage report={{status, pages:1, reason:"Read stopped",records:[]}}/>);
  }
  expect(render("complete")).toContain("No matching records in the requested scope");
  for (const state of ["denied","partial","unavailable"] as const) {
    expect(render(state)).not.toContain("No matching records");
    expect(render(state)).toContain("Read stopped");
  }
});
