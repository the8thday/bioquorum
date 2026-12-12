export type CandidateStatus = "active" | "paused" | "eliminated" | "advanced";
export const statusNames: Record<CandidateStatus, string> = {
  active:"In research", paused:"Paused", eliminated:"Eliminated", advanced:"Advanced",
};
type Stamp = {id:string; event_id:string; actor:string; recorded_at:string};
type Owned = Stamp & {candidate_id:string; resolved_id:string};
export type Candidate = Stamp & {
  name:string; status:CandidateStatus; resolved_id:string; source:string;
  sequence_status:"unsequenced" | "sequenced"; parent_ids:string[];
};
export type Construct = Owned & {
  format:string; chains:Record<string,string>; variable_regions:Record<string,string>;
  parent_ids:string[]; sequence_hash:string; override_reason?:string; material_version_id?:string;
  differences:{parent_id:string; construct_id:string;
    changes:{region:string; start:number; previous:string; replacement:string}[] | null}[];
};
export type Batch = Owned & {
  construct_id?:string; name:string; host:string; supplier:string; prepared_on:string;
  material_version_id:string;
};
export type Measurement = Owned & {
  construct_id?:string; batch_id?:string; property_name:string; value:number; unit:string;
  method:string; conditions:string; material_version_id?:string; run_id?:string; locator:string;
  kind:"measured" | "computed" | "predicted"; normalized_value:string; normalized_unit:string;
  unit_normalized:boolean;
  evidence_grade:EvidenceGrade | null; attribution_status:"pending" | "confirmed" | "excluded";
  needs_review:boolean; review_reasons:string[]; can_check_evidence:boolean; import_id?:string; mapping_id?:string;
  page?:number; quote?:string; normalized_method?:string;
  recalculations?:{raw_material_version_id:string; run_id:string; value_name:string; value:number; unit:string;
    tolerance:number; tolerance_unit:string; matched:boolean;event_id:string;
    reduction?:{operation:string;column:string;rows:number}|null}[];
  agreements?:{other_measurement_id:string; tolerance:number; tolerance_unit:string; independence:"batch"|"orthogonal";
    orthogonal_reason?:string;matched:boolean;event_id:string}[];
  source_hash?:string; source_event_id?:string; proposal_id?:string; attribution_reason?:string;
};
export const kindNames = {measured:"Measured", computed:"Computed", predicted:"Predicted"};
export type Proposal = Measurement & {status:"pending" | "confirmed"; measurement_id?:string};
type Material = {id:string; name:string; version:number; program_id:string; status:string; kind:string; content_available:boolean};
type Run = {id:string; session_id:string; values:{name:string;value:number;unit?:string}[]};
type History = {
  event_id:string; type:string; actor:string; recorded_at:string; candidate_id?:string;
  target_id?:string; reason?:string; status?:CandidateStatus;
  import_id?:string; mapping_id?:string;
  assignments?:{measurement_id:string;candidate_id:string;property_name:string}[];
  decisions?:{measurement_id:string;candidate_id?:string;property_name?:string;action:string;reason?:string}[]; construct_id?:string; batch_id?:string;
  override_reason?:string; parent_ids?:string[]; measurement_id?:string; proposal_id?:string;
};
export type EvidenceGrade = "unsourced" | "sourced" | "recomputable" | "independently_concordant";
export type ColumnMapping = {
  id:string; template:string; version:number; sheet:string; columns:Record<string,string>;
  defaults:Record<string,string>;
};
export type RejectedRow = {row:string | number; reason:string};
export type MeasuredImport = {
  id:string; material_version_id:string; mode:"table" | "pdf" | "scan"; mapping_id?:string;
  measurement_ids:string[]; rejected:string[];
};
export type CandidateLedgerData = {
  revision:string | null; mappings:ColumnMapping[]; imports:MeasuredImport[]; candidates:Candidate[]; constructs:Construct[]; batches:Batch[];
  aliases:(Owned & {name:string;source:string})[]; measurements:Measurement[]; proposals:Proposal[];
  alias_conflicts:{name:string; candidate_ids:string[]}[];
  sequence_conflicts:{sequence_hash:string; construct_ids:string[]; candidate_ids:string[]}[];
  history:History[]; sources:{materials:Material[];runs:Run[]};
};
export type Action = "register_candidate" | "add_alias" | "change_status" | "merge" | "split" |
  "register_construct" | "register_batch" | "record_measurement" | "attribute_measurement" | "confirm_proposal";
export type Edit = {op:Action; candidate?:Candidate; measurement?:Measurement; proposal?:Proposal};
export const actionNames:Record<Action,string> = {
  register_candidate:"Register candidate", add_alias:"Add alias", change_status:"Change status",
  merge:"Merge candidates", split:"Undo merge", register_construct:"Register construct",
  register_batch:"Register batch", record_measurement:"Record measurement",
  attribute_measurement:"Update attribution", confirm_proposal:"Confirm proposal",
};
export function belongs(row:{candidate_id:string; resolved_id?:string}, candidate:Candidate) {
  return row.candidate_id === candidate.id || row.resolved_id === candidate.id;
}
