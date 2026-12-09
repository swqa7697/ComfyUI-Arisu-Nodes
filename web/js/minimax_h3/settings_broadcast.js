// One coordinator for native settings and resource ownership, including API exports.
import { api } from '../../../../scripts/api.js';
import { app } from '../../../../scripts/app.js';
import { installSelectionGuards, registerSelectionOwner } from '../common/selection_context.js';
import { allNodes } from '../common/shared.js';

const STUDIO = 'ArisuMiniMaxH3ResourceStudio';
const SETTINGS_KEYS = {
  ArisuMiniMaxH3VideoSettings: ['width', 'height', 'length'],
  ArisuMiniMaxH3VideoSettingsUpscale: ['width', 'height', 'length', 'target_width', 'target_height'],
};
const HYBRID_WIDGETS = {
  ArisuMiniMaxH3PromptWorkbench: [],
  ArisuMiniMaxH3HybridToVideo: ['width', 'height', 'length'],
  ArisuMiniMaxH3HybridToVideoAdvanced: ['width', 'height', 'length', 'target_width', 'target_height'],
};
const RESOURCE_NAMES = ['first_frame', 'last_frame', 'ref_images', 'ref_videos', 'ref_video_audios', 'ref_audios'];
const ADVERTISE = { settings: 'advertise_settings', resources: 'advertise_resources' };
// The hybrid sockets each category fills: the advertiser's output at queue time, or an explicit wire.
const BUNDLE = { settings: 'video_settings', resources: 'resources' };
const states = new WeakMap();
const pending = new Set();
const promptOwnership = new WeakMap();
let refreshing = false;
let epoch = 0;
function rootGraph() {
  return app.rootGraph ?? app.graph;
}
function toast(severity, detail) {
  app.extensionManager?.toast?.add?.({ severity, summary: 'MiniMax H3', detail, life: 8000 });
}
function category(node) {
  return node.type === STUDIO ? 'resources' : node.type in SETTINGS_KEYS ? 'settings' : null;
}
function widget(node, name) {
  return node.widgets?.find((value) => value.name === name);
}
function switchOf(node) {
  return widget(node, ADVERTISE[category(node)]);
}
function on(node) {
  return switchOf(node)?.value === true;
}
function active(node) {
  return node.mode === 0;
}
function source(kind) {
  return (rootGraph()?.nodes ?? rootGraph()?._nodes ?? []).find((node) => category(node) === kind && on(node) && active(node));
}
function group(name) {
  return RESOURCE_NAMES.find((key) => name === key || name.startsWith(`${key}.`));
}
function individual(input) {
  return !!group(input.name);
}
function chain(prototype, name, extra) {
  const original = prototype[name];
  prototype[name] = function () {
    const result = original?.apply(this, arguments);
    if (result === false) return false;
    return extra.apply(this, arguments) === false ? false : result;
  };
}
function transaction(node, action) {
  const graph = node.graph;
  graph?.beforeChange?.();
  try {
    return action();
  } finally {
    if (pending.size) Promise.allSettled([...pending]).then(() => graph?.afterChange?.());
    else graph?.afterChange?.();
  }
}
function exclusive(keep) {
  if (keep.graph !== rootGraph()) return;
  const demoted = (rootGraph()?.nodes ?? []).filter((node) => node !== keep && category(node) === category(keep) && on(node));
  for (const node of demoted) {
    switchOf(node).value = false;
    node.setDirtyCanvas(true, true);
  }
  if (demoted.length) toast('warn', 'Only one source in each category advertises; the latest switch wins.');
}
function inputOf(node, name) {
  return node.inputs?.find((input) => input.name === name);
}
function slotOf(node, name) {
  return node.outputs.findIndex((out) => out.name === name);
}
function advertiserFor(node, kind) {
  return node.graph === rootGraph() ? source(kind) : null;
}
function linkSource(node, input) {
  if (input?.link == null) return null;
  const links = node.graph?.links;
  const link = links?.get?.(input.link) ?? links?.[input.link];
  return link ? String(link.origin_id) : null;
}
function linkOrigin(node, input) {
  const id = linkSource(node, input);
  return id == null ? null : ((node.graph?.nodes ?? node.graph?._nodes ?? []).find((origin) => String(origin.id) === id) ?? null);
}
// The node a consumer takes its settings from: the root-graph advertiser, else the origin of its
// video_settings wire. `undefined` is none; `null` is a wire from a node this graph cannot see.
function settingsSource(node) {
  const advertiser = advertiserFor(node, 'settings');
  if (advertiser || node.type === STUDIO) return advertiser ?? undefined;
  const input = inputOf(node, BUNDLE.settings);
  return input?.link == null ? undefined : inputSource(node, input.name);
}
// The widgets the settings source owns: the keys its bundle carries that the node has; an unseen source owns them all.
function handedKeys(node) {
  const settings = settingsSource(node);
  if (settings === undefined) return [];
  if (node.type === STUDIO) return ['aspect_ratio'];
  const controlled = HYBRID_WIDGETS[node.type] ?? [];
  const carried = settings ? SETTINGS_KEYS[settings.type] : null;
  return carried ? carried.filter((key) => controlled.includes(key)) : controlled;
}
function resourceOwned(node) {
  return !!(node.type in HYBRID_WIDGETS && (advertiserFor(node, 'resources') || inputOf(node, BUNDLE.resources)?.link != null));
}
function schemaSeeds(nodeData) {
  const seeds = [];
  for (const [name, spec] of Object.entries({ ...nodeData.input?.required, ...nodeData.input?.optional })) {
    if (!group(name)) continue;
    const [type, options = {}] = spec;
    if (!name.startsWith('ref_')) {
      seeds.push({ name, type, link: null, ...options });
      continue;
    }
    const template = options.template;
    const source = { ...template?.input?.required, ...template?.input?.optional };
    for (const [key, value] of Object.entries(source)) {
      const slot = `${name}.${template.names?.[0] ?? `${template.prefix ?? key}0`}`;
      seeds.push({ name: slot, type: value[0], link: null, ...value[1] });
    }
  }
  return seeds;
}
function seedSlots(node) {
  const result = [];
  const seen = new Set();
  for (const input of node.inputs ?? []) {
    const key = group(input.name);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    const slot = { ...input, link: null };
    if (key.startsWith('ref_'))
      slot.name = `${key}.${{ ref_images: 'ref_image', ref_videos: 'ref_video', ref_video_audios: 'ref_video_audio', ref_audios: 'ref_audio' }[key]}_0`;
    result.push(slot);
  }
  return result;
}
function scheduleSockets(node, owned) {
  const state = states.get(node);
  if (!state) return;
  if (state.owned === owned) return;
  state.owned = owned;
  state.generation++;
  const generation = state.generation;
  if (!owned) {
    for (const seed of state.seeds) {
      if (!node.inputs?.some((input) => group(input.name) === group(seed.name)))
        node.addInput(seed.name, seed.type, { ...seed, link: null });
    }
    node.setSize([node.size[0], node.computeSize()[1]]);
    node.setDirtyCanvas(true, true);
    return;
  }
  for (let i = (node.inputs?.length ?? 0) - 1; i >= 0; i--)
    if (individual(node.inputs[i]) && node.inputs[i].link != null) node.disconnectInput(i);
  const tick = () =>
    new Promise((resolve) => (typeof requestAnimationFrame === 'function' ? requestAnimationFrame(resolve) : setTimeout(resolve, 0)));
  const graph = node.graph;
  const root = rootGraph();
  graph?.beforeChange?.();
  const task = (async () => {
    await tick();
    await tick();
    if (rootGraph() !== root || node.graph !== graph || states.get(node) !== state || generation !== state.generation || !state.owned)
      return;
    for (let i = node.inputs.length - 1; i >= 0; i--) if (individual(node.inputs[i])) node.removeInput(i);
    node.setSize([node.size[0], node.computeSize()[1]]);
    node.setDirtyCanvas(true, true);
  })();
  state.transition = task;
  pending.add(task);
  task.finally(() => {
    graph?.afterChange?.();
    pending.delete(task);
    if (state.transition === task) state.transition = null;
  });
}
// An advertiser owns the socket: greyed, and unwired. Reports whether a wire was dropped.
function ownSocket(node, name, advertiser) {
  const socket = inputOf(node, name);
  if (!socket) return false;
  socket.disabled = !!advertiser;
  socket.color_on = advertiser ? '#777' : undefined;
  socket.color_off = advertiser ? '#777' : undefined;
  if (!advertiser || socket.link == null) return false;
  node.disconnectInput(node.inputs.indexOf(socket));
  return true;
}
function refreshNode(node) {
  // decide before mutating: a disconnect re-enters refresh, which the guard turns away
  const keys = handedKeys(node);
  const controlled = node.type === STUDIO ? ['aspect_ratio'] : (HYBRID_WIDGETS[node.type] ?? []);
  let dropped = false;
  for (const control of node.widgets ?? []) if (controlled.includes(control.name)) control.disabled = keys.includes(control.name);
  for (let i = 0; i < (node.inputs?.length ?? 0); i++)
    if (keys.includes(node.inputs[i].name) && node.inputs[i].link != null) {
      node.disconnectInput(i);
      dropped = true;
    }
  if (node.type === STUDIO) {
    const settings = advertiserFor(node, 'settings');
    // A linked settings ratio is not the source node's stale local widget.
    node.arisuEffectiveAspect = settings
      ? settings.inputs?.some((input) => input.name === 'aspect_ratio' && input.link != null)
        ? null
        : widget(settings, 'aspect_ratio')?.value
      : undefined;
    node.arisuRefreshAspect?.();
  }
  if (node.type in HYBRID_WIDGETS) {
    dropped = ownSocket(node, BUNDLE.resources, advertiserFor(node, 'resources')) || dropped;
    dropped = ownSocket(node, BUNDLE.settings, advertiserFor(node, 'settings')) || dropped;
    scheduleSockets(node, resourceOwned(node));
  }
  if (dropped) toast('info', 'Links into advertised controls were removed.');
  node.arisuRefreshSources?.();
  node.setDirtyCanvas(true, true);
}
const watchedRoutes = new WeakSet();
const watchedGraphs = new WeakSet();
function watchRoutes(graph = rootGraph(), seen = new Set()) {
  if (!graph || seen.has(graph)) return;
  seen.add(graph);
  if (!watchedGraphs.has(graph)) {
    watchedGraphs.add(graph);
    // Frontend-only KJNodes do not receive the backend nodeCreated hook.
    chain(graph, 'onNodeAdded', () => {
      watchRoutes(graph);
      queueMicrotask(() => refresh());
    });
  }
  for (const node of graph.nodes ?? graph._nodes ?? []) {
    if (node.subgraph) watchRoutes(node.subgraph, seen);
    if (watchedRoutes.has(node) || !['SetNode', 'GetNode', 'Reroute'].includes(node.type)) continue;
    watchedRoutes.add(node);
    // Run after KJNodes finishes updating the other nodes in the named route.
    const changed = () => queueMicrotask(() => refresh());
    for (const name of ['onConnectionsChange', 'onConfigure', 'onAdded', 'onRemoved']) chain(node, name, changed);
    const control = node.widgets?.[0];
    if (control) chain(control, 'callback', changed);
    watchMode(node);
  }
}
function refresh(force) {
  watchRoutes();
  if (refreshing || (app.configuringGraph && force !== true)) return;
  refreshing = true;
  try {
    epoch++;
    for (const node of allNodes()) if (node.type === STUDIO || node.type in HYBRID_WIDGETS) refreshNode(node);
  } finally {
    refreshing = false;
  }
}
function arrive(node) {
  if (!app.configuringGraph && on(node)) exclusive(node);
}
function watchMode(node) {
  const descriptor = Object.getOwnPropertyDescriptor(node, 'mode');
  if (descriptor && !descriptor.configurable) return;
  let value = node.mode;
  Object.defineProperty(node, 'mode', {
    configurable: true,
    enumerable: true,
    get() {
      return descriptor?.get ? descriptor.get.call(this) : value;
    },
    set(next) {
      const previous = this.mode;
      if (descriptor?.set) descriptor.set.call(this, next);
      else value = next;
      if (previous !== next) refresh();
    },
  });
}
async function reconcile() {
  refresh();
  while (pending.size) await Promise.all([...pending]);
}
function ownership() {
  return JSON.stringify(
    allNodes()
      .filter((node) => category(node) || node.type in HYBRID_WIDGETS || ['SetNode', 'GetNode', 'Reroute'].includes(node.type))
      .map((node) => [
        node.id,
        node.mode,
        on(node),
        node.inputs?.map((input) => [input.name, input.link]),
        node.type === STUDIO ? widget(node, 'aspect_ratio')?.value : undefined,
        ['SetNode', 'GetNode'].includes(node.type) ? node.widgets?.[0]?.value : undefined,
        node.type in HYBRID_WIDGETS
          ? ['video_settings', 'resources', 'context_latent', 'vae'].map((name) => {
              const origin = inputSource(node, name);
              return origin ? [origin.graph?.id, origin.id] : null;
            })
          : undefined,
      ]),
  );
}
function checkCycles(output) {
  const visiting = new Set(),
    done = new Set();
  function visit(id) {
    if (visiting.has(id)) throw new Error('Advertising creates a dependency cycle.');
    if (done.has(id) || !output[id]) return;
    visiting.add(id);
    for (const value of Object.values(output[id].inputs ?? {}))
      if (Array.isArray(value) && value.length === 2 && Number.isInteger(value[1])) visit(String(value[0]));
    visiting.delete(id);
    done.add(id);
  }
  for (const id of Object.keys(output)) visit(id);
}
export function executionNodes() {
  const result = [];
  const executionMap = new Map();
  for (const node of rootGraph()?.nodes ?? rootGraph()?._nodes ?? []) {
    if (node.getInnerNodes) {
      for (const dto of node.getInnerNodes(executionMap)) result.push({ node: dto.node ?? dto, id: String(dto.id), dto });
    } else result.push({ node, id: String(node.id), dto: null });
  }
  // Subgraph DTOs resolve root and sibling sources through this same map. The
  // frontend-supplied constructor preserves its native link resolution semantics.
  const DTO = result.find((entry) => typeof entry.dto?.resolveOutput === 'function')?.dto.constructor;
  for (const entry of result) {
    if (!entry.dto && DTO) entry.dto = new DTO(entry.node, [], executionMap);
    if (entry.dto) executionMap.set(entry.id, entry.dto);
  }
  return result;
}
// Point the prompt entry's input at the advertiser's output of the same name.
function bindAdvertised(entry, output, advertiser, name, label) {
  const id = String(advertiser.id);
  if (!output[id]) throw new Error(`The active ${label} source is absent from this prompt.`);
  const slot = slotOf(advertiser, name);
  if (slot < 0) throw new Error(`The ${label} output ${name} is unavailable.`);
  entry.inputs[name] = [id, slot];
}
// An explicit wire must reach a live source in the prompt; the serializer pruning it is an error, not a fallback.
function checkExplicit(node, entry, output, name, label) {
  const explicit = inputOf(node, name);
  if (explicit?.link == null) return false;
  const explicitId = entry.inputs[name]?.[0];
  const immediate = linkOrigin(node, explicit);
  const origin = inputSource(node, name);
  if (
    (immediate && !active(immediate)) ||
    (['SetNode', 'GetNode', 'Reroute'].includes(immediate?.type) && !origin) ||
    (origin?.graph === rootGraph() && String(origin.id) !== String(explicitId)) ||
    !explicitId ||
    !output[explicitId] ||
    !entry.inputs[name]
  )
    throw new Error(`The explicitly connected ${label} source is muted, bypassed, or absent.`);
  return true;
}
// A hybrid's bundle socket in the prompt: the advertiser's output, else its own wire. Reports whether it is fed.
function bindBundle(node, entry, output, name, advertiser, label) {
  if (!advertiser) return checkExplicit(node, entry, output, name, label);
  bindAdvertised(entry, output, advertiser, name, label);
  return true;
}
function inject(output) {
  for (const { node, id: executionId } of executionNodes()) {
    if (!active(node)) continue;
    const entry = output[executionId];
    if (!entry) continue;
    const settings = advertiserFor(node, 'settings');
    if (node.type === STUDIO) {
      // the Studio takes the advertised ratio on its own selector
      if (settings) bindAdvertised(entry, output, settings, 'aspect_ratio', 'settings');
      continue;
    }
    if (!(node.type in HYBRID_WIDGETS)) continue;
    if (bindBundle(node, entry, output, BUNDLE.resources, advertiserFor(node, 'resources'), 'resource'))
      for (const name of Object.keys(entry.inputs)) if (group(name)) delete entry.inputs[name];
    // the individual size and length values stay in the prompt: required inputs the bundle overrides on the backend
    bindBundle(node, entry, output, BUNDLE.settings, settings, 'settings');
  }
  checkCycles(output);
}
// Advertising booleans travel with workflows; keep the shared workflow guards installed.
for (const type of Object.keys(SETTINGS_KEYS)) registerSelectionOwner(type, { fields: [] });
app.registerExtension({
  name: 'Arisu.MiniMaxH3.SettingsBroadcast',
  init: installSelectionGuards,
  setup() {
    const graphToPrompt = app.graphToPrompt;
    if (graphToPrompt)
      app.graphToPrompt = async function (...args) {
        await reconcile();
        const captured = epoch;
        const result = await graphToPrompt.apply(this, args);
        if (captured !== epoch) throw new Error('Resource ownership changed during prompt creation; queue again.');
        inject(result.output);
        promptOwnership.set(result, ownership());
        return result;
      };
    const queuePrompt = api.queuePrompt;
    api.queuePrompt = async function (index, prompt, ...rest) {
      if (prompt?.output) {
        await reconcile();
        if (promptOwnership.has(prompt) && promptOwnership.get(prompt) !== ownership())
          throw new Error('Resource ownership changed; create the prompt again.');
        inject(prompt.output);
      }
      return queuePrompt.call(this, index, prompt, ...rest);
    };
  },
  beforeConfigureGraph(_workflow, _missingNodeTypes, context) {
    watchRoutes(context?.graph);
  },
  beforeRegisterNodeDef(nodeType, nodeData) {
    if (!(nodeData.name in HYBRID_WIDGETS) && !(nodeData.name in SETTINGS_KEYS) && nodeData.name !== STUDIO) return;
    const canonicalSeeds = schemaSeeds(nodeData);
    chain(nodeType.prototype, 'onAdded', function () {
      if (!states.has(this)) {
        states.set(this, { seeds: canonicalSeeds.length ? canonicalSeeds : seedSlots(this), generation: 0, owned: false });
        watchMode(this);
      }
      if (category(this)) {
        const control = switchOf(this);
        if (control && !control.arisuWrapped) {
          control.arisuWrapped = true;
          const original = control.callback;
          control.callback = (...args) =>
            transaction(this, () => {
              const result = original?.apply(control, args);
              if (control.value) exclusive(this);
              refresh();
              return result;
            });
        }
        if (this.type in SETTINGS_KEYS) {
          const aspect = widget(this, 'aspect_ratio');
          if (aspect && !aspect.arisuWrapped) {
            aspect.arisuWrapped = true;
            const callback = aspect.callback;
            aspect.callback = (...args) => {
              const result = callback?.apply(aspect, args);
              refresh();
              return result;
            };
          }
        }
        arrive(this);
      }
      refresh();
    });
    chain(nodeType.prototype, 'onConfigure', function () {
      const state = states.get(this);
      if (state) {
        state.generation++;
        state.owned = false;
        const seeds = seedSlots(this);
        if (!canonicalSeeds.length && seeds.length) state.seeds = seeds;
      }
      if (category(this) && !app.configuringGraph) arrive(this);
      refresh();
    });
    chain(nodeType.prototype, 'onConnectionsChange', refresh);
    chain(nodeType.prototype, 'onConnectInput', function (index) {
      const input = this.inputs?.[index];
      const owned = this.type in HYBRID_WIDGETS && resourceOwned(this);
      if (
        handedKeys(this).includes(input?.name) ||
        (owned && individual(input)) ||
        (input?.name === BUNDLE.resources && advertiserFor(this, 'resources')) ||
        (input?.name === BUNDLE.settings && advertiserFor(this, 'settings'))
      ) {
        toast('warn', 'This input is owned by the active resource or settings source.');
        return false;
      }
      return true;
    });
    chain(nodeType.prototype, 'onRemoved', function () {
      const state = states.get(this);
      if (state) state.generation++;
      states.delete(this);
      setTimeout(refresh, 0);
    });
  },
  async afterConfigureGraph() {
    const root = rootGraph();
    // loadedGraphNode has restored saved sizes, but canvas draws can expand them
    // while the resource sockets are still waiting for their two-frame cleanup.
    const sizes = allNodes(root)
      .filter((node) => node.type in HYBRID_WIDGETS)
      .map((node) => ({ node, graph: node.graph, size: [...node.size] }));
    for (const kind of ['settings', 'resources']) {
      const first = (rootGraph()?.nodes ?? []).find((node) => category(node) === kind && on(node));
      if (first) exclusive(first);
    }
    refresh(true);
    await Promise.all(
      sizes.map(async ({ node, graph, size }) => {
        const state = states.get(node);
        if (!state?.owned || !state.transition) return;
        const generation = state.generation;
        await state.transition;
        if (rootGraph() !== root || node.graph !== graph || states.get(node) !== state || state.generation !== generation || !state.owned)
          return;
        node.setSize(size);
        node.setDirtyCanvas(true, true);
      }),
    );
  },
});

/** Resolve the same execution instance used by the advertising-aware serializer. */
export function executionTarget(node) {
  const matches = executionNodes().filter((entry) => entry.node === node);
  if (matches.length > 1)
    throw new Error('This Workbench is shared by multiple subgraph instances; use a separate Workbench for each context.');
  return matches[0];
}

// Graphs without subgraphs provide no DTO constructor; follow native virtual links.
function resolveLegacyOutput(node, slot, seen = new Set()) {
  if (!node || !active(node)) throw new Error('The connected source is muted, bypassed, or absent.');
  if (seen.has(node)) throw new Error('A virtual input contains a dependency cycle.');
  seen.add(node);
  if (!node.isVirtualNode && node.type !== 'Reroute') return { origin_id: node.id, origin_slot: slot, node };
  const source = node.resolveVirtualOutput?.(slot);
  if (source) return resolveLegacyOutput(source.node, source.slot, seen);
  const input = node.inputs?.[node.type === 'Reroute' ? 0 : slot];
  const link =
    node.getInputLink?.(slot) ??
    (node.type === 'Reroute' ? (node.graph?.links?.get?.(input?.link) ?? node.graph?.links?.[input?.link]) : null);
  if (link) {
    const origin =
      link.resolve?.(node.graph)?.outputNode ??
      (node.graph?.nodes ?? node.graph?._nodes ?? []).find((item) => String(item.id) === String(link.origin_id));
    return resolveLegacyOutput(origin, link.origin_slot, seen);
  }
  if (node.type === 'PrimitiveNode' && node.widgets?.length === 1) return { widgetInfo: { value: node.widgets[0].value } };
  throw new Error('A virtual input could not be resolved.');
}

// Compare the controls on the render branch fed by this Workbench. Read scalar
// values from the graph snapshot without adding the renderer to the preparation job.
function inspectWorkbenchRenderBranch(entries, output, workbench) {
  const controls = output[workbench]?.inputs;
  if (!controls) return undefined;
  function setting(id, name, seen = new Set()) {
    if (seen.has(id)) return undefined;
    seen.add(id);
    const input = output[id].inputs[name];
    if (!Array.isArray(input)) return input ?? widget(entries.find((entry) => entry.id === id)?.node ?? {}, name)?.value;
    const [source, slot] = input;
    if (slot === 0 && ['PrimitiveBoolean', 'PrimitiveString'].includes(output[source]?.class_type)) return setting(source, 'value', seen);
    return undefined;
  }
  const hybrids = new Set();
  const pictureModes = new Set();
  for (const [id, { class_type: type, inputs }] of Object.entries(output)) {
    if (!['ArisuMiniMaxH3HybridToVideo', 'ArisuMiniMaxH3HybridToVideoAdvanced'].includes(type)) continue;
    if (!Array.isArray(inputs.prompt) || inputs.prompt[0] !== workbench || inputs.prompt[1] !== 0) continue;
    hybrids.add(id);
    // The standard settings nodes carry dimensions and timing only. Other bundle
    // producers can override the Hybrid widget at execution time.
    const settings = inputs.video_settings;
    const usesWidget = settings == null || (settings[1] === 0 && Object.hasOwn(SETTINGS_KEYS, output[settings[0]]?.class_type));
    pictureModes.add(usesWidget ? setting(id, 'frame_picture_tags') : undefined);
  }
  const [mode] = pictureModes;
  const framePictureTags = pictureModes.size === 1 && ['none', 'before_refs', 'after_refs'].includes(mode) ? mode : undefined;
  if (!controls.context_latent || !controls.vae) return framePictureTags;
  for (const [id, item] of Object.entries(output)) {
    if (item.class_type !== 'MiniMaxH3MotionContext') continue;
    const conditioning = item.inputs.conditioning;
    if (!Array.isArray(conditioning)) continue;
    if (conditioning[1] !== 0 || !hybrids.has(conditioning[0])) continue;
    const previous = item.inputs.context_latent;
    if (!Array.isArray(previous) || previous[0] !== controls.context_latent[0] || previous[1] !== controls.context_latent[1])
      throw new Error('Connect Prompt Workbench and Motion Context to the same Load Latent.');
    if (setting(id, 'hold') !== 'masked' || setting(id, 'geiru_drop') !== true)
      throw new Error('Select masked hold and enable Geiru drop on Motion Context for Prompt Workbench.');
    if (String(setting(id, 'context_length')) !== String(controls.context_length))
      throw new Error('Set Video Frames in Prompt Workbench to the same context length as Motion Context.');
  }
  return framePictureTags;
}

/** Capture the preparation graph without awaiting widget serializers or rereading live ownership. */
export function captureWorkbenchPrompt(node) {
  const entries = executionNodes();
  const targets = entries.filter((entry) => entry.node === node);
  if (targets.length !== 1) throw new Error('Use a separate Workbench for each execution context.');
  const output = {};
  for (const { node: source, id, dto } of entries) {
    if (!active(source) || source.isVirtualNode) continue;
    const inputs = {};
    for (const [index, input] of (source.inputs ?? []).entries()) {
      if (
        source === node &&
        node.widgets?.find((item) => item.name === 'motion_enabled')?.value === false &&
        ['context_latent', 'vae'].includes(input.name)
      )
        continue;
      if (input.link == null) continue;
      const links = source.graph?.links;
      const link = links?.get?.(input.link) ?? links?.[input.link];
      const resolved = dto?.resolveInput
        ? dto.resolveInput(index)
        : resolveLegacyOutput(
            (source.graph?.nodes ?? source.graph?._nodes ?? []).find((item) => String(item.id) === String(link?.origin_id)),
            link?.origin_slot,
          );
      if (!resolved) continue;
      if (resolved.widgetInfo) inputs[input.name] = structuredClone(resolved.widgetInfo.value);
      else inputs[input.name] = [String(resolved.origin_id), Number(resolved.origin_slot)];
    }
    output[id] = { class_type: source.comfyClass ?? source.type, inputs };
  }
  inject(output);
  const captured = {};
  function visit(id) {
    if (captured[id] || !output[id]) return;
    const entry = output[id];
    captured[id] = entry;
    const source = entries.find((item) => item.id === id).node;
    for (const control of source.widgets ?? []) {
      if (!control.name || control.options?.serialize === false || control.serialize === false || control.name in entry.inputs) continue;
      const stored = control.value;
      if (stored === undefined || typeof stored === 'function') continue;
      entry.inputs[control.name] = Array.isArray(stored) ? { __value__: structuredClone(stored) } : structuredClone(stored);
    }
    for (const value of Object.values(entry.inputs)) {
      if (Array.isArray(value) && value.length === 2 && Number.isInteger(value[1])) visit(value[0]);
    }
  }
  visit(targets[0].id);
  const framePictureTags = inspectWorkbenchRenderBranch(entries, output, targets[0].id);
  return { output: captured, nodeId: targets[0].id, framePictureTags };
}

/** Follow explicit bundle ports across reroutes and subgraph boundaries for UI metadata. */
export function inputSource(node, name) {
  const input = inputOf(node, name);
  if (input?.link == null) return null;
  const parents = [];
  let graph = rootGraph();
  try {
    for (const id of executionTarget(node)?.dto?.subgraphNodePath ?? []) {
      const parent = (graph?.nodes ?? graph?._nodes ?? []).find((item) => String(item.id) === String(id));
      if (!parent?.subgraph) return null;
      parents.push(parent);
      graph = parent.subgraph;
    }
  } catch {
    return null;
  }
  const seen = new Set();
  function output(origin, slot, scopes) {
    if (!origin || !active(origin) || seen.has(origin)) return null;
    seen.add(origin);
    if (origin.resolveSubgraphOutputLink && origin.subgraph) {
      const resolved = origin.resolveSubgraphOutputLink(slot);
      return resolved ? output(resolved.outputNode, resolved.link.origin_slot, [...scopes, origin]) : null;
    }
    if (origin.type === 'Reroute') return follow(origin, origin.inputs?.[0], scopes);
    if (origin.isVirtualNode) {
      const resolved = resolveLegacyOutput(origin, slot);
      return resolved.node ? output(resolved.node, resolved.origin_slot, scopes) : null;
    }
    return origin;
  }
  function follow(consumer, socket, scopes) {
    if (socket?.link == null) return null;
    const links = consumer.graph?.links;
    const link = links?.get?.(socket.link) ?? links?.[socket.link];
    if (!link) return null;
    if (link.originIsIoNode && scopes.length) {
      const parent = scopes.at(-1);
      return follow(parent, parent.inputs?.[link.origin_slot], scopes.slice(0, -1));
    }
    return output(linkOrigin(consumer, socket), link.origin_slot, scopes);
  }
  try {
    return follow(node, input, parents);
  } catch {
    // The serializer reports broken links; a stale source never receives notes.
    return null;
  }
}

/** Effective sources for descriptive UI; server validation remains authoritative. */
export function effectiveBundles(node) {
  return {
    settings: advertiserFor(node, 'settings') ?? inputSource(node, 'video_settings'),
    resources: advertiserFor(node, 'resources') ?? inputSource(node, 'resources'),
    motion: inputSource(node, 'context_latent'),
    vae: inputSource(node, 'vae'),
  };
}
