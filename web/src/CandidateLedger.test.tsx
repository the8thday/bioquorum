import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CandidateSummary, type Candidate } from "./CandidateLedger";

const candidate: Candidate = {
  id:"clone", name:"Clone 17", status:"paused", source:"Screening notebook",
  resolved_id:"clone", sequence_status:"unsequenced", parent_ids:[],
  event_id:"creation", actor:"user", recorded_at:"2026-12-10",
};

describe("candidate identity", () => {
  it("shows an unsequenced candidate's source, status and unperformed checks", () => {
    const html = renderToStaticMarkup(<CandidateSummary candidate={candidate}/>);
    for (const field of ["Clone 17","Paused","Sequence not determined","Not checked","Screening notebook","clone"]) {
      expect(html).toContain(field);
    }
  });
});
