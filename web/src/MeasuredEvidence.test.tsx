import {renderToStaticMarkup} from "react-dom/server";
import {expect, it} from "vitest";
import {MeasuredEvidence} from "./MeasuredEvidence";
import type {Measurement} from "./candidateTypes";

const sourced = {kind:"measured", evidence_grade:"sourced", attribution_status:"pending",
  needs_review:true, review_reasons:["Material version withdrawn"]} as Measurement;
it("keeps evidence, attribution and correction warnings distinct",()=>{
  const html = renderToStaticMarkup(<MeasuredEvidence row={sourced}/>);
  expect(html).toContain("Source located");
  expect(html).toContain("Attribution pending");
  expect(html).toContain("Material version withdrawn");
  expect(html).toContain("Needs review");
  expect(renderToStaticMarkup(<MeasuredEvidence row={{...sourced,attribution_status:"confirmed"}}/>))
    .toContain("Source located");
});
it("does not put a prediction or a calculated output on the measured-evidence ladder",()=>{
  for (const kind of ["predicted","computed"] as const) {
    const html=renderToStaticMarkup(<MeasuredEvidence row={{...sourced,kind,evidence_grade:null}}/>);
    expect(html).not.toContain("Measured evidence");
    expect(html).toContain("Needs review");
  }
});
