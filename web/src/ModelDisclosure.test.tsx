import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { DisclosureDialog, DisclosureButton } from "./ModelDisclosure";

const lab = {
  provider: "lab", endpoint_host: "models.lab.example", classification: "confidential",
  permitted_by_config: true, local: false, requires_consent: true,
  granted: false, revision: null, grant_id: null, configured: true, can_revoke: false, granted_host: null,
};

describe("model disclosure controls", () => {
  it("shows the scope and recipient before asking the researcher to allow remote use", () => {
    const html = renderToStaticMarkup(<DisclosureDialog disclosures={{lab}} project="Study A"
      provider="lab" close={() => {}} refresh={async () => {}} />);
    for (const detail of ["Study A", "confidential", "lab", "models.lab.example", "conversation",
      "tool results", "data summaries", "file excerpts", "kernel", "retention", "Allow for this project"]) {
      expect(html).toContain(detail);
    }
  });

  it("keeps granted access visible at the model selector and offers revocation", () => {
    const disclosures = {lab: {...lab, granted: true, grant_id: "grant", revision: "grant", can_revoke: true}};
    const label = renderToStaticMarkup(<DisclosureButton disclosures={disclosures} model="lab:worker"
      open={() => {}} />);
    expect(label).toContain("Remote · consented");
    const html = renderToStaticMarkup(<DisclosureDialog disclosures={disclosures} project="Study A"
      provider="lab" close={() => {}} refresh={async () => {}} />);
    expect(html).toContain("Revoke consent");
    expect(html).not.toContain("Allow for this project");
  });

  it("can revoke an earlier grant after a host or configuration change", () => {
    const moved = {...lab, can_revoke: true, granted_host: "old.example", revision: "old-grant"};
    const html = renderToStaticMarkup(<DisclosureDialog disclosures={{lab: moved}} project="Study A"
      provider="lab" close={() => {}} refresh={async () => {}} />);
    expect(html).toContain("Allow for this project");
    expect(html).toContain("Revoke previous consent");
    expect(html).toContain("old.example");
  });

  it("offers no consent action for local providers or a configured classification cap", () => {
    const local = {...lab, local: true, requires_consent: false};
    expect(renderToStaticMarkup(<DisclosureButton disclosures={{lab: local}} model="lab:worker"
      open={() => {}} />)).toBe("");
    const blocked = {...lab, permitted_by_config: false};
    const html = renderToStaticMarkup(<DisclosureDialog disclosures={{lab: blocked}} project="Study A"
      provider="lab" close={() => {}} refresh={async () => {}} />);
    expect(html).toContain("provider configuration");
    expect(html).not.toContain("Allow for this project");
  });
});
