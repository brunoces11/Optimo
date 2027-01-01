import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { mkdtemp, readFile, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';
import process from 'node:process';
import console from 'node:console';

const harness = `
import React from 'react';
import { createRoot } from 'react-dom/client';
import Dash from './src/Dash';
const value = {metadata:{source:'Deribit',instrument:'BTC-PERPETUAL',start:'2026-10-02T15:00:00Z',end:'2026-12-31T15:00:00Z',threshold:2,primary:'1H',internal:'15M'},count:103,candidates:1141,amplitude:{median:2.63,top:[{start:'2026-12-04T22:00:00Z',amplitude:16.13,duration:2}]},duration:Array.from({length:8},(_,i)=>({hours:i+1,count:i===0?70:i===1?21:0})),intervals:{median:6,min:1,max:392,count:102,bins:[{label:'1–3 h',count:44}]},internal:{candles:441,hours:285,daily:[{date:'2026-10-02',count:1},{date:'2026-10-03',count:2}]},volume_reflex:{before:43,overlap:50,complete:103}};
window.fetch=async()=>({ok:true,json:async()=>value});
const wait=()=>new Promise(resolve=>setTimeout(resolve,60));
const check=(ok,message)=>{if(!ok)throw new Error(message)};
async function run(){try{createRoot(document.getElementById('root')).render(React.createElement(Dash));await wait();await wait();const cards=[...document.querySelectorAll('.dash-card')];check(cards.length===6,'six cards');check(document.body.textContent.includes('441'),'real count');for(const card of cards){card.click();await wait();const dialog=document.querySelector('dialog');check(dialog.open,'dialog opens '+card.textContent);check(dialog.querySelector('h2'),'dialog title');dialog.querySelector('button').click();await wait();check(!dialog.open,'dialog closes')}document.getElementById('result').textContent='PASS';}catch(e){document.getElementById('result').textContent='FAIL '+e.message}}
run();`;
const bundle = await build({ stdin: { contents: harness, resolveDir: resolve('.'), loader: 'jsx' }, bundle: true, write: false, platform: 'browser', format: 'iife', loader: { '.css': 'empty' }, define: { 'process.env.NODE_ENV': '"development"' } });
const dir = await mkdtemp(join(tmpdir(), 'optimo-dash-'));
const html = join(dir, 'test.html');
const css = (await Promise.all(['src/styles.css', 'src/dash.css'].map(path => readFile(path, 'utf8')))).join('\n');
await writeFile(html, `<!doctype html><html><head><style>${css}</style></head><body><div id="root"></div><pre id="result">pending</pre><script>${bundle.outputFiles[0].text.replaceAll('</script>', '<\\/script>')}</script></body></html>`);
const run = spawnSync(process.env.CHROME_PATH ?? 'C:/Program Files/Google/Chrome/Application/chrome.exe', ['--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check', `--user-data-dir=${join(dir, 'profile')}`, '--dump-dom', '--virtual-time-budget=10000', '--window-size=1280,900', pathToFileURL(html).href], { encoding: 'utf8', timeout: 45000, windowsHide: true, maxBuffer: 8 * 1024 * 1024 });
assert.equal(run.status, 0, String(run.error ?? run.stderr));
assert.match(run.stdout, /<pre id="result">PASS<\/pre>/, run.stdout.match(/<pre id="result">[^<]*<\/pre>/)?.[0] ?? run.stderr);
console.log('Dash: six cards open and close in Chrome.');
