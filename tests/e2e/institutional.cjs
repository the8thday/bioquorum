const assert = require("node:assert/strict");

module.exports = async function institutional(page) {
  page.setDefaultTimeout(8000);
  const button = name => page.getByRole("button", {name, exact:true});
  const dlg = page.getByRole("dialog", {name:"Institutional sources"});
  const search = async (source, sample="S-001") => {
    await dlg.getByLabel("Institutional source", {exact:true}).selectOption(source);
    await dlg.getByLabel("Source project ID").fill("STUDY-01");
    await dlg.getByLabel("Sample ID (optional)").fill(sample);
    await dlg.getByRole("button", {name:"Search source"}).click();
  };
  const choose = (revision, action) => dlg.getByRole("article", {name:revision, exact:true})
    .getByRole("button", {name:action, exact:true}).click();
  await button("Materials").click();
  await button("New research line").click();
  await page.getByLabel("Research line name").fill("Source linkage");
  await button("Create research line").click();
  await button("Add current session").click();
  await page.getByText("Current session is in this research line.").waitFor();

  await button("Browse institutional sources").click();
  await search("labdb", "");
  const mapping = dlg.getByRole("article", {name:"MAP-001 r1", exact:true});
  await mapping.getByText(/STUDY-01 \/ S-001/).waitFor();
  await dlg.getByRole("article", {name:"MAP-002 r1", exact:true}).getByText(/STUDY-01 \/ S-002/).waitFor();
  await search("lims", "no-such-sample");
  await dlg.getByText(/No matching records in the requested scope/).waitFor();
  await search("lims", "");
  for (const key of ["M-001 r1", "M-002 r1"]) await dlg.getByRole("article",{name:key,exact:true}).waitFor();
  await choose("M-001 r1", "Import selected revision");
  await page.locator(".material-version").filter({hasText:"M-001"}).getByText("Active", {exact:true}).waitFor();
  await button("Review source revisions").click();
  assert.equal(await dlg.getByLabel("Sample ID (optional)").inputValue(), "S-001");
  await dlg.getByRole("button", {name:"Search source"}).click();
  await choose("M-001 r2", "Import selected revision");
  await page.locator(".material-version").getByText("Superseded",{exact:true}).waitFor();
  await button("Review source revisions").click();
  await button("Search source").click();
  await choose("M-001 r3", "Apply source withdrawal");
  await page.locator(".material-version").getByText("Withdrawn",{exact:true}).last().waitFor();
  await button("Browse institutional sources").click();
  await search("eln");
  await choose("NOTE-001 r1", "Register reference");
  const note = page.locator(".material-version").filter({hasText:"NOTE-001"});
  await note.getByText(/Reference only/).waitFor();
  assert.equal(await note.getByRole("link",{name:"Download file"}).count(), 0);
  await page.reload();
  await note.waitFor();
  // Keep a selected source result open while the project permission is revoked elsewhere.
  await button("Browse institutional sources").click();
  await search("lims");
  await dlg.getByRole("article", {name:"M-001 r1",exact:true}).waitFor();
  const settingsTab = await page.context().newPage();
  try {
    await settingsTab.goto(page.url());
    await settingsTab.getByRole("button",{name:"Project settings",exact:true}).click();
    const settings = settingsTab.getByRole("dialog",{name:"Project settings"});
    await settings.getByText("Permissions",{exact:true}).click();
    const grant = settings.getByRole("checkbox",{name:/connector.*institution:lims/});
    assert.equal(await grant.isChecked(),true);
    await grant.uncheck();
    await settings.getByRole("button",{name:"Save settings"}).click();
    await settings.waitFor({state:"hidden"});
  } finally { await settingsTab.close(); }
  await choose("M-001 r1","Import selected revision");
  await dlg.getByRole("alert").filter({hasText:/denied|revoked/i}).waitFor();
  await page.reload();
  await button("Browse institutional sources").click();
  await search("lims");
  await dlg.getByRole("alert").filter({hasText:/denied|revoked/i}).waitFor();
  assert.equal(await dlg.getByRole("article").count(),0);
  await button("Close institutional sources").click();
  await note.waitFor();
  await page.setViewportSize({width:390,height:844});
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  // Older project responses lack the capability flag. Stored provenance still renders.
  await page.route("**/api/sessions", async route => {
    const response = await route.fetch();
    const project = await response.json();
    delete project.institutional_sources_configured;
    await route.fulfill({response, json:project});
  });
  const sourceRequests = [];
  page.on("request", request => {
    const path = new URL(request.url()).pathname;
    if (path.includes("/institutional-sources")) sourceRequests.push(path);
  });
  await page.reload();
  await note.getByText(/STUDY-01 \/ S-001/).waitFor();
  await note.getByText("How to verify", {exact:true}).waitFor();
  await button("Register material").waitFor();
  assert.equal(await button("Review source revisions").count(),0);
  assert.equal(await button("Browse institutional sources").count(),0);
  assert.deepEqual(sourceRequests, []);
  console.log("Institutional records: explicit scoped selection, revision, withdrawal, reference-only review and project permission revocation passed");
};
