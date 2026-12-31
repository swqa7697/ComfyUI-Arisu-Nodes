import assert from 'node:assert/strict';
import { test } from 'node:test';
import { agentStatus } from '../../../web/js/minimax_h3/agent_settings.js';
import { captureWorkbenchPrompt } from '../../../web/js/minimax_h3/settings_broadcast.js';
import { api, jsonResponse, resetApi } from '../support/api.mjs';
import { app, extensionNamed, resetApp, toasts } from '../support/app.mjs';
import { body, descendants, resetDom } from '../support/dom.mjs';
import { makeGraph, makeNode, makeSetGet } from '../support/litegraph.mjs';
import '../../../web/js/minimax_h3/prompt_workbench.js';

const TYPE = 'ArisuMiniMaxH3PromptWorkbench';
const definition = { prototype: {} };
extensionNamed('Arisu.MiniMaxH3.PromptWorkbench').beforeRegisterNodeDef(definition, { name: TYPE });
const widget = (node, name) => node.widgets.find((item) => item.name === name);
const panel = (node) => widget(node, 'workbench').element;
const find = (root, label) =>
  descendants(root).find((item) => item.ariaLabel === label) ?? descendants(root).find((item) => item.textContent === label);
const settle = () => new Promise((resolve) => setImmediate(resolve));

test('Workbench keeps finalized text independent of setup, source notes and reviewed or late drafts', async (t) => {
  resetApp(makeGraph());
  resetApi();
  resetDom();
  const originalFetch = api.fetchApi;
  const graph = app.graph;
  const workflow = { isPersisted: true };
  app.extensionManager.workflow.activeWorkflow = workflow;
  app.extensionManager.workflow.openWorkflows = [workflow];
  let changes = 0;
  graph.beforeChange = () => changes++;
  graph.afterChange = () => {};
  let node = makeNode({
    id: 1,
    type: TYPE,
    graph,
    widgets: Object.entries({
      agent: 'codex',
      skill: 'bundled:with-ref',
      context_length: '22',
      audio_context_length: 24,
      reference_notes: '{}',
      trigger_words: '',
      requirements: '',
      finalized_prompt: 'keep',
      prepare_job: 'stale',
      motion_enabled: true,
      selection_id: '',
    }).map(([name, value]) => ({ name, value })),
    inputs: ['video_settings', 'resources', 'context_latent', 'vae'].map((name) => ({ name })),
  });
  api.responses.push(jsonResponse(200, { docker: false }));
  definition.prototype.onNodeCreated.call(node);
  try {
    await settle();
    assert.equal(widget(node, 'prepare_job').value, '');
    assert(!descendants(panel(node)).find((item) => item.className === 'generation-fields').disabled);
    assert(find(panel(node), 'Generate Prompt').disabled);
    find(panel(node), 'Generation Results').onclick();
    assert(find(body, 'Generation Activity'));
    assert.equal(find(body, 'Output Prompt').value, '');
    find(body, 'Close').onclick();
    const final = find(panel(node), 'Finalized Prompt');
    assert.equal(final.tagName, 'TEXTAREA');
    final.value = 'manual';
    final.oninput();
    assert.equal(widget(node, 'finalized_prompt').value, 'manual');
    assert.equal(descendants(panel(node)).filter((item) => item.tagName === 'SELECT').length, 3);

    api.responses.push(jsonResponse(200, { docker: true, agents: { codex: { ready: false } } }));
    await agentStatus(true);
    await node.arisuRefreshSources();
    await settle();
    assert(find(panel(node), 'Setup') && find(panel(node), 'Generate Prompt').disabled);
    assert(!find(panel(node), 'Generation Results').disabled);
    // Disclosure choices survive rebuilds even before a browser toggle event arrives.
    const motionContext = () => descendants(panel(node)).find((item) => item.className === 'context');
    assert.equal(motionContext().open, false);
    motionContext().open = true;
    find(panel(node), 'Skill').onchange();
    assert.equal(motionContext().open, true);

    // Disabling motion preserves connected sockets and stored controls.
    const latentInput = node.inputs.find((item) => item.name === 'context_latent');
    const vaeInput = node.inputs.find((item) => item.name === 'vae');
    assert.equal(find(panel(node), 'Enable motion context').disabled, true);
    latentInput.link = 990;
    definition.prototype.onConnectionsChange.call(node);
    assert.equal(find(panel(node), 'Enable motion context').disabled, true);
    assert.equal(motionContext().open, true);
    motionContext().open = false;
    vaeInput.link = 991;
    definition.prototype.onConnectionsChange.call(node);
    await settle();
    assert.equal(descendants(panel(node)).find((item) => item.className === 'motion').disabled, false);
    assert.equal(motionContext().open, false);
    const overlap = find(panel(node), 'Context Length in Frames');
    overlap.value = '39';
    overlap.onchange();
    const toggle = find(panel(node), 'Enable motion context');
    assert.equal(toggle.disabled, false);
    assert(!find(panel(node), 'Visual Notes') && !find(panel(node), 'Audio Notes'));
    assert(!find(panel(node), 'Audio Context Length in Frames'));
    toggle.checked = false;
    toggle.onchange();
    assert.equal(descendants(panel(node)).find((item) => item.className === 'motion').disabled, true);
    assert.equal(latentInput.link, 990);
    assert.equal(vaeInput.link, 991);
    assert.equal(widget(node, 'context_length').value, '39');
    const noMotion = captureWorkbenchPrompt(node);
    assert.equal(noMotion.output['1'].inputs.context_latent, undefined);
    assert.equal(noMotion.output['1'].inputs.vae, undefined);
    assert.equal(noMotion.framePictureTags, undefined);
    toggle.checked = true;
    toggle.onchange();
    // The Workbench and its consuming Hybrid share the render chain's loader and overlap.
    const loader = makeNode({ id: 990, type: 'MiniMaxH3MotionContextLoadLatent', graph });
    const vae = makeNode({ id: 991, type: 'VAELoader', graph });
    const hybrid = makeNode({
      id: 992,
      type: 'ArisuMiniMaxH3HybridToVideo',
      graph,
      inputs: [{ name: 'prompt', link: 992 }],
      widgets: [{ name: 'frame_picture_tags', value: 'before_refs' }],
    });
    const motion = makeNode({
      id: 993,
      type: 'MiniMaxH3MotionContext',
      graph,
      inputs: [
        { name: 'context_latent', link: 990 },
        { name: 'conditioning', link: 993 },
      ],
      widgets: [
        { name: 'context_length', value: '22' },
        { name: 'hold', value: 'masked' },
        { name: 'geiru_drop', value: true },
      ],
    });
    graph.links = Object.fromEntries(
      [
        [990, loader],
        [991, vae],
        [992, node],
        [993, hybrid],
      ].map(([link, origin]) => [link, { origin_id: origin.id, origin_slot: 0 }]),
    );
    assert.throws(() => captureWorkbenchPrompt(node), /context length/i);
    widget(motion, 'context_length').value = '39';
    const matching = captureWorkbenchPrompt(node);
    assert.deepEqual(Object.keys(matching.output).sort(), ['1', '990', '991']);
    assert.equal(matching.framePictureTags, 'before_refs');
    const alternate = makeNode({
      id: 994,
      type: 'ArisuMiniMaxH3HybridToVideoAdvanced',
      graph,
      inputs: [{ name: 'prompt', link: 992 }],
      widgets: [{ name: 'frame_picture_tags', value: 'none' }],
    });
    assert.equal(captureWorkbenchPrompt(node).framePictureTags, undefined);
    widget(motion, 'geiru_drop').value = false;
    assert.throws(() => captureWorkbenchPrompt(node), /Geiru drop/);
    graph.nodes = graph.nodes.filter((n) => ![loader, vae, hybrid, motion, alternate].includes(n));
    delete latentInput.link;
    definition.prototype.onConnectionsChange.call(node);
    assert.equal(find(panel(node), 'Enable motion context').disabled, true);
    assert.equal(widget(node, 'motion_enabled').value, true);
    delete vaeInput.link;

    const data = {
      version: 1,
      keyframes: { first: { id: 'key', path: 'key.png' }, last: null },
      references: [
        { id: 'a', root: 'input', path: 'a.png', kind: 'image' },
        { id: 'b', root: 'input', path: 'b.webm', kind: 'video' },
        { id: 'muted', root: 'input', path: 'muted.wav', kind: 'audio', muted: true },
      ],
    };
    const studio = makeNode({
      id: 2,
      type: 'ArisuMiniMaxH3ResourceStudio',
      graph,
      widgets: [
        { name: 'resources_json', value: JSON.stringify(data) },
        { name: 'advertise_resources', value: false },
      ],
    });
    graph.links = { 10: { origin_id: 2, origin_slot: 0 } };
    node.inputs.find((item) => item.name === 'resources').link = 10;
    definition.prototype.onConnectionsChange.call(node);
    await settle();
    const note = find(panel(node), 'Notes for a.png');
    assert(note && !find(panel(node), 'Notes for key.png') && !find(panel(node), 'Notes for muted.wav'));
    assert(!find(panel(node), 'Audio Analysis'));
    note.value = 'red coat';
    note.oninput();
    data.references.reverse();
    widget(studio, 'resources_json').value = JSON.stringify(data);
    node.arisuRefreshSources();
    await settle();
    assert.equal(find(panel(node), 'Notes for a.png').value, 'red coat');
    data.references.find((item) => item.id === 'a').path = 'replacement.png';
    widget(studio, 'resources_json').value = JSON.stringify(data);
    node.arisuRefreshSources();
    await settle();
    assert.equal(find(panel(node), 'Notes for replacement.png').value, '');
    // Set/Get labels are not literal input values: capture the resolved source.
    const get = makeNode({ id: 1985, type: 'GetNode', graph, widgets: [{ name: 'key', value: 'resources' }] });
    get.isVirtualNode = true;
    get.resolveVirtualOutput = () => ({ node: studio, slot: 0 });
    graph.links[14] = { origin_id: get.id, origin_slot: 0 };
    node.inputs.find((item) => item.name === 'resources').link = 14;
    const virtualPrompt = captureWorkbenchPrompt(node);
    assert.deepEqual(virtualPrompt.output['1'].inputs.resources, ['2', 0]);
    assert(virtualPrompt.output['2']);
    assert(!virtualPrompt.output['1985']);
    delete get.resolveVirtualOutput;
    get.getInputLink = () => ({ origin_id: studio.id, origin_slot: 0, resolve: () => ({ outputNode: studio, inputNode: get }) });
    assert.deepEqual(captureWorkbenchPrompt(node).output['1'].inputs.resources, ['2', 0]);
    get.resolveVirtualOutput = () => ({ node: get, slot: 0 });
    assert.throws(() => captureWorkbenchPrompt(node), /cycle/);
    delete get.resolveVirtualOutput;
    node.inputs.find((item) => item.name === 'resources').link = 10;
    // Actual same-graph setter lookup drives both reference notes and capture.
    const routed = makeSetGet(graph, 2000, studio, 0, 'resources');
    graph.links[15] = { origin_id: routed.getter.id, origin_slot: 0 };
    node.inputs.find((item) => item.name === 'resources').link = 15;
    node.arisuRefreshSources();
    await settle();
    assert(find(panel(node), 'Notes for replacement.png'));
    assert.deepEqual(captureWorkbenchPrompt(node).output['1'].inputs.resources, ['2', 0]);
    routed.getter.widgets[0].value = 'missing';
    node.arisuRefreshSources();
    await settle();
    assert(!find(panel(node), 'Notes for replacement.png'));
    assert.throws(() => captureWorkbenchPrompt(node), /could not be resolved/);
    routed.getter.widgets[0].value = 'resources';
    // Preserve a nonzero output slot through a second Set/Get hop and reroute.
    const relay = makeNode({ id: 2010, type: 'Reroute', graph, inputs: [{ name: 'value', link: 15 }] });
    relay.isVirtualNode = true;
    const chained = makeSetGet(graph, 2020, relay, 0, 'relay');
    graph.links[16] = { origin_id: chained.getter.id, origin_slot: 0 };
    graph.links[2000].origin_slot = 3;
    node.inputs.find((item) => item.name === 'resources').link = 16;
    assert.deepEqual(captureWorkbenchPrompt(node).output['1'].inputs.resources, ['2', 3]);
    graph.links[2000] = { origin_id: chained.getter.id, origin_slot: 0 };
    assert.throws(() => captureWorkbenchPrompt(node), /cycle/);
    graph.links[2000] = { origin_id: studio.id, origin_slot: 0 };
    node.inputs.find((item) => item.name === 'resources').link = 10;
    for (const name of ['video_settings', 'context_latent', 'vae']) {
      const socket = node.inputs.find((item) => item.name === name);
      socket.link = 15;
      assert.deepEqual(captureWorkbenchPrompt(node).output['1'].inputs[name], ['2', 0]);
      // SetNode's visible passthrough output is also a native virtual route.
      graph.links[17] = { origin_id: routed.setter.id, origin_slot: 0 };
      socket.link = 17;
      assert.deepEqual(captureWorkbenchPrompt(node).output['1'].inputs[name], ['2', 0]);
      socket.link = null;
    }
    // Notes still resolve when a root Studio feeds an explicit subgraph input.
    const inner = makeGraph('inner');
    inner.beforeChange = graph.beforeChange;
    inner.afterChange = graph.afterChange;
    graph.nodes.splice(graph.nodes.indexOf(node), 1);
    node.graph = inner;
    inner.nodes.push(node);
    const settings = makeNode({
      id: 3,
      type: 'ArisuMiniMaxH3VideoSettings',
      graph,
      widgets: [
        { name: 'length', value: 49 },
        { name: 'width', value: 832 },
        { name: 'height', value: 480 },
      ],
      outputs: ['video_settings'],
    });
    graph.links[13] = { origin_id: 3, origin_slot: 0 };
    const scope = makeNode({
      id: 20,
      type: 'Subgraph',
      graph,
      inputs: [
        { name: 'resources', link: 10 },
        { name: 'video_settings', link: 13 },
      ],
    });
    scope.subgraph = inner;
    // Subgraph input resolution needs the root DTOs in the same execution map.
    class ExecutionDTO {
      constructor(source, path, executionMap) {
        this.node = source;
        this.id = [...path, source.id].join(':');
        this.subgraphNodePath = path;
        this.executionMap = executionMap;
      }
      resolveOutput(slot) {
        return { origin_id: this.id, origin_slot: slot };
      }
      resolveInput(index) {
        const id = { resources: '2', video_settings: '3', prompt: '20:1', frame_picture_tags: '24' }[this.node.inputs[index].name];
        if (!id) return null;
        const source = this.executionMap.get(id);
        if (!source) throw new Error(`No output node DTO found for id [${id}]`);
        return source.resolveOutput(0);
      }
    }
    scope.getInnerNodes = (executionMap) => [new ExecutionDTO(node, [20], executionMap)];
    makeNode({
      id: 23,
      type: 'ArisuMiniMaxH3HybridToVideo',
      graph,
      inputs: [
        { name: 'prompt', link: 520 },
        { name: 'frame_picture_tags', link: 521 },
      ],
    });
    makeNode({ id: 24, type: 'PrimitiveString', graph, widgets: [{ name: 'value', value: 'after_refs' }] });
    inner.links = { 50: { originIsIoNode: true, origin_slot: 0 }, 51: { originIsIoNode: true, origin_slot: 1 } };
    node.inputs.find((item) => item.name === 'video_settings').link = 51;
    node.inputs.find((item) => item.name === 'resources').link = 50;
    definition.prototype.onConnectionsChange.call(node);
    await settle();
    assert(find(panel(node), 'Notes for replacement.png'));
    node.inputs.find((item) => item.name === 'context_latent').link = 11;
    definition.prototype.onConnectionsChange.call(node);
    assert.equal(descendants(panel(node)).find((item) => item.className === 'motion').disabled, true);
    node.inputs.find((item) => item.name === 'vae').link = 12;
    definition.prototype.onConnectionsChange.call(node);
    assert.equal(descendants(panel(node)).find((item) => item.className === 'motion').disabled, false);

    api.responses.push(jsonResponse(200, { docker: true, agents: { codex: { ready: true } } }));
    await agentStatus(true);
    node.arisuRefreshSources();
    await settle();

    api.responses.push(
      jsonResponse(202, { id: 'job1' }),
      jsonResponse(200, { state: 'complete', draft: 'first draft', generation_elapsed_ms: 78000 }),
    );
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    await settle();
    assert.equal(widget(node, 'finalized_prompt').value, 'manual');
    assert(
      !JSON.stringify(node.widgets.filter((item) => item.serialize !== false).map(({ name, value }) => ({ name, value }))).includes(
        'first draft',
      ),
    );
    assert(!find(body, 'Output Prompt'));
    assert.equal(toasts.at(-1).severity, 'success');
    assert(find(panel(node), ' · Agent time 1:18'));
    // A stale provider blocks the next generation while the existing draft stays reviewable.
    const stale = { ready: false, update_required: true, error: 'Codex image is out of date. Choose Update CLI.' };
    api.responses.push(jsonResponse(200, { docker: true, agents: { codex: stale, grok: { ready: true } } }));
    await agentStatus(true);
    node.arisuRefreshSources();
    await settle();
    assert(find(panel(node), stale.error));
    assert(find(panel(node), 'Generate Prompt').disabled);
    assert(!find(panel(node), 'Apply Output').disabled);
    const agent = find(panel(node), 'Agent');
    agent.value = 'grok';
    agent.onchange();
    assert(!find(panel(node), stale.error));
    assert(!find(panel(node), 'Generate Prompt').disabled);
    const nextAgent = find(panel(node), 'Agent');
    nextAgent.value = 'codex';
    nextAgent.onchange();
    assert(find(panel(node), 'Generate Prompt').disabled);
    api.responses.push(jsonResponse(200, { docker: true, agents: { codex: { ready: true } } }));
    await agentStatus(true);
    node.arisuRefreshSources();
    await settle();
    assert(!find(panel(node), stale.error));
    assert(!find(panel(node), 'Generate Prompt').disabled);
    const beforeQuickApply = changes;
    find(panel(node), 'Apply Output').onclick();
    assert.equal(changes, beforeQuickApply + 1);
    assert.equal(widget(node, 'finalized_prompt').value, 'first draft');
    widget(node, 'finalized_prompt').value = 'manual';
    assert.equal(widget(node, 'finalized_prompt').value, 'manual');

    api.responses.push(
      jsonResponse(202, { id: 'job2' }),
      jsonResponse(200, { state: 'complete', draft: 'second draft', generation_elapsed_ms: 3661999 }),
    );
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    await settle();
    api.responses.push(jsonResponse(200, { session: 'job2', lines: [], cursor: 0 }));
    find(panel(node), 'Generation Results').onclick();
    await settle();
    assert(find(body, 'Agent time 1:01:01'));
    const output = find(body, 'Output Prompt');
    output.value = '';
    output.oninput();
    assert.equal(output.disabled, false);
    assert(find(body, 'Apply to Workbench').disabled);
    output.value = 'edited draft';
    output.oninput();
    const before = changes;
    find(body, 'Apply to Workbench').onclick();
    find(body, 'Close').onclick();
    assert.equal(widget(node, 'finalized_prompt').value, 'edited draft');
    assert.equal(changes, before + 1);

    api.responses.push(
      jsonResponse(202, { id: 'failed' }),
      jsonResponse(200, { state: 'failed', error: 'Provider failed', generation_elapsed_ms: 12000 }),
    );
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    await settle();
    assert.equal(toasts.at(-1).severity, 'error');
    assert(!find(panel(node), 'Apply Output'));
    assert(!find(body, 'Output Prompt'));
    assert(find(panel(node), ' · Agent time 0:12'));

    let finish;
    api.responses.push(
      jsonResponse(202, { id: 'job3' }),
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    find(panel(node), 'Generate Prompt').onclick();
    assert(!find(panel(node), 'Apply Output'));
    await settle();
    await settle();
    assert(!find(panel(node), 'Generation Results').disabled);
    const captured = JSON.parse(api.calls.findLast((call) => call.route === '/arisu/workbench/generate').init.body);
    assert.equal(captured.options.frame_picture_tags, 'after_refs');
    assert(!captured.prompt['23'] && !captured.prompt['24']);
    const releases = () => api.calls.filter((call) => call.route === '/arisu/workbench/release').length;
    const beforeEdits = releases();
    find(panel(node), 'Requirements').value = 'Changed for the next run';
    find(panel(node), 'Requirements').oninput();
    widget(studio, 'resources_json').value = JSON.stringify({ ...data, references: [] });
    widget(settings, 'length').value = 97;
    node.arisuRefreshSources();
    definition.prototype.onConnectionsChange.call(node);
    await settle();
    assert.equal(releases(), beforeEdits);
    assert(find(panel(node), 'Generate Prompt').disabled);
    assert.equal(captured.options.motion_enabled, true);
    assert.equal(captured.options.context_length, '39');
    assert(!Object.hasOwn(captured.options, 'audio_context_length'));
    assert(!Object.hasOwn(captured.options, 'motion_notes') && !Object.hasOwn(captured.options, 'motion_audio_notes'));
    const motionSwitch = find(panel(node), 'Enable motion context');
    motionSwitch.checked = false;
    motionSwitch.onchange();
    assert.equal(widget(node, 'motion_enabled').value, false);
    assert.equal(captured.options.motion_enabled, true);
    assert.equal(captured.options.requirements, '');
    assert.equal(JSON.parse(captured.prompt['2'].inputs.resources_json).references.length, 3);
    assert.equal(captured.node_id, '20:1');
    assert.equal(captured.prompt['3'].inputs.length, 49);

    // Status polling runs independently while activity pages are being read.
    let currentStatus = { docker: true, agents: { codex: { ready: true } } };
    api.fetchApi = async function (route, init) {
      if (route === '/arisu/workbench/status') {
        api.calls.push({ route, init });
        return jsonResponse(200, currentStatus);
      }
      return originalFetch.call(this, route, init);
    };
    const framed = (...entries) => `ARISU_ACTIVITY ${JSON.stringify({ version: 1, entries })}`;
    const loaded = '# Skill\n[analysis] File content stays inside the tool\n{"metadata":true}';
    const toolRecord = { id: 'codex:tool1', kind: 'tool', text: 'workbench.read_skill', details: loaded };
    const responseRecord = { id: 'codex:response1', kind: 'agent', text: '```markdown\nA quiet sunrise\n```', details: '' };
    api.responses.push(
      jsonResponse(200, {
        session: 'job3',
        cursor: 1,
        lines: [
          JSON.stringify({ item: { type: 'reasoning', text: 'Inspecting selected reference' } }),
          'More reasoning. '.repeat(100),
          '[tool] workbench.get_context',
          '{',
          '  "references": []',
          '}',
          JSON.stringify({ message: { content: [{ type: 'thinking', thinking: 'Keep the warm lighting' }] } }),
          JSON.stringify({ event: { delta: { type: 'thinking_delta', thinking: 'Preserve the silhouette' } } }),
          '[agent] <img src=x onerror=alert(1)>',
          '{malformed json',
          framed({ id: 'codex:thought1', kind: 'analysis', text: 'Original thought', details: '' }, toolRecord, responseRecord),
          'ARISU_AUDIT secret audit data',
          'ARISU_ACTIVITY {malformed',
        ],
        state: 'running',
      }),
    );
    find(panel(node), 'Generation Results').onclick();
    await settle();
    const activity = find(body, 'Generation Activity');
    assert(activity);
    assert(find(activity, '[analysis] Inspecting selected reference'));
    assert.equal(find(activity, 'More reasoning. '.repeat(100)).parent.parent, activity);
    assert(find(activity, '[analysis] Keep the warm lighting'));
    assert(find(activity, '[analysis] Preserve the silhouette'));
    assert(find(activity, '[agent] <img src=x onerror=alert(1)>'));
    assert(find(activity, '{malformed json'));
    const details = descendants(activity).find((item) => item.tagName === 'DETAILS');
    assert(details && !details.open);
    assert(find(details, '  "references": []'));
    const skillDetails = descendants(activity).find((item) => item.tagName === 'DETAILS' && find(item, 'workbench.read_skill'));
    assert(skillDetails && !skillDetails.open && find(skillDetails, loaded));
    const responses = descendants(activity).filter((item) => item.tagName === 'DETAILS' && find(item, 'Agent response'));
    assert.equal(responses.length, 2);
    assert(responses.every((item) => !item.open));
    assert(find(responses[0], '[agent] <img src=x onerror=alert(1)>'));
    assert(find(responses[1], responseRecord.text));
    responses[1].open = true;
    assert(!find(activity, '[analysis] File content stays inside the tool'));
    assert(!find(activity, 'ARISU_AUDIT secret audit data'));
    skillDetails.open = true;
    skillDetails.children[1].scrollTop = 17;
    const skillPosition = activity.children.indexOf(skillDetails);
    // Compact updates can arrive on a later page. Both text fields retain Unicode and row state.
    api.responses.push(
      jsonResponse(200, {
        session: 'job3',
        cursor: 2,
        lines: [
          framed(
            { id: 'codex:thought1', kind: 'analysis', text: ' 雪🌅', details: '', append: true },
            { ...toolRecord, text: '', details: '\nCompleted 雪', append: true },
            { ...responseRecord, text: '\n雪🌅', append: true },
          ),
        ],
      }),
    );
    await new Promise((resolve) => setTimeout(resolve, 800));
    assert(find(activity, '[analysis] Original thought 雪🌅'));
    assert(skillDetails.open && find(skillDetails, `${loaded}\nCompleted 雪`));
    assert.equal(skillDetails.children[1].scrollTop, 17);
    assert.equal(activity.children.indexOf(skillDetails), skillPosition);
    assert(responses[1].open && find(responses[1], `${responseRecord.text}\n雪🌅`));
    // A repeated provider item updates in place without closing the expanded details.
    api.responses.push(
      jsonResponse(200, {
        session: 'job3',
        cursor: 3,
        lines: [
          framed(
            { id: 'codex:thought1', kind: 'analysis', text: 'Updated thought', details: '' },
            { ...toolRecord, details: `${loaded}\nCompleted` },
            { ...responseRecord, text: '```markdown\nA quiet sunrise over a lake\n```' },
          ),
        ],
      }),
    );
    await new Promise((resolve) => setTimeout(resolve, 800));
    assert(!find(activity, '[analysis] Original thought'));
    assert(!find(activity, '[analysis] Original thought 雪🌅'));
    assert(find(activity, '[analysis] Updated thought'));
    assert(skillDetails.open && find(skillDetails, `${loaded}\nCompleted`));
    assert(responses[1].open && find(responses[1], '```markdown\nA quiet sunrise over a lake\n```'));
    assert.equal(descendants(activity).filter((item) => item.tagName === 'SUMMARY' && item.textContent === 'Agent response').length, 2);
    assert.equal(
      descendants(activity).filter((item) => item.tagName === 'SUMMARY' && item.textContent === 'workbench.read_skill').length,
      1,
    );

    // Invalid appends cannot create or corrupt a row, and a new session cannot reuse old text.
    api.responses.push(
      jsonResponse(200, {
        session: 'job3',
        cursor: 4,
        lines: [
          framed({ ...responseRecord, text: 'Malformed append', append: 'true' }),
          framed({ ...responseRecord, id: 'missing', text: 'Orphan append', append: true }),
          framed({ ...responseRecord, id: '', text: 'Anonymous append', append: true }),
        ],
      }),
    );
    await new Promise((resolve) => setTimeout(resolve, 800));
    assert(!find(activity, 'Malformed append') && !find(activity, 'Orphan append') && !find(activity, 'Anonymous append'));
    assert(find(responses[1], '```markdown\nA quiet sunrise over a lake\n```'));
    api.responses.push(
      jsonResponse(200, {
        session: 'replacement-session',
        cursor: 1,
        lines: [
          framed({ ...responseRecord, text: 'Stale append', append: true }),
          framed({ ...responseRecord, text: 'New session' }, { ...responseRecord, text: ' 雪', append: true }),
        ],
      }),
    );
    await new Promise((resolve) => setTimeout(resolve, 800));
    assert(!find(activity, 'Stale append') && !find(activity, '[analysis] Updated thought'));
    assert(find(activity, 'New session 雪'));

    widget(node, 'finalized_prompt').value = 'restored';
    widget(node, 'prepare_job').value = 'imported';
    definition.prototype.onConfigure.call(node);
    finish(jsonResponse(200, { state: 'complete', draft: 'late draft', generation_elapsed_ms: 42000 }));
    await settle();
    assert.equal(widget(node, 'prepare_job').value, '');
    assert.equal(widget(node, 'finalized_prompt').value, 'restored');
    assert.equal(find(body, 'Output Prompt').value, 'late draft');
    assert(find(body, 'Agent time 0:42'));
    assert(find(body, 'Generation Activity'));
    find(body, 'Close').onclick();
    assert(!find(panel(node), 'Generation Results').disabled);
    find(panel(node), 'Apply Output').onclick();
    assert.equal(widget(node, 'finalized_prompt').value, 'late draft');
    const finalAgain = find(panel(node), 'Finalized Prompt');
    finalAgain.value = 'manual after Apply';
    finalAgain.oninput();
    assert(!find(panel(node), 'Apply Output').disabled);

    // The actual frontend reloads nodes during Undo/Redo and when switching tabs.
    const saved = () => ({
      properties: structuredClone(node.properties),
      widgets: node.widgets.filter((item) => !item.element).map(({ name, value }) => ({ name, value })),
      inputs: node.inputs.map((item) => ({ ...item })),
    });
    const original = saved();
    app.loadGraphData = async (data, _clean, _view, owner) => {
      definition.prototype.onRemoved.call(node);
      inner.nodes.splice(inner.nodes.indexOf(node), 1);
      app.extensionManager.workflow.activeWorkflow = owner ?? { isPersisted: false };
      if (!data) return;
      node = makeNode({ id: 1, type: TYPE, graph: inner, ...data });
      node.properties = structuredClone(data.properties);
      definition.prototype.onNodeCreated.call(node);
      app.configuringGraph = true;
      try {
        definition.prototype.onConfigure.call(node);
      } finally {
        app.configuringGraph = false;
      }
    };
    extensionNamed('Arisu.MiniMaxH3.PromptWorkbench').init();
    await app.loadGraphData(original, false, false, workflow);
    assert(find(panel(node), 'Apply Output'));
    assert(find(panel(node), ' · Agent time 0:42'));
    assert.equal(releases(), beforeEdits);

    let finishRequest;
    api.responses.push(
      () =>
        new Promise((resolve) => {
          finishRequest = resolve;
        }),
    );
    find(panel(node), 'Generate Prompt').onclick();
    const background = { isPersisted: true };
    app.extensionManager.workflow.openWorkflows.push(background);
    await app.loadGraphData(original, false, false, background);
    await settle();
    assert(!find(panel(node), 'Apply Output'));
    assert(!find(panel(node), 'Generate Prompt').disabled);
    api.responses.push(jsonResponse(200, { state: 'complete', draft: 'Finished in the other tab', generation_elapsed_ms: 9000 }));
    finishRequest(jsonResponse(202, { id: 'background-job' }));
    await settle();
    await settle();
    await app.loadGraphData(original, false, false, workflow);
    assert(find(panel(node), 'Apply Output'));
    assert.equal(releases(), beforeEdits);
    find(panel(node), 'Apply Output').onclick();
    assert.equal(widget(node, 'finalized_prompt').value, 'Finished in the other tab');

    assert(find(panel(node), ' · Agent time 0:09'));
    // Cancellation before the POST returns releases the late ID and polls until confirmed.
    api.responses.push(
      () =>
        new Promise((resolve) => {
          finishRequest = resolve;
        }),
    );
    find(panel(node), 'Generate Prompt').onclick();
    find(panel(node), 'Cancel').onclick();
    assert(find(panel(node), 'Cancelling…'));
    assert(!find(panel(node), ' · Agent time 0:09'));
    api.responses.push(jsonResponse(200, { released: true }), jsonResponse(200, { state: 'cancelled', generation_elapsed_ms: null }));
    finishRequest(jsonResponse(202, { id: 'cancelled-before-id' }));
    await settle();
    assert(api.calls.some((call) => call.route.endsWith('/jobs/cancelled-before-id')));
    assert(!find(panel(node), 'Generate Prompt').disabled);
    assert.equal(releases(), beforeEdits + 1);

    t.mock.timers.enable({ apis: ['setTimeout'] });
    api.responses.push(jsonResponse(202, { id: 'timed' }), jsonResponse(200, { state: 'preparing_media', generation_elapsed_ms: null }));
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    assert.equal(descendants(panel(node)).find((item) => item.className === 'generation-time').textContent, '');
    const direction = find(panel(node), 'Requirements');
    for (const elapsed of [0, 42000, 43000]) {
      api.responses.push(jsonResponse(200, { state: 'generating', generation_elapsed_ms: elapsed }));
      t.mock.timers.tick(750);
      await settle();
      assert.equal(find(panel(node), 'Requirements'), direction);
      assert(find(panel(node), ` · Agent time 0:${String(elapsed / 1000).padStart(2, '0')}`));
    }
    api.responses.push(jsonResponse(503, {}));
    t.mock.timers.tick(750);
    await settle();
    assert(find(panel(node), ' · Agent time 0:43 (updates unavailable)'));
    api.responses.push((route, init) => {
      assert(route.endsWith('/jobs/timed'));
      assert.equal(init.headers['X-Arisu-Owner'], captured.owner);
      return jsonResponse(200, {
        state: 'retry_available',
        calls_started: 1,
        calls_completed: 0,
        review: {
          stage: 'prompt',
          revision: 'retry-cli',
          model: 'writer',
          destination: 'Codex',
          calls: { expected: 2, maximum: 2 },
          documents: [],
          images: [],
          prepared: 0,
        },
      });
    });
    t.mock.timers.tick(1500);
    await settle();
    assert(captured.owner && captured.submission_id && !JSON.stringify(saved()).includes(captured.owner));
    const taskLimit = find(body, 'CLI task limit');
    taskLimit.reportValidity = () => true;
    api.responses.push(
      (route, init) => {
        assert(route.endsWith('/jobs/timed/retry'));
        assert.equal(init.headers['X-Arisu-Owner'], captured.owner);
        assert.deepEqual(JSON.parse(init.body), { revision: 'retry-cli', maximum_calls: 2 });
        return jsonResponse(200, {});
      },
      jsonResponse(200, { state: 'complete', draft: 'Recovered CLI answer' }),
    );
    await find(body, 'Approve retry').onclick();
    t.mock.timers.tick(750);
    await settle();
    assert(find(panel(node), 'Apply Output'));
    api.responses.push(jsonResponse(202, { id: 'cancel-timed' }), jsonResponse(200, { state: 'generating', generation_elapsed_ms: 1500 }));
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    api.responses.push(jsonResponse(200, { released: true }));
    find(panel(node), 'Cancel').onclick();
    await settle();
    assert(find(panel(node), 'Generate Prompt').disabled);
    api.responses.push(jsonResponse(200, { state: 'generating', generation_elapsed_ms: 2200 }));
    t.mock.timers.tick(750);
    await settle();
    assert(find(panel(node), 'Cancelling…'));
    assert(find(panel(node), ' · Agent time 0:02'));
    api.responses.push(jsonResponse(200, { state: 'cancelled', generation_elapsed_ms: 3300 }));
    t.mock.timers.tick(750);
    await settle();
    assert(find(panel(node), ' · Agent time 0:03'));
    assert(!find(panel(node), 'Generate Prompt').disabled);
    const chooseAgent = (value) => {
      const input = find(panel(node), 'Agent');
      input.value = value;
      input.onchange();
    };
    const refresh = async () => {
      await agentStatus(true);
      node.arisuRefreshSources();
      await settle();
    };
    // An installed model ID from a workflow must never select a profile for that model.
    const installed = { id: 'a'.repeat(64), label: 'writer', revision: 'r1' };
    const local = { kind: 'native', id: 'local', label: 'Film', model_id: installed.id, revision: 'v1', ready: true };
    widget(node, 'agent').value = 'native';
    widget(node, 'selection_id').value = installed.id;
    currentStatus = { docker: false, native: { models: [installed] }, profiles: [local] };
    await refresh();
    assert(find(panel(node), 'Generate Prompt').disabled);
    chooseAgent('native:local');
    assert(!find(panel(node), 'Generate Prompt').disabled);
    currentStatus = { ...currentStatus, profiles: [] };
    await refresh();
    assert(find(panel(node), 'Generate Prompt').disabled);
    assert.equal(widget(node, 'selection_id').value, local.id);
    // An API selection does not depend on Docker. Rebuilding a missing profile cannot redirect it.
    const profile = { kind: 'api', label: 'Studio', id: 'demo', revision: 'v1', ready: true };
    currentStatus = { docker: false, profiles: [profile] };
    await refresh();
    chooseAgent('api:demo');
    assert(!find(panel(node), 'Generate Prompt').disabled);
    currentStatus = { docker: false, profiles: [] };
    await refresh();
    assert(find(panel(node), 'Generate Prompt').disabled);
    assert.equal(widget(node, 'selection_id').value, 'demo');
    currentStatus = { ...currentStatus, profiles: [profile] };
    await refresh();
    const review = {
      revision: 'r1',
      model: 'writer',
      stage: 'prompt',
      destination: 'https://studio.example.org/chat',
      images: [],
      prepared: 0,
      max_images: 0,
      documents: ['custom:story / SKILL.md'],
      calls: { expected: 1, maximum: 1 },
      previous_prompt: true,
    };
    api.responses.push(
      new TypeError('Lost reservation response'),
      jsonResponse(202, { id: 'direct' }),
      jsonResponse(200, { state: 'awaiting_approval', review }),
    );
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    const submissions = api.calls
      .filter((call) => call.route.endsWith('/generate'))
      .slice(-2)
      .map((call) => JSON.parse(call.init.body));
    assert(submissions[0].submission_id && submissions[0].submission_id === submissions[1].submission_id);
    assert(!JSON.stringify(saved()).includes(submissions[0].owner));
    assert(find(body, 'Cost unavailable') && find(body, 'custom:story / SKILL.md'));
    const beforeReview = widget(node, 'finalized_prompt').value;
    chooseAgent('codex');
    const approve = find(body, 'Approve and generate');
    find(body, 'Call limit').reportValidity = () => true;
    let accept;
    api.responses.push(
      () =>
        new Promise((resolve) => {
          accept = resolve;
        }),
    );
    const pending = approve.onclick();
    await approve.onclick();
    assert(approve.disabled);
    accept(jsonResponse(200, {}));
    await pending;
    api.responses.push(
      jsonResponse(200, {
        state: 'retry_available',
        calls_started: 1,
        calls_completed: 0,
        uncertain: true,
        review: { ...review, revision: 'r2', reason: 'Invalid answer', calls: { expected: 2, maximum: 2 } },
      }),
    );
    t.mock.timers.tick(750);
    await settle();
    assert(find(body, 'Approve retry') && find(body, 'Invalid answer'));
    assert.equal(widget(node, 'finalized_prompt').value, beforeReview);
    assert(!find(panel(node), 'Apply Output'));
    // A stale approval cannot advance the new review.
    await approve.onclick();
    assert(find(body, 'Approve retry'));
    find(body, 'Call limit').reportValidity = () => true;
    api.responses.push(
      jsonResponse(200, {}),
      jsonResponse(200, { state: 'complete', draft: 'Reviewed API result', calls_started: 2, calls_completed: 1 }),
    );
    await find(body, 'Approve retry').onclick();
    t.mock.timers.tick(750);
    await settle();
    assert.equal(widget(node, 'finalized_prompt').value, beforeReview);
    // Activity still belongs to the captured API job after the selector changed to Codex.
    api.responses.push((route, init) => {
      if (init?.headers?.['X-Arisu-Owner'] !== submissions[0].owner || !route.includes('job=direct')) return jsonResponse(404, {});
      return jsonResponse(200, {
        session: 'direct',
        cursor: 1,
        lines: [framed({ id: 'call-1', kind: 'analysis', text: 'Checking continuity', details: '' })],
      });
    });
    find(panel(node), 'Generation Results').onclick();
    await settle();
    assert(find(body, '[analysis] Checking continuity'));
    assert.equal(find(body, 'Output Prompt').value, 'Reviewed API result');
    find(body, 'Close').onclick();
    find(panel(node), 'Apply Output').onclick();
    assert.equal(widget(node, 'finalized_prompt').value, 'Reviewed API result');

    // Analyze without a writer. Saving the result and writing with it each require another action.
    const sample = { id: 'voice', root: 'input', path: 'lead.wav', kind: 'audio', clip: { start: 1, end: 4 } };
    const resources = (...items) => {
      widget(studio, 'resources_json').value = JSON.stringify({ ...data, references: [...data.references, ...items] });
    };
    resources(sample);
    const audioProfile = { kind: 'audio', id: 'listener', label: 'Voice', model: 'listen', revision: 'v2', ready: true };
    currentStatus = { docker: true, agents: { codex: { ready: true } }, profiles: [audioProfile] };
    await refresh();
    assert(!find(find(panel(node), 'Agent'), audioProfile.label));
    const openAudio = () => {
      find(panel(node), 'Audio Analysis').onclick();
      return find(body, 'Audio Analysis');
    };
    const chooseAudio = (dialog) => {
      const input = find(dialog, 'Audio service');
      input.value = audioProfile.id;
      input.onchange();
    };
    assert(!find(panel(node), 'Generate Prompt').disabled);
    assert(!find(panel(node), 'Audio service'));
    const noteInput = find(panel(node), 'Notes for lead.wav');
    noteInput.value = 'The lead';
    noteInput.oninput();
    const audioDialog = openAudio();
    assert(find(audioDialog, 'Analyze audio').disabled);
    const readyAgents = currentStatus;
    currentStatus = { docker: false, profiles: [audioProfile] };
    await refresh();
    chooseAudio(audioDialog);
    assert(find(panel(node), 'Generate Prompt').disabled);
    assert(!find(audioDialog, 'Analyze audio').disabled);
    const row = {
      id: 'voice',
      name: 'lead.wav',
      status: 'pending',
      note: noteInput.value,
      seconds: 3,
      start: 1,
      end: 4,
      bytes: 1024,
      group: 1,
    };
    const upload = {
      revision: 'upload',
      stage: 'audio',
      model: 'listen',
      destination: 'https://audio.example.org',
      audio: [row, { ...row, id: 'cached', name: 'hit.wav', status: 'ok', cached: true }],
    };
    api.responses.push(jsonResponse(202, { id: 'voice' }), jsonResponse(200, { state: 'awaiting_approval', review: upload }));
    find(audioDialog, 'Analyze audio').onclick();
    assert(!audioDialog.open);
    await settle();
    const posted = (action) => JSON.parse(api.calls.findLast((call) => call.route.endsWith(`/${action}`)).init.body);
    const analysis = posted('analyze-audio');
    assert.equal(analysis.workbench, 'prompt');
    assert(!('prompt' in analysis));
    assert.deepEqual(analysis.sources, [{ ...sample, note: 'The lead' }]);
    assert.deepEqual(analysis.options, { mode: 'voice_profile', selection_id: 'listener', revision: 'v2' });
    assert(!find(body, 'Upload hit.wav') && !find(body, 'CLI task limit'));
    const tick = (name, root = body) => {
      const box = find(root, name);
      assert(!box.checked);
      box.checked = true;
      box.onchange();
    };
    assert(find(body, 'Upload lead.wav').checked);
    const style = {
      vocal_character: 'poised',
      articulation: null,
      prosody: null,
      language: 'Mandarin',
      dialect: 'uncertain',
      accent: null,
    };
    const voice = {
      ...row,
      status: 'ok',
      selected: true,
      voice_profile: { pitch: 'mid', timbre: 'light' },
      delivery_keys: [],
      speaking_style: style,
      observed_delivery: { pace: 'slow', tone: 'calm', emotion: 'delighted' },
      analysis: {
        voice_profile: { pitch: 'mid', timbre: 'light' },
        speaking_style: { vocal_character: 'poised', language: 'Mandarin', dialect: 'uncertain' },
      },
    };
    const initial = { ...upload, stage: 'audio_result', revision: 'first', audio: [voice] };
    const analyzed = { calls_started: 1, calls_completed: 1, seconds: 3, usage: {} };
    api.responses.push(jsonResponse(200, {}), jsonResponse(200, { state: 'awaiting_approval', review: initial, audio: analyzed }));
    await find(body, 'Approve upload').onclick();
    assert.deepEqual(posted('approve'), { revision: 'upload', audio_ids: ['voice'] });
    t.mock.timers.tick(750);
    await settle();
    const staleApproval = find(body, 'Done');
    assert(!find(body, 'Approve and generate') && !find(body, 'Use sample delivery'));
    const pitch = find(body, 'Pitch');
    pitch.value = '';
    pitch.oninput();
    const timbre = find(body, 'Timbre');
    timbre.value = 'warm';
    timbre.oninput();
    const dialect = find(body, 'Dialect');
    dialect.value = '';
    dialect.oninput();
    const accent = find(body, 'Accent');
    accent.value = 'Sichuan accent';
    accent.oninput();
    api.responses.push((route, init) => {
      if (init?.headers?.['X-Arisu-Owner'] !== analysis.owner || !route.includes('job=voice')) return jsonResponse(404, {});
      return jsonResponse(200, {
        session: 'voice',
        cursor: 1,
        lines: [framed({ id: 'call-1', kind: 'analysis', text: 'Listening for pauses', details: '' })],
      });
    });
    find(body, 'Audio Activity').onclick();
    await settle();
    const audioActivity = find(body, 'Audio Activity');
    assert(find(audioActivity, '[analysis] Listening for pauses'));
    assert(!find(audioActivity, 'Output Prompt') && !JSON.stringify(saved()).includes('Listening for pauses'));
    find(audioActivity, 'Close').onclick();
    assert.equal(find(body, 'Accent').value, 'Sichuan accent');
    const editedStyle = { ...style, dialect: null, accent: accent.value };
    const approvedStyle = { vocal_character: 'poised', language: 'Mandarin', accent: accent.value };
    assert(staleApproval.disabled);
    const corrected = {
      ...voice,
      voice_profile: { pitch: null, timbre: 'warm' },
      speaking_style: editedStyle,
      analysis: { voice_profile: { timbre: 'warm' }, speaking_style: approvedStyle },
    };
    api.responses.push(jsonResponse(200, { review: { ...initial, revision: 'second', audio: [corrected] } }));
    await find(body, 'Update preview').onclick();
    assert.deepEqual(posted('review-audio'), {
      revision: 'first',
      edits: [
        {
          id: 'voice',
          selected: true,
          voice_profile: { pitch: null, timbre: 'warm' },
          speaking_style: editedStyle,
          delivery_keys: [],
        },
      ],
    });
    assert(!JSON.stringify(saved()).includes('warm') && !JSON.stringify(saved()).includes(upload.destination));
    const beforeSave = changes;
    const record = {
      version: 1,
      id: sample.id,
      sample_id: 'd'.repeat(64),
      ...sample.clip,
      voice_profile: { ...corrected.voice_profile, texture: null, resonance: null },
      speaking_style: editedStyle,
      observed_delivery: { ...voice.observed_delivery, intensity: null },
    };
    const saveResult = find(body, 'Save analysis result');
    for (const changed of [
      { ...sample, muted: true },
      { ...sample, clip: { start: 2, end: 4 } },
    ]) {
      resources(changed);
      api.responses.push(jsonResponse(200, { accepted: true, result: record }));
      await saveResult.onclick();
      assert.equal(changes, beforeSave);
    }
    resources(sample);
    const editedNotes = widget(node, 'reference_notes').value.replace('The lead', 'New edit');
    api.responses.push(() => {
      widget(node, 'reference_notes').value = editedNotes;
      return jsonResponse(200, { accepted: true, result: record });
    });
    await saveResult.onclick();
    assert.equal(changes, beforeSave + 1);
    assert.deepEqual(saved().properties.arisuVoiceProfiles, [record]);
    assert.equal(widget(node, 'reference_notes').value, editedNotes);
    assert.equal(find(panel(node), 'Notes for lead.wav').value, 'New edit');
    assert.equal(widget(node, 'finalized_prompt').value, 'Reviewed API result');
    api.responses.push(jsonResponse(200, {}), jsonResponse(200, { state: 'complete', draft: '' }));
    await staleApproval.onclick();
    await find(body, 'Done').onclick();
    assert.deepEqual(posted('approve'), { revision: 'second' });
    t.mock.timers.tick(750);
    await settle();
    assert(find(panel(node), 'Applied'));
    assert.deepEqual(posted('generate'), submissions.at(-1));
    api.responses.push(jsonResponse(200, { cleared: true }));
    const cacheDialog = openAudio();
    await find(cacheDialog, 'Clear audio cache').onclick();
    cacheDialog.close();
    const clear = api.calls.at(-1);
    assert(clear.route.endsWith('/clear-audio-cache') && clear.init.headers['X-Arisu-Owner'] === captured.owner);
    assert.deepEqual(posted('clear-audio-cache'), { workflow: captured.workflow, node_id: captured.node_id });
    // A writer only receives selected saved text, even while a working audio service is selected.
    currentStatus = readyAgents;
    await refresh();
    assert(find(panel(node), 'Use saved analysis').checked);
    const writing = { ...review, revision: 'write', audio: [{ ...corrected, saved: true }] };
    api.responses.push(jsonResponse(202, { id: 'write' }), jsonResponse(200, { state: 'awaiting_approval', review: writing }));
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    const written = posted('generate');
    assert(!find(panel(node), 'Audio Activity') && !JSON.stringify(written).includes('Listening for pauses'));
    assert.notEqual(written.submission_id, analysis.submission_id);
    assert.equal(written.options.agent, 'codex');
    assert.deepEqual(written.options.audio_analysis, { mode: 'voice_profile', saved: [record] });
    tick('Use sample delivery');
    tick('Pace · slow');
    tick('Emotion · delighted');
    assert(find(body, 'Approve and generate').disabled);
    const includeDelivery = {
      ...corrected,
      delivery_keys: ['pace', 'emotion'],
      analysis: { ...corrected.analysis, observed_delivery: { pace: 'slow', emotion: 'delighted' } },
    };
    api.responses.push(jsonResponse(200, { review: { ...writing, revision: 'edited', audio: [includeDelivery] } }));
    await find(body, 'Update preview').onclick();
    assert.deepEqual(posted('review-audio').edits[0].delivery_keys, ['pace', 'emotion']);
    const preview = descendants(body).find((item) => item.className === 'voice-preview');
    assert(preview.textContent.includes('warm') && preview.textContent.includes('slow') && !preview.textContent.includes('calm'));
    assert(
      preview.textContent.includes('Sichuan accent') &&
        preview.textContent.includes('delighted') &&
        !preview.textContent.includes('uncertain'),
    );
    api.responses.push(jsonResponse(200, {}), jsonResponse(200, { state: 'complete', draft: 'New line' }));
    find(body, 'CLI task limit').reportValidity = () => true;
    await find(body, 'Approve and generate').onclick();
    assert.deepEqual(posted('approve'), { revision: 'edited', maximum_calls: 1 });
    t.mock.timers.tick(750);
    await settle();
    const useSaved = find(panel(node), 'Use saved analysis');
    useSaved.checked = false;
    useSaved.onchange();
    api.responses.push(jsonResponse(202, { id: 'reused' }), jsonResponse(200, { state: 'complete', draft: 'Reused' }));
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    const reused = posted('generate').options;
    assert(!('audio_analysis' in reused));
    assert(Object.values(reused.reference_notes).includes('New edit'));
    // A repeated selection shares one retry even when it appears after the limit.
    const clips = [
      row,
      ...[2, 3, 4, 5].map((group) => ({ ...row, group, id: `take-${group}`, name: `take-${group}.wav` })),
      { ...row, id: 'lead-copy' },
    ];
    resources(...clips.map(({ id, name }) => ({ ...sample, id, path: name })));
    await refresh();
    const reanalyze = openAudio();
    tick('Reanalyze saved or cached clips', reanalyze);
    const batch = { ...upload, revision: 'batch', remaining_retries: 3, audio: clips };
    api.responses.push(jsonResponse(202, { id: 'reanalyze' }), jsonResponse(200, { state: 'awaiting_approval', review: batch }));
    find(reanalyze, 'Analyze audio').onclick();
    await settle();
    assert.deepEqual(posted('analyze-audio').options, { ...analysis.options, saved: [record], reanalyze: true });
    const retryReview = {
      ...batch,
      revision: 'retry',
      audio: clips.map((item) => ({ ...item, status: 'failed', retryable: true })),
    };
    api.responses.push(jsonResponse(200, {}), jsonResponse(200, { state: 'retry_available', review: retryReview }));
    await find(body, 'Approve upload').onclick();
    assert.deepEqual(
      posted('approve').audio_ids,
      clips.map((item) => item.id),
    );
    t.mock.timers.tick(750);
    await settle();
    const retryAudio = find(body, 'Approve audio retry');
    assert(!retryAudio.disabled);
    tick('Upload take-4.wav');
    assert(retryAudio.disabled);
    const second = find(body, 'Upload take-2.wav');
    second.checked = false;
    second.onchange();
    api.responses.push(jsonResponse(200, {}), jsonResponse(200, { state: 'cancelled' }));
    await retryAudio.onclick();
    assert.deepEqual(posted('retry'), { revision: 'retry', audio_ids: ['voice', 'take-3', 'lead-copy', 'take-4'] });
    t.mock.timers.tick(750);
    await settle();
    resources(sample);
    await refresh();
    const previousDialog = openAudio();
    assert(!find(previousDialog, 'Reanalyze saved or cached clips').checked);

    // A fresh editor restores the service from the workflow, independently of the original session.
    const withVoice = saved();
    await app.loadGraphData(withVoice, false, false, background);
    await settle();
    assert(!previousDialog.open);
    const restoredDialog = openAudio();
    assert.equal(find(restoredDialog, 'Audio service').value, audioProfile.id);
    assert(!find(restoredDialog, 'Reanalyze saved or cached clips').checked);

    // A missing service still allows review of the saved traits.
    const legacy = {
      version: 1,
      id: record.id,
      start: 2,
      end: record.end,
      sample_id: 'e'.repeat(64),
      voice_profile: { ...record.voice_profile, articulation: 'precise', accent: 'light' },
      observed_delivery: { pace: 'slow', tone: 'calm', intensity: null },
    };
    withVoice.properties.arisuVoiceProfiles.push(legacy);
    currentStatus = { ...currentStatus, profiles: [] };
    await app.loadGraphData(withVoice, false, false, background);
    await refresh();
    assert(find(panel(node), 'Use saved analysis').checked);
    api.responses.push(jsonResponse(202, { id: 'edit-saved' }), jsonResponse(200, { state: 'cancelled' }));
    assert(!restoredDialog.open);
    const savedDialog = openAudio();
    assert.equal(find(savedDialog, 'Audio service').value, '');
    find(savedDialog, 'Review saved analysis').onclick();
    await settle();
    assert.deepEqual(posted('analyze-audio').options, { mode: 'voice_profile', saved: [record] });
    assert(!savedDialog.open);
    const reopened = {
      ...corrected,
      ...record,
      saved: true,
      delivery_keys: [],
      note: 'New edit',
      analysis: { voice_profile: { timbre: 'warm' }, speaking_style: approvedStyle },
    };
    const savedReview = { ...review, revision: 'again', audio: [reopened] };
    api.responses.push(jsonResponse(202, { id: 'restored' }), jsonResponse(200, { state: 'awaiting_approval', review: savedReview }));
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    const restored = posted('generate');
    assert.notEqual(restored.owner, captured.owner);
    assert.deepEqual(restored.options.audio_analysis, { mode: 'voice_profile', saved: [record] });
    const editTrait = find(body, 'Timbre');
    assert.equal(find(body, 'Accent').value, 'Sichuan accent');
    editTrait.value = '';
    editTrait.oninput();
    const replacement = { ...record, voice_profile: { ...record.voice_profile, timbre: null } };
    const revised = { ...reopened, ...replacement, analysis: { speaking_style: approvedStyle } };
    api.responses.push(jsonResponse(200, { review: { ...savedReview, revision: 'new', audio: [revised] } }));
    await find(body, 'Update preview').onclick();
    const styleOnly = descendants(body).find((item) => item.className === 'voice-preview').textContent;
    assert(styleOnly.includes('poised') && !styleOnly.includes('warm') && !styleOnly.includes('delighted'));
    assert.deepEqual(saved().properties.arisuVoiceProfiles, [record, legacy]);
    api.responses.push(jsonResponse(200, { accepted: true, result: replacement }));
    await find(body, 'Save analysis result').onclick();
    assert.deepEqual(saved().properties.arisuVoiceProfiles, [replacement, legacy]);
    assert.equal(widget(node, 'reference_notes').value, editedNotes);
    api.responses.push(jsonResponse(200, { state: 'cancelled' }));
    t.mock.timers.tick(750);
    await settle();
    const removeDialog = openAudio();
    find(removeDialog, 'Remove saved analysis for lead.wav · 1–4 s').onclick();
    removeDialog.close();
    // An incompatible entry stays visible. An empty selection still requests writing approval.
    assert.deepEqual(saved().properties.arisuVoiceProfiles, [legacy]);
    resources({ ...sample, clip: { start: 2, end: 4 } });
    api.responses.push(jsonResponse(202, { id: 'no-match' }), jsonResponse(200, { state: 'cancelled' }));
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    assert.deepEqual(posted('generate').options.audio_analysis, { mode: 'voice_profile', saved: [] });

    // A new result for the same selection can replace the skipped record only on explicit save.
    currentStatus = { ...currentStatus, profiles: [audioProfile] };
    await refresh();
    const replaceDialog = openAudio();
    chooseAudio(replaceDialog);
    const fresh = { ...record, start: legacy.start, sample_id: legacy.sample_id };
    const cachedReview = { ...initial, audio: [{ ...reopened, ...fresh, seconds: 2, saved: false, cached: true }] };
    api.responses.push(jsonResponse(202, { id: 'replace' }), jsonResponse(200, { state: 'awaiting_approval', review: cachedReview }));
    find(replaceDialog, 'Analyze audio').onclick();
    await settle();
    assert.deepEqual(saved().properties.arisuVoiceProfiles, [legacy]);
    api.responses.push(jsonResponse(200, { accepted: true, result: fresh }));
    await find(body, 'Save analysis result').onclick();
    assert.deepEqual(saved().properties.arisuVoiceProfiles, [fresh]);
    api.responses.push(jsonResponse(200, { state: 'cancelled' }));
    t.mock.timers.tick(750);
    await settle();
    const lastResult = openAudio();
    find(lastResult, 'Remove saved analysis for lead.wav · 2–4 s').onclick();
    assert(!saved().properties.arisuVoiceProfiles);
    assert.equal(find(panel(node), 'Notes for lead.wav').value, 'New edit');
    assert(!find(panel(node), 'Use saved analysis'));
    // Muting the last clip leaves only the session cache to manage.
    resources({ ...sample, muted: true });
    await refresh();
    assert(!find(lastResult, 'Audio service'));
    api.responses.push(jsonResponse(200, { cleared: true }));
    await find(lastResult, 'Clear audio cache').onclick();
    assert(!lastResult.open && !find(panel(node), 'Audio Analysis'));
    resources(sample);
    await app.loadGraphData(withVoice, false, false, workflow);
    t.mock.timers.reset();

    // Same IDs in an imported workflow cannot inherit a previous session.
    await app.loadGraphData(
      { ...original, properties: { ...original.properties, arisuAudioServiceId: audioProfile.id } },
      true,
      true,
      null,
    );
    await settle();
    const importedAudio = openAudio();
    assert.equal(find(importedAudio, 'Audio service').value, '');
    importedAudio.close();
    assert(!find(panel(node), 'Apply Output'));
    assert(!find(panel(node), 'Use saved analysis'));
    app.extensionManager.workflow.openWorkflows = [app.extensionManager.workflow.activeWorkflow];
    api.responses.push(jsonResponse(200, { released: true }), jsonResponse(200, { released: true }));
    await new Promise((resolve) => setTimeout(resolve, 1550));
    const closed = api.calls
      .filter((call) => call.route.endsWith('/release'))
      .slice(-2)
      .map((call) => JSON.parse(call.init.body));
    assert.deepEqual(new Set(closed.map((row) => row.owner)), new Set([captured.owner, restored.owner]));
    assert.equal(releases(), beforeEdits + 4);
    api.responses.push(
      jsonResponse(202, { id: 'removed-job' }),
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    find(panel(node), 'Generate Prompt').onclick();
    await settle();
    api.responses.push(jsonResponse(200, { released: true }));
    definition.prototype.onRemoved.call(node);
    finish(jsonResponse(200, { state: 'complete', draft: 'Must not appear after deletion' }));
    await settle();
    assert.equal(releases(), beforeEdits + 5);
    assert(!find(body, 'Must not appear after deletion'));
  } finally {
    api.responses.push(jsonResponse(200, { released: true }));
    definition.prototype.onRemoved.call(node);
    await settle();
    api.fetchApi = originalFetch;
  }
});
