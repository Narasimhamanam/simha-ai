import { chromium } from "playwright";
import { mkdir, writeFile } from "node:fs/promises";
const browser = await chromium.launch({args:["--no-sandbox"]});
const page=await browser.newPage({reducedMotion:"reduce",deviceScaleFactor:1});
await mkdir("review",{recursive:true});
const report=[];
for(const [width,height] of [[1440,1030],[820,1180],[390,844]]){
  await page.setViewportSize({width,height});
  await page.goto("http://127.0.0.1:5173/__ui");
  for(const [key,name] of [["savanna","Savanna Gold"],["aurora","Aurora Teal"],["dusk","Ivory Indigo"]]){
    await page.getByRole("button",{name,exact:true}).click();
    for(const mode of ["Dark","Light"]){
      await page.getByRole("button",{name:mode,exact:true}).click();
      await page.locator(`html[data-theme="${key}"][data-mode="${mode.toLowerCase()}"]`).waitFor();
      await page.evaluate(()=>document.fonts.ready);
      const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth);
      if(overflow)throw Error("Overflow: "+[width,key,mode]);
      await page.screenshot({path:`review/${key}-${mode.toLowerCase()}-${width}.png`,fullPage:true});
      report.push({width,key,mode,overflow});
    }
  }
}
await writeFile("review/results.json",JSON.stringify(report,null,2));
await browser.close();
