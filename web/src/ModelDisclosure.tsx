import { useState } from "react";
import { errorMessage, request } from "./api";
import { Dialog } from "./Dialog";
import type { ModelDisclosure } from "./types";

type Disclosures = Record<string, ModelDisclosure>;

function visible(state: ModelDisclosure) {
  return state.can_revoke || (!state.local && (state.requires_consent || state.classification === "confidential"));
}

export function needsConsent(state?: ModelDisclosure) {
  return !!state?.requires_consent && state.permitted_by_config && !state.granted;
}

export function DisclosureButton({disclosures, model, open}: {
  disclosures: Disclosures; model: string; open: (provider?: string) => void;
}) {
  if (!Object.values(disclosures).some(visible)) return null;
  const current = disclosures[model.split(":")[0]];
  let label = "Remote model access";
  if (current && !current.local && visible(current)) {
    if (!current.permitted_by_config) label = "Remote · unavailable";
    else if (current.granted) label = "Remote · consented";
    else if (needsConsent(current)) label = "Remote · consent required";
  }
  return <button type="button" className="composer-pill" onClick={() => open(current?.provider)}
    title="Review remote model access for this project">{label}</button>;
}

export function DisclosureDialog({disclosures, project, provider, refresh, close}: {
  disclosures: Disclosures; project: string; provider?: string;
  refresh: () => Promise<void>; close: () => void;
}) {
  const options = Object.values(disclosures).filter(visible);
  const [selection, setSelection] = useState(provider);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const state = options.find(item => item.provider === selection) ?? options[0];

  async function decide(current: ModelDisclosure, action: "grant" | "revoke") {
    setBusy(true);
    setError("");
    try {
      await request("/api/model-disclosures/" + encodeURIComponent(current.provider), {
        action,
        expected_host: current.endpoint_host,
        expected_classification: current.classification,
        prior_revision: current.revision,
      });
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      try { await refresh(); }
      catch (e) { setError(errorMessage(e)); }
      setBusy(false);
    }
  }

  return <Dialog id="model-disclosure" title="Remote model access" close={close} closeLabel="Close">
    {!state ? <p>No remote provider requires consent for this project.</p> : <>
      <p>{project} · <strong>{state.classification}</strong></p>
      <label>Provider <select value={state.provider} disabled={busy}
        onChange={event => {setSelection(event.target.value); setError("");}}>
        {options.map(item => <option key={item.provider}>{item.provider}</option>)}
      </select></label>
      <p>Endpoint host · <strong>{state.endpoint_host}</strong></p>
      {!state.configured ? <p>This provider has been removed from the project configuration.</p> :
        !state.permitted_by_config && <p className="warning">The provider configuration excludes this classification.</p>}
      {(state.can_revoke || needsConsent(state)) && <>
        <p>All model roles using this provider may send conversation messages, tool results, data summaries and selected file excerpts. Raw datasets stay in the project kernel.</p>
        <p>The provider controls retention of the data it receives. Revoking consent stops future disclosures under this grant. Data already sent stays subject to the provider’s terms.</p>
        {state.granted && state.permitted_by_config && <p role="status">Remote · consented</p>}
        {state.can_revoke && !state.granted && <p>Previous consent applies to {state.granted_host}.</p>}
        <div className="actions">
          {needsConsent(state) && <button type="button" className="primary" disabled={busy}
            onClick={() => void decide(state, "grant")}>Allow for this project</button>}
          {state.can_revoke && <button type="button" className="quiet" disabled={busy}
            onClick={() => void decide(state, "revoke")}>{state.granted ? "Revoke consent" : "Revoke previous consent"}</button>}
        </div>
      </>}
    </>}
    {error && <p className="warning" role="alert">{error}</p>}
  </Dialog>;
}
