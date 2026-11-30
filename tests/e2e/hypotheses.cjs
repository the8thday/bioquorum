const assert = require("node:assert/strict");

module.exports = async function hypotheses(page) {
  const button = name => page.getByRole("button", {name,exact:true});
  await button("Research lines").click();
  await button("Record predictions").click();
  const form=page.getByRole("dialog",{name:"Record predictions"});
  await form.getByLabel("Research decision or question").fill("Repeat the flagged sample?");
  for (const [i,title] of ["Control drift","Stable signal"].entries()) {
    const candidate=form.getByRole("group",{name:"Candidate "+(i+1),exact:true});
    await candidate.getByLabel("Explanation",{exact:true}).fill(title);
    await candidate.getByLabel("Testable prediction").fill("An independent repeat distinguishes "+title);
    await candidate.getByLabel("Strongest counterargument").fill("One control");
    await candidate.getByLabel("Missing observation").fill("Repeat measurement");
    await candidate.getByLabel("Result that would lower its rank").fill("Replicate disagrees");
    if (!i) {
      await candidate.getByText("Supporting evidence (0)",{exact:true}).click();
      await candidate.getByRole("checkbox").first().check();
    }
  }
  await form.getByLabel("Reason for ranking").fill("First control reading");
  await form.getByLabel("Next observation").fill("Recheck control");
  await form.getByRole("button",{name:"Save ranking"}).click();
  await page.getByText("Round 1 · First control reading",{exact:true}).click();
  await page.getByText("Rank 1 · Control drift",{exact:true}).waitFor();
  await button("Revise predictions").click();
  const revision=page.getByRole("dialog",{name:"Revise predictions"});
  await revision.getByLabel("Reason for ranking").fill("New samples required to discriminate");
  await revision.getByLabel("Stop condition").selectOption("needs_samples");
  await revision.getByRole("button",{name:"Save ranking"}).click();
  await page.getByText("Round 2 · New samples required to discriminate",{exact:true}).waitFor();
  await page.reload();
  await button("Research lines").click();
  await page.getByText("Round 1 · First control reading",{exact:true}).waitFor();
  await page.getByText("Round 2 · New samples required to discriminate",{exact:true}).click();
  await page.getByText("Stopped · New samples required",{exact:true}).waitFor();
  assert.equal(await button("Revise predictions").count(),0);
  await page.setViewportSize({width:390,height:844});
  assert.ok(await page.locator(".hypothesis-version:visible").evaluate(el=>el.scrollWidth<=innerWidth));
  console.log("Hypothesis entry, evidence selection, revisions, stopping and reload passed");
};
