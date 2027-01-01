// Each successful take has its own output directory. The next segment consumes that exact latent.
import { api } from '../../../../scripts/api.js';
import { app } from '../../../../scripts/app.js';
import { joinPath, resolveString } from '../common/prompt_paths.js';
import { resourceId } from '../common/shared.js';
import { readDocument, TAIL_TRIM_FRAMES, timing } from './director_document.js';
import { executionNodes, executionTarget } from './settings_broadcast.js';

const DIRECTOR = 'ArisuMiniMaxH3DirectorWorkbench';
const ARISU_SAVER = 'ArisuSaveVideoSegment';
const SAVERS = ['SaveVideo', ARISU_SAVER];
const DEFAULT_TAKE_ROOT = 'arisu_director';
const active = new WeakMap();
// Per node: take id -> the first artifact found missing ('video' or 'latent').
const missingTakes = new WeakMap();
const saverChoices = new WeakMap();
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const delay = () => new Promise((resolve) => setTimeout(resolve, 1200));

function ledger(node) {
  node.properties ??= {};
  node.properties.directorRenders ??= { takes: [], pending: null };
  return node.properties.directorRenders;
}
function changed(node) {
  node.graph?.change?.();
  node.setDirtyCanvas?.(true, true);
}
export function renderTake(node, segmentId, uid) {
  return node.properties?.directorRenders?.takes?.find(
    (take) => take.segment === segmentId && (!uid || !take.identity || take.identity.uid === uid),
  );
}

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object')
    return Object.fromEntries(
      Object.keys(value)
        .sort()
        .map((key) => [key, canonical(value[key])]),
    );
  return value;
}

function revision(doc, segment) {
  const { aspect_ratio, megapixels, frame_picture_tags } = doc.film;
  const frames = timing(doc.film, segment.seconds);
  if (frames == null || segment.seconds < doc.film.min_seconds || segment.seconds > doc.film.max_seconds) return null;
  const sources = new Map(doc.assets.map((asset) => [asset.id, asset]));
  const bindings = segment.bindings.map((binding) => {
    const source = sources.get(binding.asset_id);
    if (!source) return [binding.asset_id, null];
    const { id, kind, root, path, revision, muted, crop, crop_basis_ratio, clip, include_audio } = { ...source, ...binding };
    return [binding.role, id, kind, root, path, revision, muted, crop, crop_basis_ratio, clip, include_audio];
  });
  const fields = [
    segment.prompt,
    frames,
    segment.transition,
    segment.overlap_frames,
    bindings,
    aspect_ratio,
    megapixels,
    frame_picture_tags,
    TAIL_TRIM_FRAMES,
  ];
  // Earlier receipts identify the Geiru cut, but could come from a pinned continuation.
  // A hard cut loads no predecessor, so the hold mode has no effect on its take.
  if (segment.transition === 'continuation') fields.push('masked');
  return JSON.stringify(canonical(fields));
}

function currentTake(node, doc, index) {
  if (index < 0 || index >= doc.segments.length) return null;
  let take = null;
  let first = index;
  while (first > 0 && doc.segments[first].transition === 'continuation') first--;
  for (let i = first; i <= index; i++) {
    const segment = doc.segments[i];
    const candidate = renderTake(node, segment.id, segment.uid);
    if (!candidate || candidate.revision !== revision(doc, segment) || candidate.predecessor !== (take?.id ?? null)) return null;
    take = candidate;
  }
  return take;
}

export function renderStatus(node, segmentId, doc) {
  if (node.properties?.directorRenders?.pending?.segment === segmentId) return 'Awaiting render result';
  const take = renderTake(node, segmentId, doc?.segments.find((segment) => segment.id === segmentId)?.uid);
  if (!take) return 'Pending';
  const missing = missingTakes.get(node)?.get(take.id);
  if (missing === 'video') return 'Output unavailable';
  if (
    doc &&
    !currentTake(
      node,
      doc,
      doc.segments.findIndex((segment) => segment.id === segmentId),
    )
  )
    return 'Needs rerender';
  // The footage still plays and assembles; only the next continuation needs this latent.
  return missing === 'latent' ? 'Latent removed' : 'Rendered';
}

/** Savers wired to Create Video when Director needs a choice; empty when the saver is unambiguous. */
export function saverCandidates(node) {
  return saverChoices.get(node) ?? [];
}

async function request(path, init) {
  const response = await api.fetchApi(path, init);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const director = Object.values(body.node_errors ?? {}).find((entry) => entry.class_type === DIRECTOR);
    const validation = director?.errors?.find((reason) => reason.type === 'custom_validation_failed');
    const message = validation?.details ?? (typeof body.error === 'string' ? body.error : body.error?.message);
    const error = new Error(message || `ComfyUI request failed (HTTP ${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

async function registerRgthreePrompt(job, graph) {
  if (!globalThis.rgthree) return;
  try {
    // The progress bar retains the prompt while Director reuses its graph for later segments.
    const prompt = { output: structuredClone(graph) };
    const { SERVICE } = await import('../../../../rgthree/common/prompt_service.js');
    SERVICE.getOrMakePrompt(job).setPrompt(prompt);
    SERVICE.dispatchProgressUpdate();
  } catch (error) {
    console.warn('Cannot register the Director render with rgthree.', error);
  }
}

// app.queuePrompt rebuilds the live graph. Director submits a snapshot with its own ID for
// lost-response recovery, then registers the job with the same execution store as the Run button.
async function submitRender(id, { output, workflow }, targets, workflowOwner) {
  const startTime = performance.now();
  // The extension manager is the workspace Pinia store. ComfyUI exposes no submission API for a prepared graph and ID.
  const execution = app.extensionManager?._p?._s?.get('execution');
  let registered;
  function accepted(job) {
    if (registered === job) return;
    registered = job;
    if (workflowOwner && execution?.storeJob) {
      try {
        execution.storeJob({
          id: job,
          nodes: Object.keys(output),
          promptOutput: output,
          workflow: workflowOwner,
          mode: workflowOwner.activeMode ?? workflowOwner.initialMode ?? 'graph',
          startTime,
          submissionAcceptedAt: performance.now(),
        });
      } catch (error) {
        console.warn('Cannot register the Director render with ComfyUI.', error);
      }
    }
    void registerRgthreePrompt(job, output);
  }
  // A cached node can finish before the POST response arrives.
  const started = ({ detail }) => {
    if (detail.prompt_id === id) accepted(id);
  };
  api.addEventListener('execution_start', started);
  try {
    const response = await request('/prompt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        prompt: output,
        prompt_id: id,
        client_id: api.clientId,
        extra_data: { extra_pnginfo: { workflow } },
        partial_execution_targets: targets,
      }),
    });
    const job = uuid.test(response.prompt_id ?? '') ? response.prompt_id : id;
    accepted(job);
    return job;
  } finally {
    api.removeEventListener('execution_start', started);
  }
}

/**
 * Where a receipt's files live: `arisu_director/<take>` or `<project>/director/<take>`.
 *
 * The directory comes from the saved outputs, never from a predicted prefix, so an
 * expanded placeholder or a later video counter still resolves. Returns null for a
 * receipt whose files do not belong to its take.
 */
export function takeLocation(take) {
  const video = take?.video;
  if (
    !uuid.test(take?.id ?? '') ||
    video?.type !== 'output' ||
    !/^(?:clip\.mp4|clip_\d{5,}_\.(?:mp4|mov|webm|mkv))$/.test(video.filename ?? '')
  )
    return null;
  const dir = String(video.subfolder ?? '');
  const suffix = `/director/${take.id}`;
  let project;
  if (dir === `${DEFAULT_TAKE_ROOT}/${take.id}`) project = '';
  else if (dir.endsWith(suffix) && dir.length > suffix.length) project = dir.slice(0, -suffix.length);
  else return null;
  if (take.latent) {
    const { subfolder, filename, type } = take.latent;
    if (type !== 'output' || subfolder !== dir || filename !== 'clip_00001.safetensors') return null;
  }
  return { project, dir };
}

async function inspect(take, location = takeLocation(take)) {
  if (!location) throw Object.assign(new Error('Saved outputs do not belong to this take.'), { terminal: true });
  const query = new URLSearchParams({ take: take.id, video: take.video.filename });
  if (location.project) query.set('project', location.project);
  return request(`/arisu/resources/director-take?${query}`);
}

/** The video alone makes a take usable for assembly; a continuation also needs its latent. */
async function availability(take) {
  const result = await inspect(take);
  const video = Boolean(result.video);
  return { video, latent: video && Boolean(take.latent && result.latent) };
}

async function available(take) {
  return (await availability(take)).latent;
}

/** Probe saved receipts when a trusted workflow reopens; never infer completion from a filename. */
export async function refreshRenderTakes(node, doc, onChange = () => {}) {
  const missing = new Map();
  missingTakes.set(node, missing);
  for (const segment of doc.segments) {
    const take = renderTake(node, segment.id, segment.uid);
    if (take) {
      const found = await availability(take);
      if (!found.latent) missing.set(take.id, found.video ? 'latent' : 'video');
    }
    if (missingTakes.get(node) !== missing) return;
  }
  onChange();
}

async function verifiedPredecessor(node, doc, segmentId) {
  const index = doc.segments.findIndex((segment) => segment.id === segmentId);
  if (index <= 0 || doc.segments[index].transition !== 'continuation') throw new Error('Select a continuation with a predecessor.');
  const previous = currentTake(node, doc, index - 1);
  if (!previous || !(await available(previous)))
    throw new Error(
      `Render predecessor “${doc.segments[index - 1].id}” before “${segmentId}”. Its current take or saved latent is unavailable.`,
    );
  return `${previous.latent.subfolder}/${previous.latent.filename}`;
}

/** A revision uses stills from the preceding delivered video, including after its latent has been removed. */
export async function revisionFootage(node, doc, index) {
  if (index <= 0 || doc.segments[index]?.transition !== 'continuation') return null;
  const previous = currentTake(node, doc, index - 1);
  const location = takeLocation(previous);
  if (!location) return null;
  const receipt = {
    project: location.project,
    take: previous.id,
    video: previous.video.filename,
    segment: previous.segment,
  };
  try {
    return (await inspect(previous, location)).video ? receipt : null;
  } catch {
    // Revision can still use the film plan when the saved video is unavailable.
    return null;
  }
}

// Suppress all old footage downstream of a changed segment until a cut resets the chain.
export async function revisionPredecessors(node, doc, targets, prior = []) {
  const changed = new Set(prior.map((s) => s.id));
  const pending = [];
  let stale = false;
  for (const [index, segment] of doc.segments.entries()) {
    if (segment.transition === 'cut') stale = false;
    if (targets.includes(segment.id)) {
      if (!stale && segment.transition === 'continuation')
        pending.push(revisionFootage(node, doc, index).then((receipt) => receipt && [segment.id, receipt]));
      stale = true;
    }
    if (changed.has(segment.id)) stale = true;
  }
  return Object.fromEntries((await Promise.all(pending)).filter(Boolean));
}

function linked(input, source, slot) {
  return Array.isArray(input) && String(input[0]) === source && input[1] === slot;
}

function chain(graph, director, node) {
  const unique = (type) => {
    const matches = Object.entries(graph).filter(([, item]) => item.class_type === type);
    if (matches.length !== 1) throw new Error(`Use the Director workflow with one ${type}.`);
    return matches[0][0];
  };
  const hybrid = unique('ArisuMiniMaxH3HybridToVideo');
  const motion = unique('MiniMaxH3MotionContext');
  const loader = unique('MiniMaxH3MotionContextLoadLatent');
  const saveLatent = unique('MiniMaxH3MotionContextSaveLatent');
  const trim = unique('MiniMaxH3MotionContextTrim');
  function wire(target, input, source, slot) {
    if (!linked(graph[target]?.inputs?.[input], source, slot))
      throw new Error(`Restore the Director workflow connection to ${graph[target]?.class_type}.${input}.`);
  }
  function setting(value, primitive) {
    const control = Array.isArray(value) && value[1] === 0 ? graph[value[0]] : null;
    return control?.class_type === primitive ? control.inputs.value : value;
  }
  for (const [slot, name] of ['prompt', 'video_settings', 'resources'].entries()) wire(hybrid, name, director, slot);
  wire(motion, 'context_latent', loader, 0);
  wire(motion, 'conditioning', hybrid, 0);
  wire(motion, 'latent', hybrid, 1);
  if (setting(graph[motion].inputs.hold, 'PrimitiveString') !== 'masked') throw new Error('Select masked hold on Motion Context.');
  if (graph[motion].inputs.context_frames != null) throw new Error('Disconnect context_frames so a hard cut starts with an empty history.');
  wire(trim, 'trim_frames', motion, 1);
  if (setting(graph[motion].inputs.geiru_drop, 'PrimitiveBoolean') !== true)
    throw new Error('Enable geiru_drop on Motion Context to match Director’s 17-frame tail trim.');
  wire(trim, 'geiru_drop', motion, 3);
  wire(saveLatent, 'pin_frames', motion, 1);
  wire(saveLatent, 'geiru_drop', motion, 3);
  const video = unique('CreateVideo');
  if (setting(graph[trim].inputs.fps ?? 24, 'PrimitiveFloat') !== 24 || setting(graph[video].inputs.fps, 'PrimitiveFloat') !== 24)
    throw new Error('Set Motion Context Trim and Create Video to 24 fps for synchronized picture and sound.');
  const savers = Object.keys(graph).filter((id) => {
    const link = graph[id].inputs?.video;
    return SAVERS.includes(graph[id].class_type) && Array.isArray(link) && String(link[0]) === video && link[1] === 0;
  });
  saverChoices.set(node, savers.length > 1 ? savers.map((id) => ({ id, type: graph[id].class_type })) : []);
  if (!savers.length) throw new Error('Connect Create Video to Save Video or Save Video Segment.');
  const saveVideo = savers.length > 1 ? String(node.properties?.directorSaver ?? '') : savers[0];
  if (!savers.includes(saveVideo)) throw new Error('Several video savers follow Create Video. Choose the saver for Director renders.');
  wire(video, 'images', trim, 0);
  wire(video, 'audio', trim, 1);
  const samples = graph[saveLatent].inputs.latent;
  if (!Array.isArray(samples)) throw new Error('Connect the sampled latent to Motion Context Save Latent.');
  // Save and decode the same final latent, including any join correction that the switch selected.
  for (const [type, name] of [
    ['VAEDecode', 'images'],
    ['VAEDecodeAudio', 'audio'],
  ]) {
    const decode = unique(type);
    wire(trim, name, decode, 0);
    wire(decode, 'samples', String(samples[0]), samples[1]);
  }
  function checkSampler(id, { class_type: type, inputs }) {
    if (!('latent_image' in inputs)) throw new Error(`Cannot trace the Director render latent through ${type} (#${id}).`);
    const source = 'guider' in inputs && Array.isArray(inputs.guider) ? String(inputs.guider[0]) : id;
    const conditioning = graph[source]?.inputs ?? {};
    if (!('conditioning' in conditioning || 'positive' in conditioning))
      throw new Error(`Connect Motion Context conditioning to the Director sampler or its guider (#${source}).`);
    wire(source, 'conditioning' in conditioning ? 'conditioning' : 'positive', motion, 0);
    if (!linked(inputs.latent_image, motion, 2))
      throw new Error('Connect Motion Context’s latent output to the sampler to carry its held picture and sound.');
  }
  const checked = new Map();
  function checkSamplePath(link) {
    const id = Array.isArray(link) ? String(link[0]) : '';
    const item = graph[id];
    if (!item) throw new Error('Connect the sampled latent through every selected Director render branch.');
    const { class_type: type, inputs } = item;
    if (type !== 'ComfySwitchNode' && type !== 'MiniMaxH3JoinMatch') return checkSampler(id, item);
    if (link[1] !== 0) throw new Error(`Use the latent output of ${type} (#${id}).`);
    if (checked.get(id) === false) throw new Error('The Director render latent contains a connection cycle.');
    if (checked.has(id)) return;
    checked.set(id, false);
    if (type === 'MiniMaxH3JoinMatch') {
      if (inputs.context_latent != null && setting(inputs.strength, 'PrimitiveFloat') !== 0)
        throw new Error('Bypass H3 Join Match for masked hold. Its correction uses the discarded predecessor tail.');
      checkSamplePath(inputs.samples);
    } else {
      const selected = setting(inputs.switch, 'PrimitiveBoolean');
      if (typeof selected === 'boolean') checkSamplePath(selected ? inputs.on_true : inputs.on_false);
      else {
        // A switch decided during execution can select either render branch.
        checkSamplePath(inputs.on_false);
        checkSamplePath(inputs.on_true);
      }
    }
    checked.set(id, true);
  }
  checkSamplePath(samples);
  return { motion, loader, saveLatent, saveVideo, saver: graph[saveVideo].class_type };
}

/** The project of an Arisu saver, read before the run; the stock saver and a blank project use the default take directory. */
function projectOf(graph, ids) {
  if (ids.saver !== ARISU_SAVER) return '';
  const project = resolveString(graph, graph[ids.saveVideo].inputs.project_prefix);
  if (project.unresolved)
    throw new Error('Director cannot read the project of Save Video Segment before the run. Type it there or connect Path Builder.');
  return project.value;
}

function configureMotion(graph, ids, segment, previous, base = DEFAULT_TAKE_ROOT) {
  Object.assign(graph[ids.loader].inputs, {
    latent_path: previous ?? base,
    clip_index: previous ? 1 : 0,
    folder: 'output',
    stock_format: false,
  });
  graph[ids.motion].inputs.context_length = String(segment.overlap_frames || 22);
}

/** Ordinary Run uses the same verified join as the Director buttons in the dedicated template. */
export function installDirectorQueue(views) {
  const queue = api.queuePrompt;
  api.queuePrompt = async function (index, prompt, ...rest) {
    for (const node of views) {
      if (!node.properties?.arisuDirectorTemplate || !prompt?.output) continue;
      const id = executionTarget(node)?.id;
      const input = prompt.output[id];
      if (input?.class_type !== DIRECTOR) continue;
      // A Director copied out of the template still provides its outputs independently.
      const entries = Object.values(prompt.output);
      if (
        !entries.some((item) => item.class_type === 'MiniMaxH3MotionContext') ||
        !entries.some((item) => item.class_type === 'ArisuMiniMaxH3HybridToVideo' && String(item.inputs.video_settings?.[0]) === String(id))
      )
        continue;
      const doc = readDocument(input.inputs.film_json);
      const segment = doc.segments.find((item) => item.id === doc.selected);
      if (!segment) continue;
      const ids = chain(prompt.output, String(id), node);
      const previous = segment.transition === 'continuation' ? await verifiedPredecessor(node, doc, segment.id) : null;
      configureMotion(prompt.output, ids, segment, previous);
    }
    return queue.call(this, index, prompt, ...rest);
  };
}

async function history(id) {
  return (await request(`/history/${id}`))[id];
}

async function finish(pending, owner) {
  const job = pending.job ?? pending.id;
  if (!uuid.test(job) || !uuid.test(pending.id)) throw new Error('Invalid pending render ID.');
  for (;;) {
    if (owner.detached) return null;
    let entry = await history(job);
    if (!entry) {
      const queue = await request('/queue');
      if ([...queue.queue_running, ...queue.queue_pending].some((item) => item[1] === job)) {
        await delay();
        continue;
      }
      // It may have moved from the running queue to history during these requests.
      entry = await history(job);
    }
    if (entry?.status?.status_str !== 'success' || !entry.status?.completed) {
      const failure = entry?.status?.messages?.find(([event, detail]) => event === 'execution_error' && detail.node_type === DIRECTOR);
      const reason = failure?.[1].exception_message?.split('\n')[0];
      const message =
        reason || (entry ? 'ComfyUI reported a failed or interrupted render.' : 'The render is absent from the queue and history.');
      throw Object.assign(new Error(`${message} Retry segment “${pending.segment}”.`), { terminal: true });
    }
    const video = entry.outputs?.[pending.saveVideo]?.images?.[0];
    const latent = entry.outputs?.[pending.saveLatent]?.latents?.[0];
    if (video?.type !== 'output' || latent?.type !== 'output')
      throw Object.assign(new Error('The render finished without both saved outputs.'), { terminal: true });
    const take = { ...pending, video, latent };
    const files = await inspect(take);
    if (!files.latent || !files.video)
      throw Object.assign(new Error('The completed take is missing files. Retry this segment.'), { terminal: true });
    return take;
  }
}

export function stopRender(node, detach = false) {
  const owner = active.get(node);
  if (owner) {
    owner.stopped = true;
    owner.detached = detach;
  }
}

function workflowNode(workflow, executionId) {
  let nodes = workflow?.nodes;
  let found;
  for (const id of String(executionId).split(':')) {
    found = nodes?.find((node) => String(node.id) === id);
    nodes = workflow?.definitions?.subgraphs?.find((graph) => graph.id === found?.type)?.nodes;
  }
  return found;
}

function setWorkflowWidget(node, name, index, value) {
  const values = node?.widgets_values;
  if (Array.isArray(values)) values[index] = value;
  else if (values) values[name] = value;
  if (node?.widgets_values_named) node.widgets_values_named[name] = value;
}

// Director posts its own prompt ID for lost-response recovery. Run rgthree's seed queue handler
// on the captured controls so each submitted take gets its seed and the live Last Seed button.
function captureSeedHandlers({ output, workflow }) {
  const handlers = [];
  const shared = new Map();
  for (const { id, node } of executionNodes()) {
    const entry = output[id];
    if (entry?.class_type !== 'Seed (rgthree)' || typeof entry.inputs.seed !== 'number' || typeof node.handleApiHijacking !== 'function')
      continue;
    const metadata = workflowNode(workflow, id);
    const index = node.widgets.indexOf(node.seedWidget);
    if (!metadata?.widgets_values || index < 0) continue;
    // Instances of a subgraph can share one serialized seed widget. Draw once for that control.
    const first = shared.get(metadata);
    if (first?.mode === entry.inputs.seed) {
      handlers.push(() => {
        entry.inputs.seed = first.inputs.seed;
      });
      continue;
    }
    shared.set(metadata, { mode: entry.inputs.seed, inputs: entry.inputs });
    const seedWidget = { name: node.seedWidget.name, value: entry.inputs.seed, options: { ...node.seedWidget.options } };
    const captured = {
      __proto__: node,
      id,
      mode: node.mode,
      properties: { ...node.properties },
      widgets: node.widgets.map((widget, i) => (i === index ? seedWidget : widget)),
      seedWidget,
      lastSeed: node.lastSeed,
    };
    handlers.push(() => {
      captured.handleApiHijacking({ detail: { workflow, output } });
      setWorkflowWidget(metadata, 'seed', index, entry.inputs.seed);
      node.lastSeed = captured.lastSeed;
    });
  }
  return handlers;
}

export async function renderSegments(node, document, remaining, onProgress = () => {}) {
  if (active.has(node)) throw new Error('A render sequence is already running.');
  const owner = { stopped: false, detached: false };
  const workflowOwner = app.extensionManager?.workflow?.activeWorkflow;
  active.set(node, owner);
  const doc = structuredClone(document);
  const records = ledger(node);
  const start = doc.segments.findIndex((segment) => segment.id === doc.selected);
  const recover = async () => {
    let take;
    try {
      take = await finish(records.pending, owner);
    } catch (error) {
      if (error.terminal) {
        records.pending = null;
        changed(node);
      }
      throw error;
    }
    if (take && !owner.detached) {
      records.takes = records.takes.filter((prior) => prior.segment !== take.segment).concat(take);
      records.pending = null;
      changed(node);
      onProgress(`Rendered ${take.segment}`);
    }
    return take;
  };
  try {
    if (start < 0) throw new Error('Select an applied segment first.');
    let recovered = null;
    if (records.pending) {
      onProgress(`Checking pending render for ${records.pending.segment}`);
      recovered = await recover();
    }
    if (owner.stopped) return;
    const director = executionTarget(node)?.id;
    // Object-valued widgets can be reactive proxies. Snapshot both representations together.
    const serialized = await app.graphToPrompt();
    const prompt = JSON.parse(JSON.stringify({ output: serialized.output, workflow: serialized.workflow }));
    const { output: graph, workflow } = prompt;
    if (graph[director]?.class_type !== DIRECTOR) throw new Error('The selected Director node is absent from this workflow.');
    const directorMetadata = workflowNode(workflow, director);
    const seedHandlers = captureSeedHandlers(prompt);
    const ids = chain(graph, String(director), node);
    const projectPrefix = projectOf(graph, ids);
    for (const [index, segment] of doc.segments.entries()) {
      if (index < start || (!remaining && index !== start)) continue;
      if (owner.stopped) break;
      const previous = segment.transition === 'continuation' ? await verifiedPredecessor(node, doc, segment.id) : null;
      const prior = currentTake(node, doc, index);
      if (prior && (remaining || prior.id === recovered?.id) && (await available(prior))) continue;
      let project = '';
      if (projectPrefix.trim()) {
        // Both writers need one directory even when a project contains dimensions or a clock placeholder.
        const query = new URLSearchParams({ project: projectPrefix, aspect_ratio: doc.film.aspect_ratio, megapixels: doc.film.megapixels });
        ({ project } = await request(`/arisu/resources/director-project?${query}`));
      }
      const id = resourceId();
      const prefix = joinPath([project ? `${project}/director` : DEFAULT_TAKE_ROOT, id, 'clip']);
      const predecessor = previous ? currentTake(node, doc, index - 1).id : null;
      const snapshotRevision = revision(doc, segment);
      if (snapshotRevision === null) throw new Error(`Segment ${segment.id} needs a generation length within the film limits.`);
      graph[director].inputs.film_json = JSON.stringify({ ...doc, selected: segment.id });
      configureMotion(graph, ids, segment, previous, project ? `${project}/director` : DEFAULT_TAKE_ROOT);
      const identity = {
        uid: segment.uid ?? renderTake(node, segment.id, segment.uid)?.identity?.uid ?? resourceId(),
        order: index + 1,
        ...(doc.uid ? { film: doc.uid, sequence: doc.segments.map((item) => item.uid) } : {}),
        title: Array.from((segment.intent || segment.prompt || '').trim())
          .slice(0, 320)
          .join(''),
      };
      if (ids.saver === ARISU_SAVER) {
        graph[ids.saveVideo].inputs.project_prefix = project;
        graph[ids.saveVideo].inputs.take_context = JSON.stringify({
          take: id,
          segment: segment.id,
          identity,
          predecessor,
          transition: segment.transition === 'continuation' ? 'continuation' : 'cut',
        });
      } else {
        graph[ids.saveVideo].inputs.filename_prefix = prefix;
      }
      Object.assign(graph[ids.saveLatent].inputs, { filename_prefix: prefix, clip_index: 1 });
      if (owner.stopped) break;
      setWorkflowWidget(directorMetadata, 'film_json', 0, graph[director].inputs.film_json);
      for (const prepareSeed of seedHandlers) prepareSeed();
      records.pending = {
        id,
        segment: segment.id,
        revision: snapshotRevision,
        predecessor,
        saveVideo: ids.saveVideo,
        identity,
        saveLatent: ids.saveLatent,
        saver: ids.saver,
        project,
      };
      changed(node);
      onProgress(`Rendering ${segment.id}`);
      try {
        const job = await submitRender(id, prompt, [ids.saveVideo, ids.saveLatent], workflowOwner);
        if (job !== id) {
          // Older servers mint their own prompt IDs. The artifact directory still belongs to our take.
          records.pending.job = job;
          changed(node);
        }
      } catch (error) {
        if (error.status >= 400 && error.status < 500) {
          records.pending = null;
          changed(node);
        }
        throw error;
      }
      await recover();
    }
    if (owner.stopped && !owner.detached) onProgress('Stopped after the current segment.');
  } finally {
    active.delete(node);
  }
}
