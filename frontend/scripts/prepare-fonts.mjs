import {mkdir,readdir,copyFile} from "node:fs/promises";
const faces=[["inter","latin"],["fraunces","latin"],["sora","latin"],["instrument-serif","latin"],["jetbrains-mono","latin"],["noto-sans-telugu","telugu"],["noto-sans-devanagari","devanagari"]];
await mkdir("public/fonts",{recursive:true});
for(const [family,subset] of faces){
 const variable=family!=="instrument-serif";
 const root=`node_modules/@fontsource${variable?"-variable":""}/${family}`;
 const files=await readdir(root+"/files");
 const file=files.find(f=>f===`${family}-${subset}-${variable?"wght":"400"}-normal.woff2`);
 if(!file)throw Error(family+": "+files.slice(0,12).join(","));
 await copyFile(root+"/files/"+file,`public/fonts/${family}.woff2`);
 const license=(await readdir(root)).find(f=>/^ofl|^license/i.test(f));
 if(license)await copyFile(root+"/"+license,`public/fonts/${family}-LICENSE.txt`);
}
