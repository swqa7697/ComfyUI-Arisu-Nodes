import { app } from '../../../../scripts/app.js';

const INDEX = 'ArisuMiniMaxH3MotionContextClipIndex';
const SAVE = 'MiniMaxH3MotionContextSaveLatent';
const LOAD = 'MiniMaxH3MotionContextLoadLatent';
const CHAIN = 'MiniMaxH3MotionContextChain';
const bindings = new WeakMap();

function clipNumber(node) {
  return node.widgets.find((widget) => widget.name === 'clip_number');
}

// Motion Context reads both widgets, then writes Load and Save synchronously
// before queuing. It never calls their callbacks. Both writes describe the
// same clip, so expose two views of one number while the wires are present.
function bind(node, target, offset, bound) {
  const slot = target.inputs.findIndex((input) => input.name === 'clip_index');
  const link = slot < 0 ? null : target.getInputLink(slot);
  if (link?.origin_id !== node.id || link.origin_slot !== offset) return;
  const widget = target.widgets.find((item) => item.name === 'clip_index');
  const original = widget && Object.getOwnPropertyDescriptor(widget, 'value');
  if (!widget || original?.configurable === false) {
    app.extensionManager.toast.add({
      severity: 'warn',
      summary: 'Motion Context Clip Index',
      detail: 'Chain cannot update the connected clip_index widget. Set clip_number manually and use Run/Re-roll.',
    });
    return;
  }
  const control = clipNumber(node);
  Object.defineProperty(widget, 'value', {
    configurable: true,
    enumerable: original?.enumerable,
    get: () => control.value - offset,
    set(value) {
      if (app.configuringGraph || !Number.isInteger(value)) return;
      const next = Math.min(9999, Math.max(1, value + offset));
      if (next !== control.value) control.value = next;
    },
  });
  bound.set(target, () => {
    const value = widget.value;
    if (original) Object.defineProperty(widget, 'value', original);
    else Reflect.deleteProperty(widget, 'value');
    widget.value = value;
  });
}

// Chain repaints its readout only on button clicks. Refresh an idle panel
// on a manual edit too, using the same group or unique pair as Chain.
function updatePanel(node) {
  const bound = bindings.get(node);
  if (!bound || bound.size < 2) return;
  const { nodes, groups = [] } = node.graph;
  const unique = [SAVE, LOAD].every((type) => nodes.filter((item) => item.type === type).length === 1);
  for (const chain of nodes) {
    if (chain.type !== CHAIN) continue;
    const panel = chain._h3mc;
    if (!panel?.meta || panel.chaining || panel.awaiting) continue;
    if (!unique) {
      const group = groups.find((group) => {
        group.recomputeInsideNodes();
        return group.nodes.includes(chain) && [SAVE, LOAD].every((type) => group.nodes.some((item) => item.type === type));
      });
      if (!group || ![SAVE, LOAD].every((type) => bound.has(group.nodes.find((item) => item.type === type)))) continue;
    }
    const number = clipNumber(node).value;
    panel.meta.textContent = `Load ${number - 1} / Save ${number}`;
  }
}

function release(node) {
  for (const restore of bindings.get(node)?.values() ?? []) restore();
  bindings.delete(node);
}

function connect(node) {
  release(node);
  const bound = new Map();
  bindings.set(node, bound);
  for (const [slot, type] of [SAVE, LOAD].entries()) {
    for (const target of new Set(node.getOutputNodes(slot))) {
      if (target.type === type) bind(node, target, slot, bound);
    }
  }
  updatePanel(node);
}

app.registerExtension({
  name: 'Arisu.MiniMaxH3.MotionContextClipIndex',
  beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== INDEX) return;
    const prototype = nodeType.prototype;
    const created = prototype.onNodeCreated;
    prototype.onNodeCreated = function () {
      const result = created?.apply(this, arguments);
      const widget = clipNumber(this);
      const callback = widget.callback;
      widget.callback = (...args) => {
        const value = callback?.apply(widget, args);
        updatePanel(this);
        return value;
      };
      return result;
    };
    for (const hook of ['onConnectionsChange', 'onAfterGraphConfigured', 'onRemoved']) {
      const original = prototype[hook];
      prototype[hook] = function () {
        const result = original?.apply(this, arguments);
        if (hook === 'onRemoved') release(this);
        else if (hook === 'onAfterGraphConfigured' || !app.configuringGraph) connect(this);
        return result;
      };
    }
  },
});
