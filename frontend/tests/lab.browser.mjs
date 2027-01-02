import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { mkdtemp, readFile, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';
import process from 'node:process';

// Check actual painting order as well as coordinates: a visible DOM card can
// still be covered by lightweight-charts' canvases.
const harness = `
import React from 'react';
import { createRoot } from 'react-dom/client';
import Lab, { formatLabStrike } from './src/Lab';
const nextPaint = () => new Promise(resolve => window.requestAnimationFrame(resolve));
const browserFrame = window.requestAnimationFrame.bind(window);
window.requestAnimationFrame = callback => setTimeout(() => callback(performance.now()), 16);
window.cancelAnimationFrame = id => clearTimeout(id);
const wait = () => new Promise(resolve => setTimeout(resolve, 120));
// ResizeObserver is delivered by the browser's rendering loop, not its virtual
// timer clock. Wait for native frames after changing layout.
const layout = async () => { await new Promise(browserFrame); await new Promise(browserFrame); await nextPaint(); await wait(); };
const ensure = (condition, message) => { if (!condition) throw new Error(message); };
const rootElement = document.getElementById('root');
const root = createRoot(rootElement);
const render = () => root.render(React.createElement(React.StrictMode, null, React.createElement(Lab)));
const cards = () => [...document.querySelectorAll('[data-lab-card]')];
const bounds = () => cards().map(card => card.getBoundingClientRect());
function visible(label) {
  const pane = document.querySelector('.lab-card-layer').getBoundingClientRect();
  const rectangles = bounds();
  cards().forEach((card, index) => {
    const r = rectangles[index];
    ensure(r.width > 0 && r.height > 0 && getComputedStyle(card).visibility === 'visible', label + ': hidden ' + card.dataset.labCard);
    ensure(r.left >= pane.left && r.right <= pane.right && r.top >= pane.top && r.bottom <= pane.bottom, label + ': clipped ' + card.dataset.labCard);
    for (const [fx, fy] of [[0.2, 0.2], [0.5, 0.5], [0.8, 0.8]]) {
      const top = document.elementFromPoint(r.left + r.width * fx, r.top + r.height * fy);
      ensure(top && card.contains(top), label + ': card covered by ' + top?.tagName + ' (' + card.dataset.labCard + ') ' + JSON.stringify({ card: r.toJSON(), pane: pane.toJSON(), root: rootElement.getBoundingClientRect().toJSON() }));
    }
  });
  const centerX = (Math.min(...rectangles.map(r => r.left)) + Math.max(...rectangles.map(r => r.right))) / 2;
  const centerY = (Math.min(...rectangles.map(r => r.top)) + Math.max(...rectangles.map(r => r.bottom))) / 2;
  ensure(Math.abs(centerX - (pane.left + pane.width / 2)) < 12, label + ': not centered horizontally');
  ensure(Math.abs(centerY - (pane.top + pane.height / 2)) < 12, label + ': not centered vertically');
}
function key(code, target = window) {
  const event = new KeyboardEvent('keydown', { code, key: code === 'KeyO' ? 'o' : '0', ctrlKey: true, bubbles: true, cancelable: true });
  target.dispatchEvent(event);
  return event;
}
async function drag(card, dx, dy) {
  const r = card.getBoundingClientRect(), x = r.left + 10, y = r.top + 10;
  // Synthetic pointer dispatch has no browser pointer capture; React's real
  // handlers, card positions and the real chart remain under test.
  card.setPointerCapture = () => {};
  card.hasPointerCapture = () => false;
  card.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0, pointerId: 7, clientX: x, clientY: y }));
  card.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, buttons: 1, pointerId: 7, clientX: x + dx, clientY: y + dy }));
  card.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 7 }));
  await wait();
}
async function run() { try {
  render(); await wait(); await wait();
  // Run occlusion checks first so the previous two-card regression fails for
  // the actual cause, rather than only for the newly requested third card.
  visible('initial');
  const simulators = [...document.querySelectorAll('.lab-icon-simulator')];
  ensure(simulators.length === 2, 'Expected two state simulators');
  ensure(simulators[1].querySelector('h2').textContent === 'Simulador de estados 2', 'Second simulator title changed');
  const simulatorLabels = () => simulators.map(simulator => simulator.querySelector('strong').textContent);
  ensure(simulatorLabels().join('|') === 'Standby|Standby', 'Simulators do not start in standby');
  simulators[1].querySelector('button').click(); await wait();
  ensure(simulatorLabels().join('|') === 'Standby|Futuro ativo', 'Second simulator changed the first');
  simulators[0].querySelector('button').click(); await wait();
  simulators[0].querySelector('button').click(); await wait();
  ensure(simulatorLabels().join('|') === 'Passado|Futuro ativo', 'First simulator changed the second');
  ensure(cards().length === 3, 'Expected exactly three cards');
  const [original, second, third] = cards();
  ensure(new Set(cards().map(card => card.dataset.labCard)).size === 3, 'Cards share an identity');
  ensure(original.querySelector('th')?.colSpan === 3, 'Production expiry heading changed');
  ensure(original.querySelectorAll('tr').length === 7, 'Production rows changed');
  ensure(second.querySelectorAll('tr').length === 6 && [...second.querySelectorAll('tr')].every(row => row.cells.length === 4), 'Card 2 lost the condensed rows');
  ensure([...third.querySelectorAll('tr')].every((row, index) => [...row.cells].every((cell, column) => cell.textContent === (column === 1 ? second.querySelectorAll('tr')[index].cells[column].textContent.slice(0, 5) : column === 2 ? formatLabStrike(second.querySelectorAll('tr')[index].cells[column].textContent) : second.querySelectorAll('tr')[index].cells[column].textContent))), 'Card 3 rows or shortened dates changed');
  ensure([...third.querySelectorAll('tr:first-child td')].every((cell, column) => parseFloat(getComputedStyle(cell).paddingLeft) === (column === 1 ? 8 : 4)), 'Card 3 column padding changed');
  ensure(formatLabStrike('35.500') === '35.5' && formatLabStrike('32.500') === '32.5' && formatLabStrike('40.000') === '40', 'Card 3 strike format changed');
  ensure(third.querySelector('tr td:nth-child(3)').getBoundingClientRect().width < second.querySelector('tr td:nth-child(3)').getBoundingClientRect().width, 'Card 3 strike column is not compact');
  const before = bounds();
  await drag(third, 80, 65);
  const after = bounds();
  ensure(Math.abs(after[2].left - before[2].left - 80) < 2 && Math.abs(after[2].top - before[2].top - 65) < 2, 'Card 3 cannot be moved independently');
  ensure(after[0].left === before[0].left && after[1].left === before[1].left, 'Moving Card 3 moved another card');
  ensure(third.classList.contains('selected') && !second.classList.contains('selected'), 'Selection is not independent');
  await drag(third, 1200, 900);
  // Change both chart axes as well as card positions before recovering.
  window.actualChart.timeScale().setVisibleLogicalRange({ from: 1700, to: 1720 });
  window.actualChart.priceScale('right').setVisibleRange({ from: 70000, to: 80000 });
  await wait();
  ensure(key('Digit0').defaultPrevented, 'Ctrl+0 was not intercepted'); await wait(); await wait();
  visible('Ctrl+0 recovery');
  const distance = bounds()[2].left - bounds()[1].left;
  ensure(key('KeyO').defaultPrevented, 'Ctrl+O was not intercepted'); await wait();
  visible('Ctrl+O recovery');
  ensure(Math.abs(bounds()[2].left - bounds()[1].left - distance) < 2, 'Repeated fitting changes the layout');
  for (const code of ['Numpad0']) { ensure(key(code).defaultPrevented, code + ' not intercepted'); await wait(); visible(code); }
  const input = document.createElement('input'); document.body.append(input);
  ensure(!key('Digit0', input).defaultPrevented, 'Typing field shortcuts were intercepted'); input.remove();
  rootElement.style.width = '580px'; rootElement.style.height = '420px'; await layout();
  visible('resize smaller');
  rootElement.style.width = '1100px'; rootElement.style.height = '700px'; await layout();
  visible('resize larger');
  root.render(null); await wait();
  ensure(!key('Digit0').defaultPrevented, 'Shortcut listener survived unmount');
  rootElement.style.display = 'none'; render(); await wait();
  rootElement.style.display = 'block'; await layout();
  visible('delayed layout and remount');
  ensure(cards().length === 3, 'Remount duplicated cards');
  document.getElementById('result').textContent = JSON.stringify({ ok: true, cards: 3, paintingOrder: true, independentDrag: true, shortcuts: ['Ctrl+0', 'Ctrl+O', 'Ctrl+Numpad0'], resize: true, strictModeRemount: true });
} catch (error) { document.getElementById('result').textContent = JSON.stringify({ ok: false, error: String(error), stack: error.stack }); } }
run();
`;

const actual = resolve(`node_modules/lightweight-charts/dist/lightweight-charts.${process.argv[2] === 'production' ? 'production' : 'development'}.mjs`);
const bundle = await build({ stdin: { contents: harness, resolveDir: resolve('.'), loader: 'jsx' }, bundle: true, write: false,
  platform: 'browser', format: 'iife', loader: { '.css': 'empty' }, define: { 'process.env.NODE_ENV': '"development"' }, plugins: [{
    name: 'capture-public-chart-api', setup(builder) {
      builder.onResolve({ filter: /^lightweight-charts$/ }, () => ({ path: 'capture', namespace: 'capture' }));
      builder.onLoad({ filter: /.*/, namespace: 'capture' }, () => ({ resolveDir: resolve('.'), contents:
        `export * from ${JSON.stringify(actual)}; import { createChart as original } from ${JSON.stringify(actual)};
         export function createChart(...args) { const chart = original(...args); window.actualChart = chart; return chart; }` }));
    },
  }] });
const directory = await mkdtemp(join(tmpdir(), 'optimo-lab-'));
const html = join(directory, 'test.html');
const css = (await Promise.all(['src/styles.css', 'src/lab.css'].map(path => readFile(path, 'utf8')))).join('\n');
await writeFile(html, `<!doctype html><html><head><style>${css}\n#root{width:1100px;height:700px}</style></head><body><div id="root"></div><pre id="result">pending</pre><script>${bundle.outputFiles[0].text.replaceAll('</script>', '<\\/script>')}</script></body></html>`);
const run = spawnSync(process.env.CHROME_PATH ?? 'C:/Program Files/Google/Chrome/Application/chrome.exe', [
  '--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check', `--user-data-dir=${join(directory, 'profile')}`,
  '--dump-dom', '--virtual-time-budget=10000', '--window-size=1280,900', pathToFileURL(html).href,
], { encoding: 'utf8', timeout: 45000, windowsHide: true, maxBuffer: 8 * 1024 * 1024 });
assert.equal(run.status, 0, String(run.error ?? run.stderr));
const output = run.stdout.match(/<pre id="result">([^<]*)<\/pre>/)?.[1];
assert.ok(output && output !== 'pending', 'Browser did not finish the Lab test');
const result = JSON.parse(output.replaceAll('&quot;', '"').replaceAll('&amp;', '&').replaceAll('&gt;', '>').replaceAll('&lt;', '<'));
assert.equal(result.ok, true, JSON.stringify(result));
process.stdout.write(`${JSON.stringify(result)}\n`);
