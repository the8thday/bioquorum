import {renderToStaticMarkup} from "react-dom/server";
import {expect, it} from "vitest";
import type {CandidateLedgerData, Measurement} from "./candidateTypes";
import {AttributionFields} from "./MeasuredSourceForms";
import {ComparisonForm, readReview} from "./MeasurementReviewForms";

const row = {id:"M", kind:"measured", candidate_id:"A", resolved_id:"B", property_name:"KD",
  value:3.2, unit:"nM", attribution_status:"confirmed", evidence_grade:"sourced"} as Measurement;
const data = {candidates:[
  {id:"A",resolved_id:"B",name:"Original"},
  {id:"B",resolved_id:"B",name:"Current"},
],batches:[], constructs:[], measurements:[row], sources:{runs:[]}} as unknown as CandidateLedgerData;

it("makes retaining the merged identity distinct from a deliberate transfer",()=>{
  const html = renderToStaticMarkup(<AttributionFields data={data} prefix="M_" candidateId="A" propertyName="KD"/>);
  expect(html).toMatch(/<option value="A" selected="">[^<]*Original/);
  expect(html).toMatch(/<option value="B">[^<]*Current/);
  const form = new FormData();
  form.set("review_row","M");
  form.set("M_action","correct");
  form.set("M_property_name","KD human");
  form.set("M_reason","Corrected target");
  form.set("M_candidate_id","A");
  const correction = {measurement_id:"M",action:"correct",property_name:"KD human",reason:"Corrected target"};
  expect(readReview(form,"import",data.measurements).decisions).toStrictEqual([correction]);
  form.set("M_candidate_id","B");
  expect(readReview(form,"import",data.measurements).decisions).toMatchObject([{...correction,candidate_id:"B"}]);
});

it("offers only retained peer evidence eligible for another check",()=>{
  const measurements = [row,
    {...row,id:"good",needs_review:true,can_check_evidence:true},
    {...row,id:"withdrawn",needs_review:true,can_check_evidence:false},
    {...row,id:"excluded",attribution_status:"excluded" as const,can_check_evidence:false},
  ];
  const html = renderToStaticMarkup(<ComparisonForm data={{...data,measurements}} row={row} recompute={false}/>);
  expect(html).toContain('value="good"');
  for (const id of ["withdrawn","excluded","M"]) expect(html).not.toContain('value="'+id+'"');
});
