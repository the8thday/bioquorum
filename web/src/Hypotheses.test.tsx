import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { RankingView, type Revision } from "./Hypotheses";

it("reads the frozen measurement accompanying each prediction", () => {
  const version:Revision = {id:"r1",round:1,cutoff:"initial",question:"Repeat?",reason:"First measurement",
    next_observation:"New control",revealed:[],decision_revision:null,stop_reason:null,max_rounds:3,
    hypotheses:[{key:"a",rank:1,status:"active",title:"Low signal",prediction:"Replicate stays low",
      support:["source"],counterevidence:[],strongest_counterargument:"One sample",missing_observation:"QC",demote_if:"Repeat is higher"}],
    evidence:[{id:"source",type:"run_finished",label:"Measurement",details:{values:[{value:8,unit:"ng/mL"}]}}]};
  const html=renderToStaticMarkup(<RankingView revision={version}/>);
  for (const text of ["Replicate stays low","First measurement","New control","ng/mL","Repeat is higher"]) expect(html).toContain(text);
});
