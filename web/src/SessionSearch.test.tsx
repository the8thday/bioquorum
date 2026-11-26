import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { SessionSearch } from "./SessionSearch";
import type { Project } from "./types";

function makeProject(overrides: Partial<Project> = {}): Project {
  return {
    project: "Demo",
    classification: "public",
    project_notes: false,
    worker_models: [],
    kernel_notice: "",
    sessions: [
      { id: "s1", title: "TYK2 target check" },
      { id: "s2", title: "Scratchpad" },
    ],
    archived_sessions: [
      { id: "s3", title: "Old draft" },
    ],
    example: null,
    ...overrides,
  };
}

describe("SessionSearch (ADR-053)", () => {
  it("renders a three-dot action menu trigger per session and collapsible archived group", () => {
    const html = renderToStaticMarkup(
      <SessionSearch
        project={makeProject()}
        selected="s1"
        open={() => {}}
        rename={() => {}}
        archive={() => {}}
        restore={() => {}}
      />,
    );
    expect(html).toContain('aria-label="Rename Scratchpad"');
    expect(html).toContain('aria-label="Session actions for Scratchpad"');
    expect(html).toContain('aria-haspopup="menu"');
    expect(html).toContain("Archived (1)");
    expect(html).toContain("Old draft");
    expect(html).toContain('aria-label="Session actions for Old draft"');
  });

  it("omits archived section when there are no archived sessions", () => {
    const html = renderToStaticMarkup(
      <SessionSearch
        project={makeProject({ archived_sessions: [] })}
        selected="s1"
        open={() => {}}
        rename={() => {}}
        archive={() => {}}
        restore={() => {}}
      />,
    );
    expect(html).not.toContain("Archived (");
  });
});
