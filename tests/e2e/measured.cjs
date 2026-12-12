/* Use the served workbench and registered development reports. */
const assert = require("node:assert/strict");

module.exports = async function verifyMeasured(page) {
  const button = (owner, name) => owner.getByRole("button", {name, exact:true});
  const editor = page.getByRole("dialog", {name:"Import measurements"});
  const record = page.getByRole("region", {name:"Candidate record"});
  const imported = page.locator(".import-history");
  async function submit(dialog,name) {
    const response = page.waitForResponse(r=>r.url().endsWith("/api/candidates/measured") && r.request().method()==="POST");
    await button(dialog,name).click();
    const result=await response;
    assert.equal(result.status(),200,await result.text());
    return result.json();
  }
  async function optionByText(select, text) {
    const value=await select.locator("option").filter({hasText:text}).first().getAttribute("value");
    assert.ok(value);
    await select.selectOption(value);
  }

  await button(page,"Candidate ledger").click();
  await button(page,"Import measurements").click();
  await editor.getByLabel("Template name").fill("Partner KD");
  await editor.getByLabel("Candidate column",{exact:true}).fill("Clone");
  await editor.getByLabel("Value column",{exact:true}).fill("Result");
  for(const [field,value] of [["property","KD"],["unit","nM"],["method","BLI"],["conditions","25 C"]]) {
    await editor.getByLabel("Read "+field+" from").selectOption("constant");
    await editor.getByLabel(field+" constant",{exact:false}).fill(value);
  }
  await submit(editor,"Confirm mapping");
  await optionByText(editor.getByLabel("Table material"),"cro-table.csv");
  await optionByText(editor.getByLabel("Confirmed column mapping"),"Partner KD");
  const table=await submit(editor,"Import table");
  assert.equal(table.result.accepted,2);
  await record.getByText("Source located",{exact:true}).waitFor();
  await record.getByText("Attribution confirmed",{exact:true}).waitFor();
  await button(page,"Import measurements").click();
  await editor.getByLabel("Import operation").selectOption("pdf");
  await optionByText(editor.getByLabel("PDF material"),"dev-binding.pdf");
  async function pdfRow(index,clone,value,method,pnum,quote) {
    if(index>1) await button(editor,"Add report row").click();
    const row=editor.getByRole("group",{name:"Report row "+index,exact:true});
    await optionByText(row.getByLabel("Candidate",{exact:true}),clone);
    await row.getByLabel("Property",{exact:true}).fill("KD");
    await row.getByLabel("Value",{exact:true}).fill(value);
    await row.getByLabel("Reported unit").fill("nM");
    await row.getByLabel("Method",{exact:true}).fill(method);
    await row.getByLabel("Measurement conditions").fill("25 C");
    await row.getByLabel("PDF page").fill(pnum);
    await row.getByLabel("Verbatim quotation").fill(quote);
  }
  const firstQuote="Clone A7 | KD | 3.20 nM | SPR";
  await pdfRow(1,"Clone A7","3.2","SPR","1",firstQuote);
  if (process.platform!=="darwin" && require("node:child_process").spawnSync("pdftotext",["-v"]).error?.code==="ENOENT") {
    const response = page.waitForResponse(r=>r.url().endsWith("/api/candidates/measured") && r.request().method()==="POST");
    await button(editor,"Verify PDF rows").click();
    assert.equal((await response).status(),400);
    await editor.getByRole("alert").filter({hasText:/pdftotext|PDFKit/}).waitFor();
    console.log("Mapped table passed. Local PDF reader unavailable; verified the workbench reports this dependency.");
    return;
  }
  await pdfRow(2,"Clone A7","12.6","SPR","1","Clone B2 | KD | 12.6 nM | SPR");
  await pdfRow(3,"Clone B2","4.1","BLI","2","Clone A7 | KD | 4.1 nM | BLI");
  await pdfRow(4,"Clone A7","3.2","SPR","2",firstQuote);
  const pdf=await submit(editor,"Verify PDF rows");
  assert.equal(pdf.result.accepted,3);
  assert.equal(pdf.result.rejected.length,1);
  await page.getByText("3 accepted · 1 rejected",{exact:true}).waitFor();
  await record.getByText("Attribution pending",{exact:true}).first().waitFor();
  await imported.locator("summary").first().click();
  const pdfImport = imported.locator("article").filter({hasText:"dev-binding.pdf"});
  await pdfImport.getByText("1 rejected row",{exact:true}).click();
  await pdfImport.locator(".import-rejections li").filter({hasText:/page/i}).waitFor();
  await button(pdfImport,"Review batch").click();
  const review=page.getByRole("dialog",{name:"Review batch"});
  const second=review.getByRole("group",{name:"KD · 12.6 nM"});
  await second.getByLabel("Decision").selectOption("correct");
  await optionByText(second.getByLabel("Candidate",{exact:true}),"Clone B2");
  await second.getByLabel("Reason").fill("Confirmed sample ID in report");
  const third=review.getByRole("group",{name:"KD · 4.1 nM"});
  await third.getByLabel("Decision").selectOption("exclude");
  await third.getByLabel("Reason").fill("Measurement outside intake scope");
  const adjudicated=await submit(review,"Apply attribution decisions");
  const importedRows=adjudicated.snapshot.measurements.filter(r=>r.import_id===pdf.result.import_id);
  assert.equal(importedRows.length,3);
  assert.ok(importedRows.every(r=>r.evidence_grade==="sourced"));
  assert.equal(importedRows.filter(r=>r.attribution_status==="excluded").length,1);
  const confirmed=record.locator("article").filter({has:page.getByRole("heading",{name:"KD 3.2 nM"})});
  await confirmed.getByText("Attribution confirmed",{exact:true}).waitFor();
  await confirmed.getByText("Source located",{exact:true}).waitFor();
  await button(confirmed,"Check independent agreement").click();
  const agreement=page.getByRole("dialog",{name:"Check independent agreement"});
  await optionByText(agreement.getByLabel("Independent measurement"),"2.9 nM");
  await agreement.getByLabel("Basis for orthogonal methods").fill("Independent BLI and SPR detection readouts");
  await agreement.getByLabel("Absolute tolerance").fill("0.5");
  await submit(agreement,"Check independent agreement");
  await confirmed.getByText("Independent measurements agree",{exact:true}).waitFor();
  await confirmed.getByText("Independent check · within tolerance").click();
  await confirmed.getByText("0.5 nM",{exact:true}).waitFor();
  for (const [name,value] of [["dev-binding.pdf","3.2"],["cro-table.csv","2.9"]]) {
    const report=imported.locator("article").filter({hasText:name});
    await button(report,"Review batch").click();
    const row=review.getByRole("group",{name:"KD · "+value+" nM"});
    await row.getByLabel("Decision").selectOption("correct");
    await row.getByLabel("Property",{exact:true}).fill("KD human");
    await row.getByLabel("Reason").fill("Specify assay target");
    await submit(review,"Apply attribution decisions");
  }
  await page.reload();
  const corrected=record.locator("article").filter({has:page.getByRole("heading",{name:"KD human 3.2 nM"})});
  await corrected.getByText("Needs review",{exact:true}).waitFor();
  assert.equal(await button(record,"Check independent agreement").count(),2);
  assert.equal(await button(record,"Link recalculation").count(),2);
  await button(corrected,"Check independent agreement").click();
  await optionByText(agreement.getByLabel("Independent measurement"),"2.9 nM");
  await agreement.getByLabel("Basis for orthogonal methods").fill("BLI and SPR after target correction");
  await agreement.getByLabel("Absolute tolerance").fill("0.5");
  await submit(agreement,"Check independent agreement");
  await corrected.getByText("Independent measurements agree",{exact:true}).waitFor();
  assert.equal(await record.getByText("Needs review",{exact:true}).count(),0);
  await corrected.getByRole("link",{name:/dev-binding\.pdf/}).click();
  const material=page.getByRole("article",{name:"dev-binding.pdf, version 1",exact:true});
  await button(material,"Withdraw version").click();
  await page.getByLabel("Withdrawal reason").fill("Supplier retracted report");
  await button(page,"Confirm withdrawal").click();
  await button(material,"View impact").click();
  const impact=page.getByRole("dialog");
  const measurement=impact.getByRole("link",{name:/KD/}).first();
  await measurement.click();
  await record.getByText("Needs review",{exact:true}).first().waitFor();
  assert.match(page.url(),/#measurement-/);
  await page.reload();
  await record.getByText("Needs review",{exact:true}).first().waitFor();
  assert.equal(await button(record,"Check independent agreement").count(),0);
  assert.equal(await button(record,"Link recalculation").count(),0);
  await record.getByText(/Record history/).click();
  await record.getByText("measured attribution reviewed",{exact:true}).first().waitFor();
  await record.getByText(/Confirmed sample ID in report/).first().waitFor();
  await button(page,"Import measurements").click();
  await editor.getByLabel("Import operation").selectOption("scan");
  await optionByText(editor.getByLabel("PDF material"),"measured-scan.pdf");
  const scanRow=editor.getByRole("group",{name:"Report row 1"});
  await optionByText(scanRow.getByLabel("Candidate",{exact:true}),"Clone A7");
  await scanRow.getByLabel("Property",{exact:true}).fill("Yield");
  await scanRow.getByLabel("Value",{exact:true}).fill("4.8");
  await scanRow.getByLabel("Reported unit").fill("mg/mL");
  await scanRow.getByLabel("Method",{exact:true}).fill("Reported measurement");
  const scan=await submit(editor,"Record scan rows");
  const point=scan.snapshot.measurements.find(m=>m.import_id===scan.result.import_id);
  assert.equal(point.evidence_grade,"unsourced");
  await record.getByText("No verified source location",{exact:true}).waitFor();
  await button(page,"Project settings").click();
  const settings=page.getByRole("dialog",{name:"Project settings"});
  const flag=settings.getByRole("checkbox",{name:"PDF measurement proposals",exact:true});
  assert.equal(await flag.isChecked(),false);
  await flag.check();
  await button(settings,"Save settings").click();
  await settings.waitFor({state:"hidden"});
  await button(page,"Project settings").click();
  assert.equal(await flag.isChecked(),true);
  await button(settings,"Close settings").click();
  await page.setViewportSize({width:390,height:844});
  await button(page,"Import measurements").click();
  assert.ok(await editor.isVisible());
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  console.log("Measured tables, page verification, batch attribution, withdrawal, impact links and settings passed.");
};
