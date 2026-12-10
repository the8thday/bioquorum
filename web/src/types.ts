export type ReasoningEffort = "low" | "medium" | "high";
export type PermissionMode = "ask" | "auto" | "full";

export interface ModelDisclosure {
  provider: string;
  endpoint_host: string;
  classification: string;
  local: boolean;
  permitted_by_config: boolean;
  requires_consent: boolean;
  granted: boolean;
  revision: string | null;
  grant_id: string | null;
  configured: boolean;
  can_revoke: boolean;
  granted_host: string | null;
}

export interface Project {
  first_pass?:boolean;
  literature_subtasks?:boolean;
  institutional_sources_configured?:boolean;
  project: string;
  instructions?: string;
  classification: string;
  references?: boolean;
  plan_default?: boolean;
  onboarding?: {configured_worker?: string|null;worker:"ready"|"restricted"|"unconfigured"; model?:string|null; credential?:{name:string;state:"set"|"missing"|"not_required"|"unsupported"|"connected"|"sign_in"}|null; needs_local:boolean; disconnected:string[]};
  project_notes: boolean;
  model_disclosures?: Record<string, ModelDisclosure>;
  worker_models: {spec: string; allowed: boolean; reasoning?: boolean}[];
  default_worker?: string | null;
  project_permissions?: {permission: string; target: string; scope: string}[];
  kernel_notice: string;
  sessions: {id: string; title: string}[];
  archived_sessions?: {id: string; title: string}[];
  example: {question: string; steps: string[]} | null;
}

export interface StructurePick {type:"structure"; model:number; chain:string; label_chain:string; residue?:number; label_residue?:number; insertion?:string}
export interface TurnRef {kind: "answer" | "claim" | "figure" | "value" | "source" | "run" | "activity" | "artifact"; selection?:StructurePick|{type:"report";start:number;end:number}|{type:"genome"|"molecule";record:number}|{type:"figure";points:number[]}|{type:"table";row:number;column?:number}|{type:"sequence";record:number;start:number;end:number}; id: string; name?: string; excerpt?: string}

export type DraftReference = {item: TurnRef; label: string; note?: string};

export type EvidenceRef =
  | {type: "quote"; source: string; quote: string; call_id: string}
  | {type: "value"; name: string; run_id: string};

export interface Segment {text: string; raw?: string; problem?: string; ref?: EvidenceRef}
export interface Claim {
  needs_review?:boolean; replacement_claim_id?:string|null; replacement_session_id?:string|null;
  id: string;
  segments: Segment[];
  status: string;
  has_calculation: boolean;
  findings: {check: string; severity: string; evidence: string}[];
}
export interface CoverageLedger {
  topics: Record<string,string>;
  queries: {id:string; call_id:string; tool:string; time:string; scope:Record<string,unknown>;
    topic:string|null; count:number|null; status:string; reason:string}[];
  closed:boolean; gaps:string[]; decisive:string;
}
export interface Answer {
  first_pass?: boolean;
  discussion_items?: Record<string,string>;
  missing_sections?: string[];
  clarification?: {id:string;question:string;assumption:string}|null;
  coverage?: CoverageLedger|null;
  turn?:string|null;
  model?: string | null;
  reasoning_effort?: ReasoningEffort | null;
  id: string;
  seq: number;
  inherited: boolean;
  paragraphs: {unscoped_absence?:boolean; segments: Segment[]; unbound: string[]}[];
  claims: Claim[];
  review_completed?: boolean;
  review_limitations: string[];
}
export interface Plan {
  status: string; reason?: string; steps: string[]; done: number[];
  deviations: {change: string; reason: string}[];
}
export interface Turn {
  id?:string;
  resume_checks?: Record<string,string>;
  selections?:TurnRef[];
  references?:TurnRef[];
  attachments?:string[];
  worker_model?: string | null;
  reasoning_effort?: ReasoningEffort | null;
  permission_mode?: PermissionMode | null;
  question: string; plan?: Plan | null; status?: string; error?: string;
}
export interface Comparison {
  name: string; original: number | string | null; observed: number | string | null;
  unit?: string; observed_unit?: string; matched: boolean | null;
}
export type Verification =
  | {type: "rerun_finished"; result: {claim_id: string; outcome: string; status_eligible: boolean;
      runs: {reason?: string; values?: Comparison[]}[]; note?: string}}
  | {type: "replication_finished"; result: {claim_id: string; outcome: string;
      comparisons: Comparison[]; note?: string}};

export interface Snapshot {
  archived?: boolean;
  has_earlier?:boolean;first_seq?:number;
  plan_draft?: {question:string;model:string;steps:string[]}|null;
  disconnected?: string[];
  project_seq?: number;
  last_seq: number;
  questions: {id?:string; seq: number; text: string}[];
  turns: (Turn & {seq: number; id: string})[];
  products?: import("./Artifacts").Product[];
  figures: {id:string; seq: number; hash: string; run_id: string}[];
  answers: Answer[];
  pending_plan: string | null;
  verification: Verification[];
  permissions: {request_id: string; reason: string; permission: string; target: string}[];
  session_grants?: {permission: string; target: string}[];
  last_worker_model?: string | null;
  last_reasoning_effort?: ReasoningEffort | null;
  last_permission_mode?: PermissionMode | null;
  activity: (Activity & {id: string; time: string; seq: number})[];
}

export interface Activity {
  task_id?:string; previous?:string; next_model?:string;
  run_id?: string;
  type: string;
  tool?: string; replay_miss?: boolean; empty_result?: boolean; is_error?: boolean; error?: string;
  role?: string; model?: string; reasoning_effort?: string | null; input_tokens?: number; output_tokens?: number;
  cost_known?: boolean; cost_usd?: number; granted?: boolean; permission?: string; scope?: string | null;
  step_index?: number; outcome?: string; question?: string; reason?: string;
  limitations?: string[]; finding_count?: number; where?: string;
}
