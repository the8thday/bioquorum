/* Drive the installed workbench against an isolated migrated project, without a model or kernel. */
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");

module.exports = async function verifyCandidates(page) {
  const button = (owner, name) => owner.getByRole("button", {name, exact: true});
  const record = page.getByRole("region", {name: "Candidate record"});
  async function openEditor(name, owner = page) {
    await button(owner, name).click();
    const dialog = page.getByRole("dialog", {name, exact: true});
    await dialog.waitFor();
    return dialog;
  }
  async function save(dialog, action) {
    const received = page.waitForResponse(r => r.url().endsWith("/api/candidates") && r.request().method() === "POST");
    await button(dialog, action).click();
    const response = await received;
    assert.equal(response.status(), 200, await response.text());
    await dialog.waitFor({state: "hidden"});
  }
  await button(page, "Candidate ledger").click();
  const pending = record.getByRole("region", {name: "Pending proposals"});
  await pending.getByRole("heading", {name: /Archived calculation/}).waitFor();
  await record.getByText("No measurements recorded.").waitFor();
  let dialog = await openEditor("Confirm proposal", pending);
  await save(dialog, "Confirm proposal");
  await pending.waitFor({state: "hidden"});
  const computed = record.locator("article").filter({has: page.getByRole("heading", {name: /Archived calculation/})});
  await computed.getByText("Computed", {exact: true}).waitFor();
  await computed.getByRole("button", {name: /Inspect run/}).click();
  const run = page.getByRole("dialog", {name: "Recorded run"});
  await run.getByRole("heading", {name: "Code hash"}).waitFor();
  await button(run, "Close run").click();

  dialog = await openEditor("Register candidate");
  await dialog.getByLabel("Candidate name").fill("Screen clone");
  await dialog.getByLabel("Creation source").fill("Intake sheet, row 7");
  await save(dialog, "Register candidate");
  await record.getByText(/Sequence not determined/).waitFor();
  await record.getByText("Not checked · no sequence").waitFor();
  assert.equal(await button(record, "Run checks").count(), 0);
  const originalUrl = page.url();
  const candidateId = new URL(originalUrl).searchParams.get("candidate");
  assert.ok(candidateId);
  dialog = await openEditor("Add alias", record);
  await dialog.getByLabel("Alias", {exact: true}).fill("Archive sample");
  await dialog.getByLabel("Alias source").fill("Partner inventory");
  await save(dialog, "Add alias");
  await record.getByText(/Shared alias/).waitFor();

  dialog = await openEditor("Register construct", record);
  const fasta = readFileSync(join(__dirname, "../../examples/v11/data/1N8Z.fasta"), "utf8");
  const heavy = fasta.split(">1N8Z_2|")[1].split(/\r?\n/)[1];
  await dialog.getByLabel("Molecular format").fill("Fab heavy chain");
  await dialog.getByRole("group", {name: "Chains"}).getByLabel("Amino acid sequence").fill(heavy);
  const regions = dialog.getByRole("group", {name: "Variable regions"});
  await button(regions, "Add variable region").click();
  await regions.getByLabel("Label", {exact: true}).fill("VH");
  await regions.getByLabel("Amino acid sequence").fill(heavy.slice(0,120));
  await save(dialog, "Register construct");
  await record.getByText(/Sequence registered/).waitFor();
  assert.equal(new URL(page.url()).searchParams.get("candidate"), candidateId);

  await record.locator("summary").filter({hasText:"Fab heavy chain"}).click();
  const checks = record.getByRole("region", {name:"Domain checks"});
  const scheme = checks.getByLabel("Numbering scheme");
  const cdrs = checks.getByRole("table", {name:/CDR boundaries/});
  await checks.getByText("Not checked in this view.").waitFor();
  await page.route("**/api/candidates/checks", async route => {
    const current = await (await route.fetch()).json();
    await route.fulfill({json:{...current,revision:"stale"}});
  }, {times:1});
  await button(checks, "Run checks").click();
  await checks.getByRole("alert").filter({hasText:/Refresh the ledger/}).waitFor();
  assert.equal(await cdrs.count(), 0);
  for (const [name, firstCDR] of [["IMGT","GFNIKDTY"], ["Kabat","DTYIH"], ["Chothia","GFNIKDT"]]) {
    await scheme.selectOption(name);
    assert.equal(await cdrs.count(), 0);
    const response = page.waitForResponse(r => r.url().endsWith("/api/candidates/checks"));
    await button(checks, "Run checks").click();
    const received = await response;
    assert.equal(received.status(), 200, await received.text());
    const report = await received.json();
    assert.equal(report.scheme, name);
    assert.equal(report.domains.length, 1);
    assert.equal(report.domains[0].cdrs.length, 3);
    await cdrs.getByText(firstCDR, {exact:true}).waitFor();
    await checks.getByText("Not requested", {exact:true}).waitFor();
    await checks.getByText("Deamidation", {exact:true}).first().waitFor();
  }
  await page.setViewportSize({width:390,height:844});
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.setViewportSize({width:1280,height:900});

  dialog = await openEditor("Register batch", record);
  await dialog.getByLabel("Construct", {exact: true}).selectOption({index: 1});
  await dialog.getByLabel("Batch name").fill("Intake lot");
  await dialog.getByLabel("Supplier").fill("Source lab");
  await dialog.getByLabel("Material version").selectOption({index: 1});
  await save(dialog, "Register batch");
  await checks.getByText("Not checked in this view.").waitFor();
  assert.equal(await cdrs.count(), 0);

  for (const [value, kind] of [["3.4", "measured"], ["3.8", "predicted"]]) {
    dialog = await openEditor("Record measurement", record);
    await dialog.getByLabel("Batch", {exact: true}).selectOption({index: 1});
    await dialog.getByLabel("Property", {exact: true}).fill("Assay reading");
    await dialog.getByLabel("Result type").selectOption(kind);
    await dialog.getByLabel("Evidence source").selectOption({index: 1});
    await dialog.getByLabel("Value", {exact: true}).fill(value);
    await dialog.getByLabel("Unit", {exact: true}).fill("µM");
    await dialog.getByLabel("Method").fill("Recorded assay");
    await dialog.getByLabel("Measurement conditions").fill("Reported condition A");
    await dialog.getByLabel("Source location").fill("Sheet 1!B2");
    await save(dialog, "Record measurement");
  }
  await record.getByText("3400 nM", {exact: true}).waitFor();
  assert.equal(await record.getByRole("heading", {name: /Assay reading/}).count(), 2);
  const source = record.getByRole("link", {name: /v1/}).last();
  const materialHref = await source.getAttribute("href");
  assert.match(materialHref, /view=materials.*#material-/);
  await source.click();
  await page.locator(materialHref.slice(materialHref.indexOf("#"))).waitFor();
  await page.goto(originalUrl);
  await record.getByRole("heading", {name: "Screen clone"}).waitFor();

  const other = await page.context().newPage();
  await other.goto(originalUrl);
  await button(other, "Change status").click();
  const stale = other.getByRole("dialog", {name: "Change status"});
  await stale.getByLabel("New status").selectOption("advanced");
  await stale.getByLabel("Reason").fill("Preliminary decision");
  dialog = await openEditor("Change status", record);
  await dialog.getByLabel("New status").selectOption("paused");
  await dialog.getByLabel("Reason").fill("Awaiting independent repeat");
  await save(dialog, "Change status");
  const refused = other.waitForResponse(r => r.url().endsWith("/api/candidates") && r.request().method() === "POST");
  await button(stale, "Change status").click();
  assert.equal((await refused).status(), 409);
  await stale.getByRole("alert").waitFor();
  assert.equal(await stale.getByLabel("Reason").inputValue(), "Preliminary decision");
  await button(stale, "Discard draft and reload").click();
  await stale.waitFor({state: "hidden"});
  await other.locator(".candidate-summary").getByText("Paused", {exact: true}).waitFor();
  await other.close();
  await page.reload();
  await record.locator("header").getByText("Paused", {exact: true}).waitFor();
  await record.getByText(/Record history/).click();
  await record.getByText("Awaiting independent repeat").waitFor();

  dialog = await openEditor("Merge candidates", record);
  await dialog.getByLabel("Merge into").selectOption({index: 1});
  await dialog.getByLabel("Reason").fill("Sample IDs reconciled");
  await save(dialog, "Merge candidates");
  await record.getByRole("heading", {name: "Archive sample", exact: true}).waitFor();
  assert.equal(await record.getByRole("heading", {name: /Assay reading/}).count(), 2);
  await page.goto(originalUrl);
  dialog = await openEditor("Undo merge", record);
  await dialog.getByLabel("Reason").fill("Supplier corrected the identifier");
  await save(dialog, "Undo merge");
  await record.getByRole("heading", {name: "Screen clone"}).waitFor();
  await record.getByText(/Shared alias/).waitFor();
  assert.equal(await record.getByRole("heading", {name: /Assay reading/}).count(), 2);

  await button(page, "Project settings").click();
  const settings = page.getByRole("dialog", {name: "Project settings"});
  const proposals = settings.getByRole("checkbox", {name: "Candidate measurement proposals"});
  assert.equal(await proposals.isChecked(), false);
  await proposals.check();
  assert.equal(await settings.getByLabel("Research profile").inputValue(), "custom");
  await button(settings, "Save settings").click();
  await settings.waitFor({state: "hidden"});
  await button(page, "Project settings").click();
  await proposals.waitFor();
  assert.equal(await proposals.isChecked(), true);
  await button(settings, "Close settings").click();

  await page.setViewportSize({width: 390, height: 844});
  assert.ok(await record.isVisible());
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  console.log("Candidate identity, constructs, batch, repeated values, source drill-down, owner confirmation and merge history passed.");
};
