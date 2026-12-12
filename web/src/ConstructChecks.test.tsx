import {renderToStaticMarkup} from "react-dom/server";
import {expect, it} from "vitest";
import {ConstructChecks, SequenceReport, type CheckReport} from "./ConstructChecks";

const report:CheckReport = {
  scheme:"Kabat", ruleset:"fixture-v1", construct_id:"fab", revision:"r1", sequence_hash:"hash",
  material_version_id:"fasta-1", source_note:"Source labels differ.",
  site_checks:{
    deamidation:{status:"flagged",count:1},isomerization:{status:"checked",count:0},
    oxidation:{status:"partial",count:0},unpaired_cysteine:{status:"not_checked",count:null},
    n_glycosylation:{status:"checked",count:0},
  },
  checks:{
    numbering:{status:"not_checked", detail:"No numbering declared."},
    cdr:{status:"partial", detail:"One domain covered."},
    sites:{status:"flagged", detail:"Review the listed sites."},
    consistency:{status:"flagged", detail:"Source sequence differs."},
  },
  domains:[{chain:"heavy",kind:"H",start:1,end:120,method:"Fixture numbering",cdrs:[
    {name:"CDR1",start:31,end:35,sequence:"DTYIH",first:"H31",last:"H35"},
  ]}],
  sites:[{chain:"heavy",position:55,kind:"deamidation",motif:"NG",region:"CDR2",label:"H54"}],
  comparisons:[{source:"fasta-1",status:"mismatch",detail:"Mismatch on heavy chain."}],
};

it("offers local checks without a default result or a model verdict",()=>{
  const html=renderToStaticMarkup(<ConstructChecks construct={{id:"fab",sequence_hash:"hash"}} revision="r1"/>);
  for (const field of ["Run checks", "Not checked", "Model judgment", "Not requested", "IMGT", "Kabat", "Chothia"]) {
    expect(html).toContain(field);
  }
  expect(html).not.toContain("Passed");
});

it("keeps scheme labels separate from chain offsets, and explains partial and unavailable checks",()=>{
  const html=renderToStaticMarkup(<SequenceReport report={report}/>);
  for (const field of ["Kabat", "fixture-v1", "Fixture numbering", "heavy", "31–35", "H31–H35", "DTYIH",
    "55", "H54", "Deamidation", "NG", "CDR2", "Not checked", "No numbering declared.", "Partial",
    "Flagged", "fasta-1", "Mismatch on heavy chain.", "Source labels differ."]) {
    expect(html).toContain(field);
  }
  expect(html).not.toContain("Passed");
});

it("does not turn unavailable checks into a clean screen",()=>{
  const skipped = {status:"not_checked",detail:"Insufficient sequence."} as const;
  const html=renderToStaticMarkup(<SequenceReport report={{...report,domains:[],sites:[],comparisons:[],
    source_note:null,checks:{cdr:skipped,numbering:skipped,sites:skipped,consistency:skipped}}}/>);
  expect(html).toContain("Potentially unpaired cysteine");
  expect(html.match(/Not checked/g)).toHaveLength(5);
  expect(html).not.toMatch(/Passed|No flags|No risks|No sites/i);
});
