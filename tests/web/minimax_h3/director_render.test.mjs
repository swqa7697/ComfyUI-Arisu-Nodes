// Director rendering with either video saver: the default and project take directories, the
// project read from the prompt before the run, the saver choice, and what a removed latent leaves usable.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readDocument, timeline } from '../../../web/js/minimax_h3/director_document.js';
import {
  refreshRenderTakes,
  renderSegments,
  renderStatus,
  renderTake,
  revisionFootage,
  revisionPredecessors,
  saverCandidates,
  takeLocation,
} from '../../../web/js/minimax_h3/director_render.js';
import { applyDraft } from '../../../web/js/minimax_h3/director_review.js';
import { api, jsonResponse, resetApi } from '../support/api.mjs';
import { app, resetApp } from '../support/app.mjs';
import { makeGraph, makeNode } from '../support/litegraph.mjs';

const DIRECTOR = 'ArisuMiniMaxH3DirectorWorkbench';
const LATENT = 'clip_00001.safetensors';
const SEGMENT = { seconds: 5, overlap_frames: 22, bindings: [] };
const FILM = readDocument(
  JSON.stringify({
    version: 1,
    segments: [
      { ...SEGMENT, id: 'a', prompt: 'A', transition: 'cut', overlap_frames: 0 },
      { ...SEGMENT, id: 'b', prompt: 'B', transition: 'continuation' },
    ],
    selected: 'a',
  }),
);

/** The Director template's render chain in API format, ending in the given saver (node 11). */
function chain(saver) {
  const node = (class_type, inputs = {}) => ({ class_type, inputs });
  return {
    1: node(DIRECTOR, { film_json: '' }),
    2: node('ArisuMiniMaxH3HybridToVideo', { prompt: ['1', 0], video_settings: ['1', 1], resources: ['1', 2] }),
    3: node('MiniMaxH3MotionContextLoadLatent'),
    4: node('MiniMaxH3MotionContext', {
      context_latent: ['3', 0],
      conditioning: ['2', 0],
      latent: ['2', 1],
      hold: 'masked',
      geiru_drop: true,
    }),
    5: node('KSampler', { positive: ['4', 0], latent_image: ['4', 2] }),
    6: node('MiniMaxH3MotionContextSaveLatent', { latent: ['5', 0], pin_frames: ['4', 1], geiru_drop: ['4', 3] }),
    7: node('VAEDecode', { samples: ['5', 0] }),
    8: node('VAEDecodeAudio', { samples: ['5', 0] }),
    9: node('MiniMaxH3MotionContextTrim', { trim_frames: ['4', 1], geiru_drop: ['4', 3], images: ['7', 0], audio: ['8', 0] }),
    10: node('CreateVideo', { images: ['9', 0], audio: ['9', 1], fps: 24 }),
    11: saver,
  };
}

function arisuSaver(project_prefix) {
  return {
    class_type: 'ArisuSaveVideoSegment',
    inputs: { video: ['10', 0], project_prefix, clip_name: 'clip', codec: 'h264', crf: 18, take_context: '' },
  };
}

/**
 * A stand-in for ComfyUI and the pack's take route: every prompt succeeds and saves into the
 * directory its prefix names, and the route reports the artifacts that have not been removed.
 */
function serve(server) {
  const answer = (route, init) => {
    api.responses.push(answer);
    if (route === '/prompt') {
      const body = JSON.parse(init.body);
      server.prompts.push(body);
      return jsonResponse(200, { prompt_id: body.prompt_id });
    }
    if (route.startsWith('/history/')) {
      const id = route.slice('/history/'.length);
      const { prompt, partial_execution_targets: targets } = server.prompts.find((body) => body.prompt_id === id);
      const video = prompt[targets[0]];
      const segmentSaver = video.class_type === 'ArisuSaveVideoSegment';
      const project = video.inputs.project_prefix;
      const subfolder = segmentSaver
        ? `${project ? `${project}/director` : 'arisu_director'}/${id}`
        : video.inputs.filename_prefix.replace(/\/clip$/, '');
      const latentFolder = server.latentFolder ?? prompt[targets[1]].inputs.filename_prefix.replace(/\/clip$/, '');
      const files = { images: [{ filename: segmentSaver ? 'clip.mp4' : 'clip_00002_.mp4', subfolder, type: 'output' }], animated: [true] };
      return jsonResponse(200, {
        [id]: {
          status: { status_str: 'success', completed: true },
          outputs: {
            // The latent already took counter 1 in this directory, so a stock saver's video is number 2.
            [targets[0]]: files,
            [targets[1]]: { latents: [{ filename: LATENT, subfolder: latentFolder, type: 'output' }] },
          },
        },
      });
    }
    if (route.startsWith('/arisu/resources/director-project?')) {
      const query = new URLSearchParams(route.slice(route.indexOf('?') + 1));
      return jsonResponse(200, { project: query.get('project').replace('%second%', '37') });
    }
    if (route.startsWith('/arisu/resources/director-take?')) {
      const query = new URLSearchParams(route.slice(route.indexOf('?') + 1));
      server.inspected.push(Object.fromEntries(query));
      const take = query.get('take');
      if (server.removed.video.has(take)) return jsonResponse(200, {});
      return jsonResponse(200, { video: true, ...(server.removed.latent.has(take) ? {} : { latent: true }) });
    }
    throw new Error(`unexpected request ${route}`);
  };
  resetApi();
  api.responses.push(answer);
}

test('Director renders through either saver into the default or project directory and keeps footage after its latent is removed', async () => {
  const graph = makeGraph();
  resetApp(graph);
  const director = makeNode({ id: 1, type: DIRECTOR, graph });
  const server = { prompts: [], inspected: [], removed: { video: new Set(), latent: new Set() } };
  let output;
  const savedDirector = { id: 1, type: DIRECTOR, widgets_values: ['original'], widgets_values_named: { film_json: 'original' } };
  const workflow = { nodes: [savedDirector], definitions: { subgraphs: [] } };
  app.graphToPrompt = async () => ({ output, workflow });
  const render = (selected) => renderSegments(director, { ...FILM, selected }, false);
  const refresh = () => refreshRenderTakes(director, FILM);
  const last = () => server.prompts.at(-1);
  serve(server);

  // the stock saver uses the default directory: one prefix for both savers, slot 1 for the latent, no project anywhere
  output = chain({ class_type: 'SaveVideo', inputs: { video: ['10', 0], filename_prefix: 'video/ComfyUI' } });
  await render('a');
  const stock = renderTake(director, 'a');
  assert.equal(last().prompt_id, stock.id);
  assert.equal(last().client_id, 'test-client');
  assert.deepEqual(last().partial_execution_targets, ['11', '6']);
  assert.deepEqual(last().prompt[11].inputs, { video: ['10', 0], filename_prefix: `arisu_director/${stock.id}/clip` });
  assert.deepEqual(last().prompt[6].inputs, { ...output[6].inputs, filename_prefix: `arisu_director/${stock.id}/clip`, clip_index: 1 });
  assert.deepEqual([last().prompt[3].inputs.latent_path, last().prompt[3].inputs.clip_index], ['arisu_director', 0]);
  assert.deepEqual([stock.saver, stock.project], ['SaveVideo', '']);
  // the receipt is located by its saved directory, whatever counter the video received
  assert.deepEqual(takeLocation(stock), { project: '', dir: `arisu_director/${stock.id}` });
  assert.deepEqual(server.inspected.at(-1), { take: stock.id, video: 'clip_00002_.mp4' });
  await refresh();
  assert.equal(renderStatus(director, 'a', FILM), 'Rendered');

  // the pack's saver with a project: Director reads it through Path Builder, String Concatenate and a
  // primitive before the run, and both savers write below <project>/director/<take>
  output = chain(arisuSaver(['12', 0]));
  output[12] = { class_type: 'ArisuPathBuilder', inputs: { segment_2: ['14', 0], segment_1: ' motion_context/', segment_3: '%second%' } };
  output[14] = { class_type: 'StringConcatenate', inputs: { string_a: 'fix', string_b: ['13', 0], delimiter: '' } };
  output[13] = { class_type: 'PrimitiveString', inputs: { value: 'ed/' } };
  await render('a');
  const first = renderTake(director, 'a');
  const project = 'motion_context/fixed/37';
  const dir = `${project}/director/${first.id}`;
  assert.notEqual(first.id, stock.id);
  assert.equal('filename_prefix' in last().prompt[11].inputs, false);
  assert.deepEqual(output[11].inputs.project_prefix, ['12', 0], 'the editable graph keeps the project wire');
  assert.equal(last().prompt[11].inputs.project_prefix, project);
  assert.deepEqual(Object.keys(last().prompt[11].inputs).sort(), Object.keys(output[11].inputs).sort());
  assert.deepEqual(last().partial_execution_targets, ['11', '6']);
  assert.deepEqual(last().prompt[6].inputs, { ...output[6].inputs, filename_prefix: `${dir}/clip`, clip_index: 1 });
  assert.equal(last().prompt[3].inputs.latent_path, `${project}/director`);
  assert.deepEqual(JSON.parse(last().prompt[11].inputs.take_context), {
    take: first.id,
    identity: { uid: first.identity.uid, order: 1, title: 'A' },
    segment: 'a',
    predecessor: null,
    transition: 'cut',
  });
  assert.equal(output[11].inputs.take_context, '', 'only the submitted copy carries a context');
  assert.deepEqual([first.saver, first.project], ['ArisuSaveVideoSegment', project]);
  assert.deepEqual(takeLocation(first), { project, dir });
  assert.deepEqual(server.inspected.at(-1), { take: first.id, video: 'clip.mp4', project });

  // a continuation loads its predecessor's latent from that take's own directory and names it in the context
  await render('b');
  const second = renderTake(director, 'b');
  assert.deepEqual([last().prompt[3].inputs.latent_path, last().prompt[3].inputs.clip_index], [`${dir}/${LATENT}`, 1]);
  assert.deepEqual(JSON.parse(last().prompt[11].inputs.take_context), {
    take: second.id,
    identity: { uid: second.identity.uid, order: 2, title: 'B' },
    segment: 'b',
    predecessor: first.id,
    transition: 'continuation',
  });
  assert.equal(second.predecessor, first.id);
  await refresh();
  assert.deepEqual([renderStatus(director, 'a', FILM), renderStatus(director, 'b', FILM)], ['Rendered', 'Rendered']);

  // A pending or newly selected revision makes the saved tail unusable through the next cut.
  const third = { ...FILM.segments[1], id: 'c', prompt: 'C' };
  const sequence = { ...FILM, segments: [...FILM.segments, third] };
  const tails = await revisionPredecessors(director, sequence, ['b', 'c']);
  assert.deepEqual(Object.keys(tails), ['b']);
  assert.equal(tails.b.take, first.id);
  assert.deepEqual(await revisionPredecessors(director, sequence, ['a', 'c']), {});
  assert.deepEqual(await revisionPredecessors(director, sequence, ['c'], [sequence.segments[0]]), {});

  // Applying an out-of-date batch cannot overwrite a later edit, even on a fixed neighboring shot.
  const draft = { changes: [sequence.segments[0], third].map((segment) => ({ ...segment, prompt: `${segment.prompt} at night` })) };
  const revised = structuredClone(sequence);
  revised.selected = 'b';
  revised.segments[1].prompt = 'A manual change';
  assert.throws(() => applyDraft(revised, draft, { before: sequence }));
  assert.deepEqual(
    revised.segments.map((s) => s.prompt),
    ['A', 'A manual change', 'C'],
  );
  revised.segments[1].prompt = 'B';
  applyDraft(revised, draft, { before: sequence });
  assert.deepEqual(
    revised.segments.map((s) => s.prompt),
    ['A at night', 'B', 'C at night'],
  );
  assert.equal(revised.selected, 'b');
  assert.equal(await revisionFootage(director, revised, 2), null);

  // Legacy receipts captured the tail cut but no hold mode. Only a continuation needs another render.
  const legacy = { properties: structuredClone(director.properties) };
  const legacyCut = renderTake(legacy, 'a');
  const legacyContinuation = renderTake(legacy, 'b');
  const oldRevision = (prompt, transition, overlap) =>
    JSON.stringify([prompt, 124, transition, overlap, [], FILM.film.aspect_ratio, FILM.film.megapixels, FILM.film.frame_picture_tags, 17]);
  legacyCut.revision = oldRevision('A', 'cut', 0);
  legacyContinuation.revision = oldRevision('B', 'continuation', 22);
  assert.deepEqual([renderStatus(legacy, 'a', FILM), renderStatus(legacy, 'b', FILM)], ['Rendered', 'Needs rerender']);
  assert.deepEqual(takeLocation(legacyContinuation), takeLocation(second), 'existing footage remains available for playback and assembly');

  // a removed latent leaves the footage in place but no longer feeds a continuation; a removed video is unavailable
  server.removed.latent.add(first.id);
  server.removed.video.add(second.id);
  await refresh();
  assert.deepEqual([renderStatus(director, 'a', FILM), renderStatus(director, 'b', FILM)], ['Latent removed', 'Output unavailable']);
  await assert.rejects(render('b'));
  assert.deepEqual(await revisionFootage(director, FILM, 1), {
    project,
    take: first.id,
    video: first.video.filename,
    segment: 'a',
  });
  const edited = structuredClone(FILM);
  edited.segments[0].prompt = 'A different opening shot.';
  assert.equal(await revisionFootage(director, edited, 1), null, 'an edited predecessor no longer matches its take');
  assert.equal(await revisionFootage(director, FILM, 0), null, 'a cut starts from the film plan');
  server.removed.latent.clear();
  server.removed.video.clear();

  // Two history outputs from different takes cannot complete a render or displace its last usable take.
  server.latentFolder = 'another/take';
  await assert.rejects(render('b'), /do not belong/);
  assert.equal(director.properties.directorRenders.pending, null);
  assert.equal(renderTake(director, 'b').id, second.id);
  delete server.latentFolder;

  // receipts whose files sit outside their take's directory locate nowhere
  for (const [name, take] of Object.entries({
    'another take': { ...first, video: { ...first.video, subfolder: `motion_context/fixed/director/${stock.id}` } },
    'no project': { ...first, video: { ...first.video, subfolder: `/director/${first.id}` }, latent: null },
    'stray latent': { ...first, latent: { ...first.latent, subfolder: `arisu_director/${first.id}` } },
    'other latent slot': { ...first, latent: { ...first.latent, filename: 'clip_00002.safetensors' } },
    'temp video': { ...first, video: { ...first.video, type: 'temp' } },
    'unrelated video': { ...first, video: { ...first.video, filename: 'another.mp4' } },
  }))
    assert.equal(takeLocation(take), null, `case=${name}`);

  // a project computed by another node cannot be read before the run: nothing is queued and no receipt is left pending
  const queued = server.prompts.length;
  output = chain(arisuSaver(['15', 0]));
  output[15] = { class_type: 'SomeTextNode', inputs: {} };
  await assert.rejects(render('a'));
  assert.equal(server.prompts.length, queued);
  assert.equal(director.properties.directorRenders.pending, null);

  // a blank project uses the default directory, still with the pack's saver and its context
  output = chain(arisuSaver(''));
  await render('a');
  const blank = renderTake(director, 'a');
  assert.equal('filename_prefix' in last().prompt[11].inputs, false);
  assert.deepEqual(JSON.parse(last().prompt[11].inputs.take_context), {
    take: blank.id,
    identity: first.identity,
    segment: 'a',
    predecessor: null,
    transition: 'cut',
  });
  assert.equal(blank.video.subfolder, `arisu_director/${blank.id}`);
  assert.deepEqual([blank.saver, blank.project], ['ArisuSaveVideoSegment', '']);

  // two savers behind Create Video: Director refuses until one is chosen, then renders through that one only
  output = chain(arisuSaver('motion_context/fixed'));
  output[16] = { class_type: 'SaveVideo', inputs: { video: ['10', 0], filename_prefix: 'video/ComfyUI' } };
  output[17] = { class_type: 'SaveVideo', inputs: { video: ['9', 0], filename_prefix: 'elsewhere' } };
  assert.deepEqual(saverCandidates(director), []);
  await assert.rejects(render('a'));
  assert.equal(server.prompts.length, queued + 1);
  assert.deepEqual(saverCandidates(director), [
    { id: '11', type: 'ArisuSaveVideoSegment' },
    { id: '16', type: 'SaveVideo' },
  ]);
  director.properties.directorSaver = '16';
  await render('a');
  const chosen = renderTake(director, 'a');
  assert.deepEqual(last().partial_execution_targets, ['16', '6']);
  assert.equal(last().prompt[16].inputs.filename_prefix, `arisu_director/${chosen.id}/clip`);
  assert.deepEqual(last().prompt[11].inputs, output[11].inputs, 'the saver that was not chosen keeps its own inputs');
  assert.deepEqual([chosen.saver, chosen.project], ['SaveVideo', '']);

  // a chain with no saver behind Create Video is not a Director workflow
  output = chain({ class_type: 'SaveVideo', inputs: { video: ['9', 0], filename_prefix: 'elsewhere' } });
  await assert.rejects(render('a'));
  assert.deepEqual(saverCandidates(director), [], 'a stale choice list does not outlive the chain it came from');

  // A masked render can bypass an older Join Match node. A live correction would use the dropped tail.
  output = chain(arisuSaver('film'));
  const motion = '12:4';
  const sampler = '12:5';
  const match = '12:6';
  const toggle = '12:7';
  output[motion] = output[4];
  delete output[4];
  delete output[5];
  output[9].inputs.trim_frames = [motion, 1];
  output[9].inputs.geiru_drop = [motion, 3];
  output[6].inputs.pin_frames = [motion, 1];
  output[6].inputs.geiru_drop = [motion, 3];
  output[sampler] = {
    class_type: 'ArisuMiniMaxH3SelfLiftProgressiveSampler',
    inputs: { conditioning: [motion, 0], latent_image: [motion, 2] },
  };
  output[match] = {
    class_type: 'MiniMaxH3JoinMatch',
    inputs: { samples: [sampler, 0], context_length: [motion, 1], context_latent: ['3', 0] },
  };
  output[toggle] = { class_type: 'ComfySwitchNode', inputs: { switch: false, on_false: [sampler, 0], on_true: [match, 0] } };
  output[6].inputs.latent = output[7].inputs.samples = output[8].inputs.samples = [toggle, 0];
  await render('a');
  const cut = renderTake(director, 'a');
  output[toggle].inputs.switch = true;
  await assert.rejects(render('b'), /Bypass H3 Join Match/);
  output[match].inputs.strength = 0;
  await render('b');
  const continuation = last().prompt;
  assert.equal(continuation[3].inputs.latent_path, `${cut.latent.subfolder}/${cut.latent.filename}`);
  assert.equal(continuation[motion].inputs.context_length, '22');
  assert.deepEqual(continuation[toggle], output[toggle]);
  assert.deepEqual(
    [continuation[6].inputs.latent, continuation[7].inputs.samples, continuation[8].inputs.samples],
    Array(3).fill([toggle, 0]),
  );

  const beforeInvalid = server.prompts.length;
  output[8].inputs.samples = [sampler, 0];
  await assert.rejects(render('a'));
  output[8].inputs.samples = [toggle, 0];
  output[sampler].inputs.latent_image = ['2', 0];
  await assert.rejects(render('a'));
  output[sampler].inputs.latent_image = [motion, 2];
  output[match].inputs.samples = [toggle, 0];
  await assert.rejects(render('a'));
  output[match].inputs.samples = [sampler, 0];
  output[toggle].inputs.switch = ['13', 0];
  output[13] = { class_type: 'PrimitiveBoolean', inputs: { value: false } };
  output[toggle].inputs.on_false = ['3', 0];
  await assert.rejects(render('a'));
  assert.equal(server.prompts.length, beforeInvalid);
  output[toggle].inputs.on_false = [sampler, 0];
  // rgthree's header stays reactive in graphToPrompt's output. Editing a LoRA between takes applies to the next render sequence.
  const header = new Proxy({ type: 'PowerLoraLoaderHeaderWidget' }, {});
  const lora = { lora: 'film.safetensors', on: true, strength: 0.5 };
  output[sampler].inputs.model = ['14', 0];
  output[14] = { class_type: 'Power Lora Loader (rgthree)', inputs: { PowerLoraLoaderHeaderWidget: header, lora_1: lora } };
  // rgthree resolves its special seeds on queue and writes the last value into its control and both prompt representations.
  const seedId = '12:15';
  const seed = makeNode({ id: 15, type: 'Seed (rgthree)', widgets: [{ name: 'seed', value: -1, options: { step: 10 } }] });
  seed.seedWidget = seed.widgets[0];
  seed.properties.randomMin = 700;
  seed.lastSeedButton = {};
  const seedCalls = [];
  seed.handleApiHijacking = function ({ detail }) {
    seedCalls.push([this.id, this.seedWidget.value, this.properties.randomMin, this.lastSeed]);
    const value = this.seedWidget.value === -1 ? this.properties.randomMin + seedCalls.length : this.seedWidget.value;
    detail.output[this.id].inputs.seed = value;
    detail.workflow.definitions.subgraphs[0].nodes[0].widgets_values[this.widgets.indexOf(this.seedWidget)] = value;
    this.lastSeed = value;
    this.lastSeedButton.label = String(value);
  };
  graph.nodes.push({ getInnerNodes: () => [{ node: seed, id: seedId }] });
  const sharedSeedId = '17:15';
  graph.nodes.push({ getInnerNodes: () => [{ node: seed, id: sharedSeedId }] });
  const savedSeed = { id: 15, type: seed.type, widgets_values: [-1], widgets_values_named: { seed: -1 } };
  workflow.nodes.push({ id: 12, type: 'sampling' }, { id: 17, type: 'sampling' });
  workflow.definitions.subgraphs.push({ id: 'sampling', nodes: [savedSeed] });
  output[seedId] = { class_type: seed.type, inputs: { seed: -1 } };
  output[sharedSeedId] = { class_type: seed.type, inputs: { seed: -1 } };
  output[16] = { class_type: 'ComfySwitchNode', inputs: { switch: false, on_false: [seedId, 0], on_true: [sharedSeedId, 0] } };
  output[sampler].inputs.seed = ['16', 0];
  await renderSegments(director, edited, true, () => {
    if (server.prompts.length > beforeInvalid) {
      lora.strength = 1;
      seed.seedWidget.value = 42;
      seed.properties.randomMin = 900;
    }
  });
  assert.deepEqual(
    server.prompts
      .slice(beforeInvalid)
      .map(({ prompt }) => [JSON.parse(prompt[1].inputs.film_json).selected, prompt[14].inputs.lora_1.strength]),
    [
      ['a', 0.5],
      ['b', 0.5],
    ],
  );
  assert.deepEqual(last().prompt[14].inputs.PowerLoraLoaderHeaderWidget, header);
  assert.deepEqual(last().prompt[toggle], output[toggle], 'the linked switch stays under workflow control');
  assert.deepEqual(seedCalls, [
    [seedId, -1, 700, undefined],
    [seedId, -1, 700, 701],
  ]);
  assert.deepEqual([seed.lastSeed, seed.lastSeedButton.label], [702, '702']);
  for (const [i, body] of server.prompts.slice(beforeInvalid).entries()) {
    const meta = body.extra_data.extra_pnginfo.workflow;
    const film = body.prompt[1].inputs.film_json;
    const stored = meta.definitions.subgraphs[0].nodes[0];
    assert.deepEqual([meta.nodes[0].widgets_values[0], meta.nodes[0].widgets_values_named.film_json], [film, film]);
    assert.deepEqual([body.prompt[seedId].inputs.seed, stored.widgets_values[0], stored.widgets_values_named.seed], Array(3).fill(701 + i));
    assert.equal(body.prompt[sharedSeedId].inputs.seed, body.prompt[seedId].inputs.seed);
    assert.deepEqual(body.prompt[16], output[16]);
  }
  assert.deepEqual([output[seedId].inputs.seed, savedSeed.widgets_values[0], savedSeed.widgets_values_named.seed], [-1, -1, -1]);
  assert.equal(savedDirector.widgets_values[0], 'original');
  await renderSegments(director, edited, true);
  assert.equal(seedCalls.length, 2, 'skipping completed takes does not advance the seed');
  output[seedId].inputs.seed = ['13', 0];
  output[sharedSeedId].inputs.seed = ['13', 0];
  await render('a');
  assert.deepEqual(last().prompt[seedId].inputs.seed, ['13', 0], 'a linked seed stays under workflow control');
  assert.equal(seedCalls.length, 2);

  assert.deepEqual(
    timeline(FILM).map(({ frames, start, end }) => [frames, start, end]),
    [
      [124, 0, 107],
      [124, 107, 192],
    ],
  );
  const longHold = structuredClone(FILM);
  longHold.segments[1].overlap_frames = 56;
  assert.equal(timeline(longHold)[1].outside, true, '124 frames cannot hold 56 + 17 frames of sound');
  longHold.segments[1].seconds = 6;
  assert.equal(timeline(longHold)[1].outside, false);

  // The same 0.8 graph can carry masked audio and video through SelfLift or the native sampler.
  output = chain(arisuSaver('film'));
  output[4].inputs.hold = 'pinned';
  await assert.rejects(render('b'), /Select masked hold/);
  output[4].inputs.hold = 'masked';
  output[6].inputs.prompt = ['1', 0];
  output[5].inputs.latent_image = ['2', 1];
  await assert.rejects(renderSegments(director, FILM, true), /held picture and sound/);
  Object.assign(output[5], {
    class_type: 'ArisuMiniMaxH3SelfLiftProgressiveSampler',
    inputs: { conditioning: ['4', 0], latent_image: ['4', 2] },
  });
  await render('a');
  await render('b');
  const take = renderTake(director, 'a');
  assert.equal(renderTake(director, 'b').predecessor, take.id);
  assert.equal(last().prompt[3].inputs.latent_path, `${take.latent.subfolder}/${take.latent.filename}`);
  assert.deepEqual(
    [last().prompt[6].inputs.prompt, last().prompt[6].inputs.pin_frames, last().prompt[6].inputs.geiru_drop],
    [
      ['1', 0],
      ['4', 1],
      ['4', 3],
    ],
  );
  assert.equal(renderStatus(director, 'a', FILM), 'Rendered');
  output[5] = { class_type: 'SamplerCustomAdvanced', inputs: { guider: ['14', 0], latent_image: ['4', 2] } };
  output[14] = { class_type: 'BasicGuider', inputs: { conditioning: ['4', 0] } };
  await renderSegments(director, FILM, false);
  assert.deepEqual(last().prompt[5], output[5]);
  output[14].inputs.conditioning = ['2', 0];
  await assert.rejects(renderSegments(director, FILM, false), /BasicGuider.conditioning/);
  output[14] = { class_type: 'CFGGuider', inputs: { positive: ['4', 0], negative: ['2', 0], cfg: 1 } };
  await renderSegments(director, FILM, false);
  assert.deepEqual(last().prompt[14], output[14]);
  output[9].inputs.geiru_drop = ['4', 1];
  await assert.rejects(renderSegments(director, FILM, false), /Trim.geiru_drop/);
  output[9].inputs.geiru_drop = ['4', 3];
  delete output[6].inputs.geiru_drop;
  await assert.rejects(render('a'), /SaveLatent.geiru_drop/);
  output[6].inputs.geiru_drop = ['4', 3];
  output[10].inputs.fps = 30;
  await assert.rejects(render('a'), /24 fps/);
  output[10].inputs.fps = 24;
  delete output[4].inputs.geiru_drop;
  await assert.rejects(render('a'), /Enable geiru_drop on Motion Context/);
  output[4].inputs.geiru_drop = ['15', 0];
  output[15] = { class_type: 'PrimitiveBoolean', inputs: { value: false } };
  await assert.rejects(render('a'), /Enable geiru_drop on Motion Context/);
  output[15].inputs.value = true;
  await render('a');
  assert.deepEqual(last().prompt[4].inputs.geiru_drop, ['15', 0]);
});
