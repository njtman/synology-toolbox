import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

class Element {
  children = [];
  value = '';
  dataset = {};
  append(child) { this.children.push(child); }
  replaceChildren() { this.children = []; }
  setAttribute(name, value) { this[name] = value; }
}

test('dashboard filters, interrupted pairs and pagination preserve the run scope', () => {
  const html = readFileSync(new URL('dashboard/cleanup.html', import.meta.url), 'utf8');
  const elements = Object.fromEntries([...html.matchAll(/id="(\w+)"/g)].map(m => [m[1], new Element()]));
  const document = {getElementById: id => elements[id], createElement: () => new Element()};
  const rows = Array.from({length: 51}, (_, n) => ({
    state: 'pending', kind: 'Rename', reason: '', files: [{src: 'Trip '+n, dst: 'Photo '+n}]
  }));
  rows.push({state: 'applying', kind: 'Live Photo', reason: '', files: [
    {src: 'Day.heic', dst: 'Day.heic'}, {src: 'Clips/Day.mov', dst: 'Day.mov'}
  ]});
  const data = {run:'012345abcdef', root:'Example', media:53, only:'both', rows};
  const code = html.match(/<script>([\s\S]+)<\/script>/)[1].replace('/*DATA*/', JSON.stringify(data));
  runInNewContext(code, {document, window:{scrollTo(){}}});
  assert.equal(elements.rows.children.length, 50);
  elements.next.onclick();
  assert.equal(elements.rows.children.length, 2);
  elements.tabs.children.find(b => b.textContent === 'Interrupted').onclick();
  assert.equal(elements.rows.children.length, 1);
  assert.equal(elements.rows.children[0].children.length, 3);
  elements.query.value = 'trip';
  elements.query.oninput();
  assert.equal(elements.rows.children.length, 0);
  assert.equal(elements.apply.textContent, 'python3 scripts/photo_cleanup.py apply 012345abcdef');
});
