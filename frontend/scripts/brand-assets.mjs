import sharp from "sharp";
import {readFile} from "node:fs/promises";
const svg=await readFile("public/favicon.svg","utf8");
for(const size of [32,180,512]) await sharp(Buffer.from(svg)).resize(size,size).png().toFile(`public/lion-${size}.png`);
const mark=svg.replace("<svg ","<svg x='96' y='200' width='200' height='200' ");
await sharp(Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630"><rect width="1200" height="630" fill="#171310"/>${mark}<text x="330" y="340" fill="#F4EFE6" font-family="serif" font-size="100">Simha AI</text></svg>`)).png().toFile("public/social-preview.png");
await sharp(Buffer.from(svg)).resize(340,340).extend({top:86,bottom:86,left:86,right:86,background:"#171310"}).png().toFile("public/lion-maskable.png");
