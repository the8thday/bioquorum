import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Composer, planInputs } from "./Composer";
import type { Snapshot } from "./types";

const baseRecord: Snapshot = {
  last_seq: 1,
  questions: [],
  turns: [],
  figures: [],
  answers: [],
  pending_plan: null,
  permissions: [],
  session_grants: [{ permission: "connector", target: "pubmed" }],
  activity: [],
  verification: [],
};

const models = [
  { spec: "openai:gpt-6.2-sol", allowed: true, reasoning: true },
  { spec: "deepseek:deepseek-chat", allowed: true, reasoning: false },
];

describe("Composer controls (ADR-051 & ADR-052)", () => {
  it("shows reasoning effort picker for reasoning-capable models and permission mode selector", () => {
    const withEffort = renderToStaticMarkup(
      <Composer
        draftPlan={async () => ({ steps: [], model: "" })}
        executing={false}
        connection="Connected"
        upload={null}
        openSettings={() => {}}
        attachments={[]}
        setAttachments={() => {}}
        refs={[]}
        setRefs={() => {}}
        worker="openai:gpt-6.2-sol"
        setWorker={() => {}}
        effort="high"
        setEffort={() => {}}
        permissionMode="auto"
        setPermissionMode={() => {}}
        defaultWorker="openai:gpt-6.2-sol"
        models={models}
        classification="public"
        record={baseRecord}
        example={null}
        preset={0}
        mutate={async () => {}}
        report={() => {}}
      />
    );
    expect(withEffort).toContain('aria-label="Reasoning effort"');
    expect(withEffort).toContain('aria-label="Permission mode"');
    expect(withEffort).toContain(">Ask<");
    expect(withEffort).toContain(">Auto<");
    expect(withEffort).toContain(">Full access<");

    const withoutEffort = renderToStaticMarkup(
      <Composer
        draftPlan={async () => ({ steps: [], model: "" })}
        executing={false}
        connection="Connected"
        upload={null}
        openSettings={() => {}}
        attachments={[]}
        setAttachments={() => {}}
        refs={[]}
        setRefs={() => {}}
        worker="deepseek:deepseek-chat"
        setWorker={() => {}}
        effort=""
        setEffort={() => {}}
        permissionMode="full"
        setPermissionMode={() => {}}
        defaultWorker="openai:gpt-6.2-sol"
        models={models}
        classification="public"
        record={baseRecord}
        example={null}
        preset={0}
        mutate={async () => {}}
        report={() => {}}
      />
    );
    expect(withoutEffort).not.toContain('aria-label="Reasoning effort"');
    expect(withoutEffort).toContain("perm-full");
  });

  it("renders three-way permission controls including session grant", () => {
    const html = renderToStaticMarkup(
      <Composer
        draftPlan={async () => ({ steps: [], model: "" })}
        executing={false}
        connection="Connected"
        upload={null}
        openSettings={() => {}}
        attachments={[]}
        setAttachments={() => {}}
        refs={[]}
        setRefs={() => {}}
        worker=""
        setWorker={() => {}}
        effort=""
        setEffort={() => {}}
        permissionMode="ask"
        setPermissionMode={() => {}}
        models={models}
        classification="public"
        record={{
          ...baseRecord,
          permissions: [
            { request_id: "r1", reason: "search_papers", permission: "connector", target: "pubmed" },
          ],
        }}
        example={null}
        preset={0}
        mutate={async () => {}}
        report={() => {}}
      />
    );
    expect(html).toContain("Allow for this session");
    expect(html).toContain("Allow once");
    expect(html).toContain("Deny");
  });
});


it("restores every attachment and structured reference when revising a persisted proposal", () => {
  const file = {id:"f",name:"study.csv",kind:"table",version:1,status:"registered",seq:1,preview:"table" as const};
  const ref = {kind:"value" as const,id:"r",name:"measured"};
  const turn = {question:"Assess data",attachments:["f"],references:[ref]};
  expect(planInputs(turn,[file])).toEqual({attachments:[file],refs:[{item:ref,label:"measured"}]});
});
