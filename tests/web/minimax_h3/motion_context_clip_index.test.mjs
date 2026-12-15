import assert from 'node:assert/strict';
import { test } from 'node:test';
import { extensionNamed, resetApp } from '../support/app.mjs';
import { makeGraph, makeNode } from '../support/litegraph.mjs';
import '../../../web/js/minimax_h3/motion_context_clip_index.js';

const type = 'ArisuMiniMaxH3MotionContextClipIndex';
const definition = { prototype: {} };
extensionNamed('Arisu.MiniMaxH3.MotionContextClipIndex').beforeRegisterNodeDef(definition, { name: type });

function addPair(graph, id, number) {
  const index = makeNode({ id, type, graph, widgets: [{ name: 'clip_number', value: number }], outputs: ['save_index', 'load_index'] });
  const chain = makeNode({ id: id + 1, type: 'MiniMaxH3MotionContextChain', graph });
  const panel = { meta: {} };
  chain._h3mc = panel;
  const targets = ['Save', 'Load'].map((role, slot) => {
    const target = makeNode({
      id: id + 2 + slot,
      type: `MiniMaxH3MotionContext${role}Latent`,
      graph,
      inputs: [{ name: 'clip_index', link: slot }],
      widgets: [{ name: 'clip_index', value: 0 }],
    });
    target.getInputLink = (input) => (target.inputs[input].link == null ? null : { origin_id: id, origin_slot: slot });
    return target;
  });
  graph.groups.push({ nodes: [index, chain, ...targets], recomputeInsideNodes() {} });
  index.getOutputNodes = (slot) => (targets[slot].getInputLink(0) ? [targets[slot]] : null);
  Object.assign(index, definition.prototype);
  index.onNodeCreated();
  index.onAfterGraphConfigured();
  return { index, panel, number: index.widgets[0], save: targets[0].widgets[0], load: targets[1].widgets[0], loader: targets[1] };
}

test('Motion Context Chain and manual jumps share one clip number only while wired to that pair', () => {
  const graph = makeGraph();
  resetApp(graph);
  graph.groups = [];
  const { index, panel, number, save, load, loader } = addPair(graph, 1, 6);
  const other = addPair(graph, 5, 12);
  const position = () => [number.value, load.value, save.value];
  assert.deepEqual(position(), [6, 5, 6]);
  number.value = 3;
  number.callback(3);
  assert.deepEqual(position(), [3, 2, 3]);
  assert.equal(panel.meta.textContent, 'Load 2 / Save 3');
  assert.equal(other.panel.meta.textContent, 'Load 11 / Save 12');

  // Approve and automatic chaining read both indices before assigning them
  // directly, without callbacks or an event loop turn before queueing.
  for (const expected of [4, 5]) {
    const nextLoad = load.value + 1;
    const nextSave = save.value + 1;
    load.value = nextLoad;
    save.value = nextSave;
    assert.deepEqual(position(), [expected, expected - 1, expected]);
  }
  load.value = 0;
  save.value = 1;
  assert.deepEqual(position(), [1, 0, 1]);
  assert.equal(other.number.value, 12);
  number.value = 9999;
  load.value = 9999;
  assert.deepEqual(position(), [9999, 9998, 9999]);

  // A disconnected widget retains its last effective value and is independent.
  loader.disconnectInput(0);
  index.onConnectionsChange();
  save.value = 7;
  assert.deepEqual(position(), [7, 9998, 7]);
  load.value = 20;
  assert.deepEqual(position(), [7, 20, 7]);
  loader.inputs[0].link = 1;
  index.onConnectionsChange();
  assert.deepEqual(position(), [7, 6, 7]);
  index.onRemoved();
  number.value = 20;
  assert.deepEqual(position(), [20, 6, 7]);
});
