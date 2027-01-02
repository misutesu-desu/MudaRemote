import { build } from "esbuild"
import { readFileSync, writeFileSync, mkdtempSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { execFileSync } from "node:child_process"

const temp = mkdtempSync(join(tmpdir(), "muda-ui-"))
execFileSync("python", ["../android/generate_schema.py", "..", temp])
const {fields} = JSON.parse(readFileSync(join(temp, "android_schema.json"), "utf8"))
fields.inactive_hours = {label:"Inactive hours", section:"Timing and Humanization", default:[], type:"json"}
Object.assign(fields.kakera_power_thresholds, {type:"json", default:{}})
fields.max_perks_list.description = "Pick one, or write your own $mm list that shows spheres, such as $mmz-20."
fields.series_wishlist.section = "Wishlist and Farming"
const layout = await build({ entryPoints: ["settings.ts"], bundle:true, write:false, format:"esm" })
const {layoutProblems} = await import("data:text/javascript;base64," + Buffer.from(layout.outputFiles[0].contents).toString("base64"))
const problems = layoutProblems(Object.keys(fields))
if (problems.length) throw Error("settings.ts: " + problems.join("; "))
execFileSync(process.execPath, ["node_modules/tailwindcss/lib/cli.js", "--content", "./App.tsx,./controls.tsx",
  "-i", "style.css", "-o", join(temp, "style.css"), "--minify"])
const css = readFileSync(join(temp, "style.css"), "utf8")
const result = await build({ entryPoints: ["App.tsx"], bundle:true, write:false, minify:true, target:"es2020" })
const js = result.outputFiles[0].text.replace(/<\/script/gi, "<\\/script")
const html = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline' 'unsafe-eval'; img-src data: https://cdn.discordapp.com https://media.discordapp.net https://mudae.net https://www.mudae.net https://img.mudae.net">
<title>MudaRemote</title><style>${css}</style></head><body><div id="root"></div><script>${js}</script></body></html>`
writeFileSync("../mudae_core/player.json", JSON.stringify({html, fields}))
console.log(Object.keys(fields).length, "settings packaged")
